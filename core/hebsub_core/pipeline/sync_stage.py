from __future__ import annotations

from pathlib import Path
from typing import Sequence

from ..cache import CacheStore
from ..jobs import JobContext, JobMode, MatchType, StageName
from ..media import percent_steps
from ..providers.base import FoundSubtitle
from ..providers.sync import Syncer, sync_with_fallback
from ..subs import normalize_srt
from ..translate.audio import fetch_audio


def add_warning(ctx: JobContext, text: str) -> None:
    current = ctx.job.warning
    ctx.update(warning=f"{current}; {text}" if current else text)

# Timed from this very file's audio or container, so no alignment is needed.
_INHERENTLY_SYNCED = (MatchType.embedded, MatchType.transcribed)


class SyncStage:
    """Align the subtitle to the audio (full mode only) and publish it as the job's subtitle."""

    name = StageName.syncing

    def __init__(self, syncers: Sequence[Syncer], cache: CacheStore) -> None:
        self._syncers = list(syncers)
        self._cache = cache

    def run(self, ctx: JobContext) -> None:
        job = ctx.job
        found: FoundSubtitle = ctx.state["found"]
        current: Path = ctx.state["subtitle_path"]
        entry = self._cache.entry(job.media.moviehash)
        target = entry.hebrew_path if found.lang == "he" else entry.synced_path(found.lang)

        meta = entry.meta()
        audio_synced = found.match_type in _INHERENTLY_SYNCED or (
            found.match_type is MatchType.cache and bool(meta.get("audio_synced")))
        warning = None
        text = entry.read(current)

        if found.needs_sync and not audio_synced and job.mode is JobMode.full:
            scratch = entry.dir / "sync-output.tmp.srt"
            reference = Path(job.media.path) if job.media.path else self._local_audio(ctx, entry)
            if ctx.cancelled:
                return
            ctx.update(message="Syncing to the audio", progress=None)
            winner, attempts = sync_with_fallback(self._syncers, reference, current, scratch)
            if winner:
                text = normalize_srt(scratch.read_text(encoding="utf-8", errors="replace"))
                audio_synced = True
                entry.update_meta(sync={"method": winner.method, "offset_seconds": winner.offset_seconds,
                                        "detail": winner.detail})
            else:
                reasons = "; ".join(f"{a.method}: {a.detail}" for a in attempts)
                warning = "Could not sync the subtitle to the audio; timing may be off" + (
                    f" ({reasons})" if reasons else "")
                entry.update_meta(sync={"method": None, "detail": reasons})
            scratch.unlink(missing_ok=True)

        if text is not None and (current != target or audio_synced):
            entry.write(target, text)
        entry.update_meta(audio_synced=audio_synced)
        ctx.state["subtitle_path"] = target
        # An exact moviehash match was made for this very file, so its timing is trusted
        # even where the audio could not be checked (metadata-only mode).
        origin = job.source_match_type or found.match_type
        ctx.update(audio_synced=audio_synced, timing_may_be_off=not audio_synced and origin is not MatchType.hash,
                   subtitles_ready=True, subtitle_lang=found.lang,
                   subtitle_version=job.subtitle_version + 1)
        if warning:
            add_warning(ctx, warning)


    @staticmethod
    def _local_audio(ctx: JobContext, entry) -> Path | str:
        """For a video the client serves over HTTP: its audio as a local file, fetched once
        with progress reports. Falls back to the URL itself when that fails."""
        job = ctx.job
        target = entry.dir / "remote-audio.tmp.mka"
        ctx.state.setdefault("temp_files", []).append(target)
        report = percent_steps(
            lambda fraction: ctx.update(message="Reading the audio over the network", progress=fraction))
        if fetch_audio(job.media.url, target, job.media.duration, report, lambda: ctx.cancelled):
            ctx.state["local_audio"] = str(target)
            return target
        return job.media.url
