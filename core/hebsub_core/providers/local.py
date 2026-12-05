"""Subtitle sources that need no network: the cache, embedded tracks, sidecar files."""
from __future__ import annotations

import subprocess
from pathlib import Path

from ..binaries import find_tool
from ..cache import CacheStore
from ..jobs import MatchType
from ..media import StreamInfo
from ..subs import decode_subtitle_bytes, guess_language
from .base import FoundSubtitle, SearchRequest, SourceError

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

LANGUAGE_TAGS = {
    "he": {"he", "heb", "iw", "hebrew"},
    "en": {"en", "eng", "english"},
}
# Text formats ffmpeg can convert to SRT. Image formats (PGS, VobSub, DVB) cannot be used.
_TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}


class CachedSource:
    """An earlier result for this file hash: final Hebrew, or English already synced."""

    name = "cache"

    def __init__(self, cache: CacheStore) -> None:
        self._cache = cache

    def find(self, request: SearchRequest, lang: str) -> FoundSubtitle | None:
        entry = self._cache.entry(request.moviehash)
        path = entry.hebrew_path if lang == "he" else entry.synced_path(lang)
        text = entry.read(path)
        if not text:
            return None
        return FoundSubtitle(lang, text, MatchType.cache, needs_sync=False, detail=path.name)


class EmbeddedSource:
    """A text subtitle track inside the video file, extracted with ffmpeg."""

    name = "embedded"

    def find(self, request: SearchRequest, lang: str) -> FoundSubtitle | None:
        if not request.path:
            return None
        stream = self.pick_stream(request.streams, lang)
        if stream is None:
            return None
        ffmpeg = find_tool("ffmpeg")
        if not ffmpeg:
            raise SourceError("ffmpeg was not found, so embedded subtitles cannot be read")
        result = subprocess.run(
            [ffmpeg, "-v", "error", "-i", request.path, "-map", f"0:{stream.index}",
             "-c:s", "srt", "-f", "srt", "pipe:1"],
            capture_output=True, creationflags=_NO_WINDOW, timeout=600,
        )
        if result.returncode != 0 or not result.stdout:
            raise SourceError(f"Could not extract embedded subtitle track {stream.index}")
        text = decode_subtitle_bytes(result.stdout, lang)
        # Embedded tracks are already timed to this file, so they are not synced.
        return FoundSubtitle(lang, text, MatchType.embedded, needs_sync=False,
                             detail=f"track {stream.index} ({stream.title or stream.language})")

    @staticmethod
    def pick_stream(streams: list[StreamInfo], lang: str) -> StreamInfo | None:
        tags = LANGUAGE_TAGS[lang]
        candidates = [
            s for s in streams
            if s.type == "subtitle" and (s.codec or "").lower() in _TEXT_CODECS
            and (s.language or "").lower() in tags
        ]
        # Full dialogue tracks first: "forced" tracks hold only signs and foreign lines.
        candidates.sort(key=lambda s: (s.forced, s.hearing_impaired, s.index))
        return candidates[0] if candidates else None


class SidecarSource:
    """An .srt file next to the video: "Movie.he.srt", "Movie.eng.srt" or plain "Movie.srt"."""

    name = "sidecar"

    def find(self, request: SearchRequest, lang: str) -> FoundSubtitle | None:
        if not request.path:
            return None
        match = find_sidecar(Path(request.path), lang)
        if match is None:
            return None
        path, text = match
        return FoundSubtitle(lang, text, MatchType.sidecar, needs_sync=True, detail=path.name)


def find_sidecar(video: Path, lang: str) -> tuple[Path, str] | None:
    """The .srt file next to ``video`` in language ``lang``, with its text, if there is one."""
    stem = video.stem.lower()
    try:
        siblings = sorted(video.parent.iterdir())
    except OSError:
        return None
    for candidate in siblings:
        name = candidate.name.lower()
        if candidate.suffix.lower() != ".srt" or not name.startswith(stem):
            continue
        tag = name[len(stem):-len(".srt")].strip(". _-")
        try:
            text = decode_subtitle_bytes(candidate.read_bytes(), lang if tag in LANGUAGE_TAGS[lang] else None)
        except OSError:
            continue
        # An untagged file ("Movie.srt") is judged by the alphabet it is written in.
        # Files with any other suffix ("Movie.fr.srt", "Movie 2.srt") are ignored.
        if tag in LANGUAGE_TAGS[lang] or (tag == "" and guess_language(text) == lang):
            return candidate, text
    return None
