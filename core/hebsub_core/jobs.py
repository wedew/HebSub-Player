"""Jobs: one per opened video. Holds state, runs the pipeline in a worker, records events."""
from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from pathlib import Path
from typing import Protocol, Sequence

from pydantic import BaseModel, model_validator

from .identify import ParsedName
from .media import StreamInfo

log = logging.getLogger(__name__)


class JobMode(str, Enum):
    full = "full"  # the service can read the video file
    metadata = "metadata"  # the client sent filename, size, duration and moviehash only


class JobStatus(str, Enum):
    queued = "queued"
    running = "running"
    done = "done"
    error = "error"
    cancelled = "cancelled"  # the client opened something else or closed

    @property
    def finished(self) -> bool:
        return self in (JobStatus.done, JobStatus.error, JobStatus.cancelled)


class StageName(str, Enum):
    queued = "queued"
    identifying = "identifying"
    searching = "searching"
    syncing = "syncing"
    translating = "translating"
    saving = "saving"
    done = "done"


class MatchType(str, Enum):
    cache = "cache"
    embedded = "embedded"
    sidecar = "sidecar"
    hash = "hash"  # OpenSubtitles exact moviehash match: in sync for this file
    name = "name"  # matched by title only: timing may be off
    transcribed = "transcribed"


class RemoteFile(BaseModel):
    """A file the client serves over HTTP, such as a subtitle next to a video on a TV's USB drive."""

    name: str
    url: str


class JobRequest(BaseModel):
    """Full mode: send ``path``, or ``url`` and ``filename`` for a video the client serves
    over HTTP (with Range support). Metadata-only mode: send filename, size, duration, moviehash."""

    path: str | None = None
    url: str | None = None
    sidecars: list[RemoteFile] = []  # with ``url``: the .srt files next to the video
    # With ``url``: where to PUT the finished Hebrew subtitle so the client saves it next to the video.
    save_url: str | None = None
    filename: str | None = None
    size: int | None = None
    duration: float | None = None
    moviehash: str | None = None

    @model_validator(mode="after")
    def _one_mode(self) -> "JobRequest":
        if self.path:
            return self
        if self.url:
            if not self.filename:
                raise ValueError("Send 'filename' together with 'url'")
            for address in [self.url] + [s.url for s in self.sidecars] + ([self.save_url] if self.save_url else []):
                if not address.lower().startswith("http://"):
                    raise ValueError("'url' must start with http://")
            return self
        missing = [n for n in ("filename", "size", "moviehash") if getattr(self, n) in (None, "")]
        if missing:
            raise ValueError(
                "Send either 'path' (full mode) or filename, size, duration and moviehash "
                f"(metadata-only mode); missing: {', '.join(missing)}"
            )
        self.moviehash = self.moviehash.lower()
        if len(self.moviehash) != 16 or any(c not in "0123456789abcdef" for c in self.moviehash):
            raise ValueError("moviehash must be 16 hexadecimal characters")
        return self

    @property
    def mode(self) -> JobMode:
        return JobMode.full if self.path or self.url else JobMode.metadata


class MediaRef(BaseModel):
    path: str | None = None  # full mode, a file on this PC
    url: str | None = None  # full mode, a file the client serves over HTTP
    sidecars: list[RemoteFile] = []
    save_url: str | None = None
    filename: str
    size: int | None = None
    duration: float | None = None
    moviehash: str | None = None
    streams: list[StreamInfo] = []

    @property
    def source(self) -> str | None:
        """What FFmpeg can open to read the video: the path or the URL. None in metadata-only mode."""
        return self.path or self.url


class Job(BaseModel):
    id: str
    mode: JobMode
    status: JobStatus = JobStatus.queued
    stage: StageName = StageName.queued
    progress: float | None = None  # 0..1 within the current stage, when known
    message: str = ""
    error: str | None = None
    media: MediaRef
    parsed: ParsedName | None = None
    title: str | None = None  # official title from TMDB, when found
    # Where this job got its subtitle. "cache" means an earlier job's result was reused;
    # source_match_type then says where that earlier result originally came from.
    match_type: MatchType | None = None
    source_match_type: MatchType | None = None
    # True when the timing is known to fit this file's audio (synced, embedded or transcribed).
    # False means timing may be off and the client should offer a manual delay.
    audio_synced: bool = False
    # True when nothing vouches for the timing: not synced to audio, and not an exact
    # file match either. Clients should then warn and offer a manual subtitle delay.
    timing_may_be_off: bool = False
    subtitles_ready: bool = False
    subtitle_lang: str | None = None  # "he" or "en": what /subtitles currently returns
    subtitle_version: int = 0  # increases whenever the subtitle text changes
    warning: str | None = None  # a non-fatal problem worth showing
    # Full path of the .srt file this job wrote next to the video, if it wrote one.
    saved_subtitle: str | None = None
    created_at: float


