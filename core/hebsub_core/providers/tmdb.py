"""TMDB lookup: official title, genres and the cast with character names and genders.

The cast list is what lets the translator choose Hebrew grammatical gender.
This product uses the TMDB API but is not endorsed or certified by TMDB.
"""
from __future__ import annotations

from typing import Literal

import httpx
from pydantic import BaseModel

from ..identify import ParsedName

BASE_URL = "https://api.themoviedb.org/3"
_GENDERS = {1: "female", 2: "male", 3: "non-binary"}
MAX_CAST = 30


class TmdbError(RuntimeError):
    pass


class CastMember(BaseModel):
    actor: str
    character: str
    gender: Literal["female", "male", "non-binary"] | None = None


class TitleInfo(BaseModel):
    tmdb_id: int
    type: Literal["movie", "episode"]
    title: str
    year: int | None = None
    genres: list[str] = []
    overview: str = ""
    cast: list[CastMember] = []


def _year(date: str | None) -> int | None:
    return int(date[:4]) if date and date[:4].isdigit() else None


def _cast(entries: list[dict]) -> list[CastMember]:
    members = []
    for person in entries:
        # Series-wide credits list several roles per actor; the first is the main one.
        character = person.get("character") or ((person.get("roles") or [{}])[0].get("character")) or ""
        if person.get("name") and character:
            members.append(CastMember(actor=person["name"], character=character,
                                      gender=_GENDERS.get(person.get("gender"))))
    return members


class TmdbClient:
    def __init__(self, key: str, transport: httpx.BaseTransport | None = None) -> None:
        # TMDB issues two credentials: a short v3 "API key" and a long v4 "read access token".
        bearer = len(key) > 40
        self._http = httpx.Client(
            base_url=BASE_URL, timeout=15, transport=transport,
            params=None if bearer else {"api_key": key},
            headers={"Authorization": f"Bearer {key}"} if bearer else None,
        )

    def close(self) -> None:
        self._http.close()

    def _get(self, url: str, **params) -> dict | None:
        try:
            response = self._http.get(url, params={k: v for k, v in params.items() if v is not None})
        except httpx.HTTPError as exc:
            raise TmdbError(f"Could not reach TMDB: {exc}") from exc
        if response.status_code == 404:
            return None
        if response.status_code == 401:
            raise TmdbError("TMDB rejected the API key")
        if response.status_code >= 400:
            raise TmdbError(f"TMDB error {response.status_code}")
        return response.json()

    def lookup(self, parsed: ParsedName) -> TitleInfo | None:
        if not parsed.title:
            return None
        return self._episode(parsed) if parsed.type == "episode" else self._movie(parsed)

    def _movie(self, parsed: ParsedName) -> TitleInfo | None:
        results = (self._get("/search/movie", query=parsed.title, year=parsed.year) or {}).get("results")
        if not results and parsed.year:  # the year in a filename is sometimes off by one
            results = (self._get("/search/movie", query=parsed.title) or {}).get("results")
        if not results:
            return None
        details = self._get(f"/movie/{results[0]['id']}", append_to_response="credits") or {}
        return TitleInfo(
            tmdb_id=results[0]["id"], type="movie",
            title=details.get("title") or results[0].get("title") or parsed.title,
            year=_year(details.get("release_date")),
            genres=[g["name"] for g in details.get("genres") or []],
            overview=details.get("overview") or "",
            cast=_cast((details.get("credits") or {}).get("cast") or [])[:MAX_CAST],
        )

    def _episode(self, parsed: ParsedName) -> TitleInfo | None:
        results = (self._get("/search/tv", query=parsed.title, first_air_date_year=parsed.year) or {}).get("results")
        if not results and parsed.year:
            results = (self._get("/search/tv", query=parsed.title) or {}).get("results")
        if not results:
            return None
        series_id = results[0]["id"]
        details = self._get(f"/tv/{series_id}", append_to_response="aggregate_credits") or {}
        cast: list[CastMember] = []
        if parsed.season is not None and parsed.episode is not None:
            episode = self._get(f"/tv/{series_id}/season/{parsed.season}/episode/{parsed.episode}/credits") or {}
            cast = _cast((episode.get("cast") or []) + (episode.get("guest_stars") or []))
        # Fill up with the series regulars the episode credits did not list.
        seen = {(m.actor, m.character) for m in cast}
        for member in _cast((details.get("aggregate_credits") or {}).get("cast") or []):
            if (member.actor, member.character) not in seen:
                cast.append(member)
        return TitleInfo(
            tmdb_id=series_id, type="episode",
            title=details.get("name") or results[0].get("name") or parsed.title,
            year=_year(details.get("first_air_date")),
            genres=[g["name"] for g in details.get("genres") or []],
            overview=details.get("overview") or "",
            cast=cast[:MAX_CAST],
        )
