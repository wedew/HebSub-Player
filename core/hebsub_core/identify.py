"""Work out what a video file is from its name (guessit). TMDB lookup is added in milestone 2."""
from __future__ import annotations

from pathlib import PurePath
from typing import Literal

from guessit import guessit
from pydantic import BaseModel


class ParsedName(BaseModel):
    type: Literal["movie", "episode"]
    title: str | None = None
    year: int | None = None
    season: int | None = None
    episode: int | None = None


def _first_int(value) -> int | None:
    # guessit returns a list for multi-episode files ("S01E01E02"); use the first.
    if isinstance(value, list):
        value = value[0] if value else None
    return int(value) if isinstance(value, int) else None


def parse_filename(filename: str) -> ParsedName:
    name = PurePath(filename).name
    guess = guessit(name)
    title = guess.get("title")
    if isinstance(title, list):
        title = title[0] if title else None
    # guessit splits "Dexter - Resurrection" into a title and an "alternative title".
    # Dropping the second half would point at a different show, so keep both.
    alternative = guess.get("alternative_title")
    if isinstance(alternative, list):
        alternative = " ".join(str(part) for part in alternative)
    if title and alternative:
        title = f"{title} {alternative}"
    kind = "episode" if guess.get("type") == "episode" else "movie"
    return ParsedName(
        type=kind,
        title=str(title) if title else None,
        year=_first_int(guess.get("year")),
        season=_first_int(guess.get("season")) if kind == "episode" else None,
        episode=_first_int(guess.get("episode")) if kind == "episode" else None,
    )
