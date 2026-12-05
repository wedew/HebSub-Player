from __future__ import annotations

from typing import Sequence

from ..cache import CacheStore
from ..jobs import JobContext, MatchType, StageError, StageName
from ..providers.base import SearchRequest, Step, SubtitleSource, find_first


def build_steps(*, cache: SubtitleSource, embedded: SubtitleSource, sidecar: SubtitleSource,
                opensubtitles: SubtitleSource, whisper: SubtitleSource) -> list[Step]:
    """The search order. The first hit wins:

    a. a cached Hebrew result for this file hash
    b. existing Hebrew: embedded track, sidecar file, OpenSubtitles
    c. English: (cached, already synced), embedded track, sidecar file, OpenSubtitles
    d. last resort: transcribe the audio

    Sources that need the video file skip themselves in metadata-only mode.
    """
    return [
        (cache, "he"),
        (embedded, "he"), (sidecar, "he"), (opensubtitles, "he"),
        (cache, "en"),
        (embedded, "en"), (sidecar, "en"), (opensubtitles, "en"),
        (whisper, "en"),
    ]


class SearchStage:
    name = StageName.searching

    def __init__(self, steps: Sequence[Step], cache: CacheStore) -> None:
        self._steps = list(steps)
        self._cache = cache

    def run(self, ctx: JobContext) -> None:
        job = ctx.job
        entry = self._cache.entry(job.media.moviehash)
        title = ctx.state.get("title_info")
        request = SearchRequest(
            filename=job.media.filename, moviehash=job.media.moviehash, parsed=job.parsed,
            path=job.media.source, sidecars=job.media.sidecars if job.media.url else None,
            streams=job.media.streams, duration=job.media.duration,
            tmdb_id=title.tmdb_id if title else None,
            progress=lambda message, fraction: ctx.update(message=message, progress=fraction),
            cancelled=lambda: ctx.cancelled,
        )
        outcome = find_first(self._steps, request)
        found = outcome.found
        if found is None:
            reason = f" ({'; '.join(outcome.problems)})" if outcome.problems else ""
            raise StageError(f"No subtitles found{reason}")

        meta = entry.meta()
        if found.match_type is MatchType.cache:
            path = entry.hebrew_path if found.lang == "he" else entry.synced_path(found.lang)
            source_match = MatchType(meta["source"]["match_type"]) if meta.get("source") else None
            # A result cached by a metadata-only job was never checked against the audio.
            found.needs_sync = not meta.get("audio_synced", False)
        else:
            path = entry.source_path(found.lang)
            entry.write(path, found.text)
            source_match = found.match_type
            entry.update_meta(
                source={"lang": found.lang, "match_type": found.match_type.value, "detail": found.detail},
                audio_synced=False,
            )
        ctx.state.update(found=found, subtitle_path=path)
        ctx.update(match_type=found.match_type, source_match_type=source_match,
                   message="", progress=None)
