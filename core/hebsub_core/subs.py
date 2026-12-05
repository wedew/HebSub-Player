"""SRT parsing and writing, WebVTT output, text-encoding and language guessing."""
from __future__ import annotations

import re
from dataclasses import dataclass

_TIME = r"(\d{1,3}):(\d{2}):(\d{2})[,.](\d{1,3})"
_TIMING_LINE = re.compile(rf"^\s*{_TIME}\s*-->\s*{_TIME}")
_TAG = re.compile(r"<[^>]+>|\{\\[^}]*\}")
_HEBREW = re.compile(r"[֐-׿]")
_LATIN = re.compile(r"[A-Za-z]")

RLM = "‏"  # right-to-left mark


@dataclass(frozen=True)
class Cue:
    start: int  # milliseconds
    end: int
    text: str  # lines separated by "\n", no markup


def _ms(h: str, m: str, s: str, frac: str) -> int:
    return (int(h) * 3600 + int(m) * 60 + int(s)) * 1000 + int(frac.ljust(3, "0"))


def decode_subtitle_bytes(data: bytes, lang: str | None = None) -> str:
    """Decode a subtitle file. UTF-8 and UTF-16 are detected; otherwise the usual
    legacy Windows code page is assumed (1255 for Hebrew, 1252 for the rest)."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    if lang in (None, "he"):
        text = data.decode("cp1255", errors="replace")
        # Western text read as code page 1255 shows a few Hebrew letters (its accented
        # characters), but real Hebrew text is mostly Hebrew letters.
        if lang == "he" or len(_HEBREW.findall(text)) > len(_LATIN.findall(text)):
            return text
    return data.decode("cp1252", errors="replace")


def guess_language(text: str) -> str | None:
    """Return "he", "en" or None, judged by which alphabet dominates."""
    hebrew, latin = len(_HEBREW.findall(text)), len(_LATIN.findall(text))
    if hebrew + latin < 50:
        return None
    return "he" if hebrew > latin else "en"


def clean_text(text: str) -> str:
    lines = [_TAG.sub("", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def parse_srt(text: str) -> list[Cue]:
    """Parse SRT leniently: bad numbering, missing blank lines and markup are tolerated.
    Cues with no text after cleaning are dropped; the result is sorted by start time."""
    cues: list[Cue] = []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿").split("\n")
    i = 0
    while i < len(lines):
        match = _TIMING_LINE.match(lines[i])
        if not match:
            i += 1
            continue
        g = match.groups()
        start, end = _ms(*g[:4]), _ms(*g[4:])
        i += 1
        body: list[str] = []
        while i < len(lines) and lines[i].strip():
            # A cue number directly followed by a timing line starts the next cue.
            if lines[i].strip().isdigit() and i + 1 < len(lines) and _TIMING_LINE.match(lines[i + 1]):
                break
            if _TIMING_LINE.match(lines[i]):
                break
            body.append(lines[i])
            i += 1
        cleaned = clean_text("\n".join(body))
        if cleaned and end > start:
            cues.append(Cue(start, end, cleaned))
    cues.sort(key=lambda c: (c.start, c.end))
    return cues


def _stamp(ms: int, sep: str) -> str:
    ms = max(0, ms)
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, frac = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{frac:03d}"


def compose_srt(cues: list[Cue]) -> str:
    blocks = [
        f"{n}\n{_stamp(c.start, ',')} --> {_stamp(c.end, ',')}\n{c.text}\n"
        for n, c in enumerate(cues, 1)
    ]
    return "\n".join(blocks)


def add_rtl_marks(text: str) -> str:
    """Start every line that contains Hebrew with a right-to-left mark.

    Renderers (libass in mpv, WebVTT in browsers) take a line's direction from its
    first strong character, so a Hebrew line that begins with a Latin name, a digit or
    a dash would otherwise be laid out left-to-right with its punctuation on the wrong
    side. Lines with no Hebrew at all ("OK.", "42") are left alone."""
    return "\n".join(RLM + line if _HEBREW.search(line) and not line.startswith(RLM) else line
                     for line in text.split("\n"))


def with_rtl_marks(cues: list[Cue]) -> list[Cue]:
    return [Cue(c.start, c.end, add_rtl_marks(c.text)) for c in cues]


def compose_vtt(cues: list[Cue], lang: str = "he") -> str:
    """WebVTT for an HTML5 <video>. For Hebrew every line starts with a right-to-left
    mark, so lines beginning with a digit, Latin word or punctuation still get a
    right-to-left base direction (WebVTT takes it from the first strong character)."""
    out = ["WEBVTT", ""]
    for n, c in enumerate(cues, 1):
        text = c.text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        if lang == "he":
            text = add_rtl_marks(text)
        out += [str(n), f"{_stamp(c.start, '.')} --> {_stamp(c.end, '.')}", text, ""]
    return "\n".join(out)


def normalize_srt(text: str) -> str:
    """Parse and re-write, giving clean UTF-8 SRT with sequential numbering."""
    return compose_srt(parse_srt(text))


# --- legacy right-to-left punctuation ---------------------------------------------
# Many older Hebrew subtitle files were prepared for players without bidirectional
# text support: punctuation that belongs at the end of a line is stored at its start
# (".שלום" for "שלום.") and a leading dialogue dash is stored at the end. Modern
# renderers (mpv, browsers) apply the Unicode bidi rules, which puts such punctuation
# on the wrong side. These helpers detect that convention and restore logical order.
_LEADING_PUNCT = re.compile(r"^([.,!?:;…]+)(?=\s*\S)")
_TRAILING_PUNCT = re.compile(r"[.,!?:;…]$")
_TRAILING_DASH = re.compile(r"\s*-$")


def has_legacy_rtl_punctuation(cues: list[Cue]) -> bool:
    """True when the Hebrew lines mostly start, rather than end, with sentence punctuation."""
    leading = trailing = 0
    for cue in cues:
        for line in cue.text.split("\n"):
            if not _HEBREW.search(line):
                continue
            if _LEADING_PUNCT.match(line):
                leading += 1
            elif _TRAILING_PUNCT.search(line):
                trailing += 1
    return leading >= 5 and leading > trailing * 2


def _fix_legacy_line(line: str) -> str:
    if not _HEBREW.search(line):
        return line
    dash = ""
    if _TRAILING_DASH.search(line):  # "?מה קרה -"  ->  "- מה קרה?"
        line = _TRAILING_DASH.sub("", line)
        dash = "- "
    match = _LEADING_PUNCT.match(line)
    if match:
        line = line[match.end():].lstrip() + match.group(1)[::-1]
    return dash + line


def fix_legacy_rtl_punctuation(cues: list[Cue]) -> list[Cue]:
    """Restore logical order if the file uses the legacy convention; otherwise return it unchanged."""
    if not has_legacy_rtl_punctuation(cues):
        return cues
    return [Cue(c.start, c.end, "\n".join(_fix_legacy_line(line) for line in c.text.split("\n"))) for c in cues]