class JobEvent(BaseModel):
    seq: int
    type: str  # "job" for state snapshots; more types arrive with progressive translation
    job: Job


class JobContext:
    """What a pipeline stage gets: the job's current state and a way to report changes."""

    def __init__(self, manager: "JobManager", job_id: str) -> None:
        self._manager = manager
        self.job_id = job_id
        self.state: dict = {}  # working data passed between stages, not sent to clients

    @property
    def job(self) -> Job:
        return self._manager.get(self.job_id)

    def update(self, **changes) -> Job:
        return self._manager.update(self.job_id, **changes)

    def update_media(self, **changes) -> Job:
        media = self.job.media.model_copy(update=changes)
        return self.update(media=media)

    @property
    def playhead_ms(self) -> int:
        """Where the viewer is now, as last reported by the client."""
        return self._manager.playhead_ms(self.job_id)

    @property
    def cancelled(self) -> bool:
        return self._manager.is_cancelled(self.job_id)


class Stage(Protocol):
    name: StageName

    def run(self, ctx: JobContext) -> None: ...


class StageError(RuntimeError):
    """A failure with a message that is fit to show to the user."""


class JobManager:
    def __init__(self, stages: Sequence[Stage], max_workers: int = 2) -> None:
        self._stages = list(stages)
        self._jobs: dict[str, Job] = {}
        self._events: dict[str, list[JobEvent]] = {}
        self._playheads: dict[str, int] = {}
        self._cancelled: set[str] = set()
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="hebsub-job")

    def create(self, request: JobRequest) -> Job:
        if request.url and not request.path:
            # The size is read from the client's server when the job runs.
            media = MediaRef(url=request.url, sidecars=request.sidecars, save_url=request.save_url,
                             filename=request.filename)
        elif request.mode is JobMode.full:
            path = Path(request.path)
            media = MediaRef(path=str(path), filename=path.name, size=path.stat().st_size)
        else:
            media = MediaRef(
                filename=request.filename, size=request.size,
                duration=request.duration, moviehash=request.moviehash,
            )
        job = Job(id=uuid.uuid4().hex, mode=request.mode, media=media, created_at=time.time())
        with self._lock:
            self._jobs[job.id] = job
            self._events[job.id] = [JobEvent(seq=1, type="job", job=job)]
        self._executor.submit(self._run, job.id)
        return job

    def get(self, job_id: str) -> Job:
        with self._lock:
            return self._jobs[job_id]

    def list(self) -> list[Job]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: j.created_at)

    def update(self, job_id: str, **changes) -> Job:
        with self._lock:
            job = self._jobs[job_id].model_copy(update=changes)
            self._jobs[job_id] = job
            events = self._events[job_id]
            events.append(JobEvent(seq=len(events) + 1, type="job", job=job))
            return job

    def set_playhead(self, job_id: str, seconds: float) -> None:
        """Not recorded as an event: it changes constantly and only steers the work order."""
        with self._lock:
            self._jobs[job_id]  # KeyError for an unknown job
            self._playheads[job_id] = max(0, int(seconds * 1000))

    def playhead_ms(self, job_id: str) -> int:
        with self._lock:
            return self._playheads.get(job_id, 0)

    def cancel(self, job_id: str) -> Job:
        """Ask a job to stop. Work already sent out finishes and is cached; nothing new starts."""
        with self._lock:
            job = self._jobs[job_id]
            if not job.status.finished:
                self._cancelled.add(job_id)
            return job

    def is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._cancelled

    def events_after(self, job_id: str, seq: int) -> list[JobEvent]:
        with self._lock:
            return self._events[job_id][seq:]

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _run(self, job_id: str) -> None:
        ctx = JobContext(self, job_id)
        ctx.update(status=JobStatus.running)
        try:
            for stage in self._stages:
                if ctx.cancelled:
                    break
                ctx.update(stage=stage.name, progress=None, message="")
                stage.run(ctx)
            if ctx.cancelled:
                ctx.update(status=JobStatus.cancelled, progress=None, message="")
            else:
                ctx.update(status=JobStatus.done, stage=StageName.done, progress=None)
        except StageError as exc:
            ctx.update(status=JobStatus.error, error=str(exc))
        except Exception as exc:  # unexpected: keep the service alive, report the job as failed
            log.exception("Job %s failed", job_id)
            ctx.update(status=JobStatus.error, error=f"Unexpected error: {exc}")
        finally:
            for leftover in ctx.state.get("temp_files", []):
                try:
                    Path(leftover).unlink(missing_ok=True)
                except OSError:
                    pass
