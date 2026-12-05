"""The subtitle-source interface and the "first hit wins" search over an ordered list."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Protocol, Sequence

from ..identify import ParsedName
from ..jobs import MatchType, RemoteFile
from ..media import StreamInfo
from ..subs import compose_srt, fix_legacy_rtl_punctuation, parse_srt

log = logging.getLogger(__name__)


class SourceError(RuntimeError):
    """A source could not be used; the message is fit to show to the user."""


@dataclass
class SearchRequest:
    filename: str
    moviehash: str
    parsed: ParsedName
    # What FFmpeg can open: a path on this PC or an http:// URL served by the client.
    path: str | None = None  # None in metadata-only mode: the service cannot read the video
    # Set when ``path`` is a URL: the .srt files next to the video, as the client listed them.
    sidecars: list[RemoteFile] | None = None
    streams: list[StreamInfo] = field(default_factory=list)
    duration: float | None = None
    tmdb_id: int | None = None
    # Sources that take long (transcription) report here: (message, fraction or None).
    progress: Callable[[str, float | None], None] = lambda message, fraction: None
    cancelled: Callable[[], bool] = lambda: False  # true once the viewer has left


@dataclass
class FoundSubtitle:
    lang: str  # "he" or "en"
    text: str  # SRT
    match_type: MatchType
    needs_sync: bool
    detail: str = ""  # e.g. release name or file name, for the log and the cache

    def normalized(self) -> "FoundSubtitle | None":
        """Clean UTF-8 SRT, or None when the text holds no usable cues."""
        cues = parse_srt(self.text)
        if not cues:
            return None
        if self.lang == "he":
            cues = fix_legacy_rtl_punctuation(cues)
        self.text = compose_srt(cues)
        return self


class SubtitleSource(Protocol):
    name: str

    def find(self, request: SearchRequest, lang: str) -> FoundSubtitle | None:
        """Return a subtitle in ``lang`` or None. Raise SourceError for a reportable failure."""
        ...


Step = tuple[SubtitleSource, str]  # (source, language)


@dataclass
class SearchOutcome:
    found: FoundSubtitle | None
    tried: list[str] = field(default_factory=list)  # "sidecar:he", ... in the order tried
    problems: list[str] = field(default_factory=list)  # user-facing reasons sources failed


def find_first(steps: Sequence[Step], request: SearchRequest,
               on_step: Callable[[SubtitleSource, str], None] | None = None) -> SearchOutcome:
    """Try each (source, language) in order and stop at the first usable subtitle.
    A failing source is recorded and skipped; it never stops the search."""
    outcome = SearchOutcome(found=None)
    for source, lang in steps:
        outcome.tried.append(f"{source.name}:{lang}")
        if on_step:
            on_step(source, lang)
        try:
            found = source.find(request, lang)
        except SourceError as exc:
            if str(exc) not in outcome.problems:
                outcome.problems.append(str(exc))
            continue
        except Exception as exc:
            log.exception("Subtitle source %s failed", source.name)
            outcome.problems.append(f"{source.name}: {exc}")
            continue
        found = found.normalized() if found else None
        if found:
            outcome.found = found
            return outcome
    return outcome
