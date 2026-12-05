"""Subtitle sources that need no network: the cache, embedded tracks, sidecar files."""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from ..binaries import find_tool
from ..cache import CacheStore
from ..jobs import MatchType
from ..media import StreamInfo, percent_steps, run_ffmpeg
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
        if not find_tool("ffmpeg"):
            raise SourceError("ffmpeg was not found, so embedded subtitles cannot be read")
        # The whole file has to be read, which takes minutes when it comes over the network.
        report = percent_steps(lambda fraction: request.progress("Reading the subtitles inside the video", fraction))
        with tempfile.TemporaryDirectory(prefix="hebsub-") as folder:
            target = Path(folder) / "track.srt"
            done = run_ffmpeg(["-i", request.path, "-map", f"0:{stream.index}", "-c:s", "srt", "-f", "srt",
                               str(target)], request.duration, report, request.cancelled)
            data = target.read_bytes() if done and target.is_file() else b""
        request.progress("", None)
        if not data:
            raise SourceError(f"Could not extract embedded subtitle track {stream.index}")
        text = decode_subtitle_bytes(data, lang)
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
        if request.sidecars is not None:
            stem = Path(request.filename).stem
            match = pick_sidecar(stem, [(f.name, lambda f=f: download(f.url)) for f in request.sidecars], lang)
        else:
            match = find_sidecar(Path(request.path), lang)
        if match is None:
            return None
        found, text = match
        name = found if isinstance(found, str) else found.name
        return FoundSubtitle(lang, text, MatchType.sidecar, needs_sync=True, detail=name)


def download(url: str) -> bytes:
    import httpx

    try:
        response = httpx.get(url, timeout=30)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise OSError(str(exc)) from exc
    return response.content


def find_sidecar(video: Path, lang: str) -> tuple[Path, str] | None:
    """The .srt file next to ``video`` in language ``lang``, with its text, if there is one."""
    try:
        siblings = sorted(video.parent.iterdir())
    except OSError:
        return None
    by_name = {p.name: p for p in siblings}
    match = pick_sidecar(video.stem, [(p.name, p.read_bytes) for p in siblings], lang)
    return (by_name[match[0]], match[1]) if match else None


def pick_sidecar(video_stem: str, candidates, lang: str) -> tuple[str, str] | None:
    """Choose among ``(file name, function returning the file's bytes)`` pairs the subtitle
    for the video named ``video_stem`` in language ``lang``. Returns (file name, text)."""
    stem = video_stem.lower()
    for original_name, read in sorted(candidates, key=lambda c: c[0]):
        name = original_name.lower()
        if not name.endswith(".srt") or not name.startswith(stem):
            continue
        tag = name[len(stem):-len(".srt")].strip(". _-")
        try:
            text = decode_subtitle_bytes(read(), lang if tag in LANGUAGE_TAGS[lang] else None)
        except OSError:
            continue
        # An untagged file ("Movie.srt") is judged by the alphabet it is written in.
        # Files with any other suffix ("Movie.fr.srt", "Movie 2.srt") are ignored.
        if tag in LANGUAGE_TAGS[lang] or (tag == "" and guess_language(text) == lang):
            return original_name, text
    return None
