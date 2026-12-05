from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Callable

from ..cache import CacheStore
from ..config import Settings
from ..jobs import JobContext, MatchType, StageName
from ..providers.local import find_sidecar
from ..subs import compose_srt, parse_srt, with_rtl_marks
from .sync_stage import add_warning

log = logging.getLogger(__name__)


def sidecar_target(video: Path) -> Path | None:
    """Where the Hebrew subtitle should be saved, or None when one is already there.

    "Movie.srt" is the name every player and TV picks up by itself. If that name is taken
    by a subtitle in another language, that file is left alone and "Movie.he.srt" is used."""
    if find_sidecar(video, "he") is not None:
        return None
    plain = video.with_suffix(".srt")
    return plain if not plain.exists() else video.with_name(f"{video.stem}.he.srt")


class SaveStage:
    """Put the finished Hebrew subtitle next to the video, as an ordinary .srt file.

    The video then carries its subtitle with it: another player, a TV or this program
    after its cache was cleared all find the file and use it without doing the work
    again. Only a complete Hebrew subtitle is saved, never a half-translated one, and
    an existing subtitle file is never overwritten. Failure is not fatal (the folder
    may be read-only): the subtitle is still shown from the cache."""

    name = StageName.saving

    def __init__(self, get_settings: Callable[[], Settings], cache: CacheStore) -> None:
        self._get_settings = get_settings
        self._cache = cache

    def run(self, ctx: JobContext) -> None:
        job = ctx.job
        if not job.media.path or not self._get_settings().save_next_to_video:
            return  # metadata-only mode has no folder to write to
        entry = self._cache.entry(job.media.moviehash)
        hebrew = entry.read(entry.hebrew_path)
        if not hebrew:
            return  # no subtitle, English only, or a translation with lines still missing
        # What the pipeline originally started from, also when this run came from the cache.
        source = entry.meta().get("source") or {}
        if source.get("match_type") == MatchType.embedded.value and source.get("lang") == "he":
            return  # the video file already contains this Hebrew subtitle
        video = Path(job.media.path)
        try:
            target = sidecar_target(video)
            if target is None:
                return
            # The same form as a manual export: direction marks for players that need them,
            # and UTF-8 with a signature, which other players and TVs recognise most reliably.
            text = compose_srt(with_rtl_marks(parse_srt(hebrew)))
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text(text, encoding="utf-8-sig", newline="\r\n")
            os.replace(tmp, target)
        except OSError as exc:
            log.warning("Could not save the subtitle next to %s: %s", video, exc)
            add_warning(ctx, f"The subtitle could not be saved next to the video ({exc.strerror or exc})")
            return
        entry.update_meta(saved_to=str(target))
        ctx.update(saved_subtitle=str(target))
