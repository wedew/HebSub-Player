from __future__ import annotations

import httpx
import pytest

from hebsub_core.identify import parse_filename
from hebsub_core.providers.tmdb import TmdbClient, TmdbError

MOVIE = {
    "id": 603, "title": "The Matrix", "release_date": "1999-03-31", "overview": "A hacker...",
    "genres": [{"id": 28, "name": "Action"}, {"id": 878, "name": "Science Fiction"}],
    "credits": {"cast": [
        {"name": "Keanu Reeves", "character": "Neo", "gender": 2},
        {"name": "Carrie-Anne Moss", "character": "Trinity", "gender": 1},
        {"name": "Extra", "character": "", "gender": 0},
    ]},
}
SERIES = {
    "id": 1396, "name": "Breaking Bad", "first_air_date": "2008-01-20", "genres": [{"id": 18, "name": "Drama"}],
    "aggregate_credits": {"cast": [
        {"name": "Bryan Cranston", "gender": 2, "roles": [{"character": "Walter White"}]},
        {"name": "Anna Gunn", "gender": 1, "roles": [{"character": "Skyler White"}]},
    ]},
}
EPISODE_CREDITS = {
    "cast": [{"name": "Bryan Cranston", "character": "Walter White", "gender": 2}],
    "guest_stars": [{"name": "Krysten Ritter", "character": "Jane Margolis", "gender": 1}],
}


def client_with(routes: dict, seen: list | None = None, key: str = "v3key") -> TmdbClient:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        path = request.url.path.removeprefix("/3")
        if path not in routes:
            return httpx.Response(404, json={})
        body = routes[path]
        return httpx.Response(body, json={}) if isinstance(body, int) else httpx.Response(200, json=body)

    return TmdbClient(key, transport=httpx.MockTransport(handle))


def test_movie_lookup_returns_cast_with_genders():
    seen = []
    client = client_with({"/search/movie": {"results": [{"id": 603}]}, "/movie/603": MOVIE}, seen)
    info = client.lookup(parse_filename("The.Matrix.1999.1080p.mkv"))

    assert (info.tmdb_id, info.title, info.year, info.type) == (603, "The Matrix", 1999, "movie")
    assert info.genres == ["Action", "Science Fiction"]
    assert [(m.character, m.gender) for m in info.cast] == [("Neo", "male"), ("Trinity", "female")]
    assert dict(seen[0].url.params) == {"api_key": "v3key", "query": "The Matrix", "year": "1999"}


def test_episode_lookup_merges_episode_guests_and_series_regulars():
    client = client_with({
        "/search/tv": {"results": [{"id": 1396}]}, "/tv/1396": SERIES,
        "/tv/1396/season/2/episode/5/credits": EPISODE_CREDITS,
    })
    info = client.lookup(parse_filename("Breaking.Bad.S02E05.720p.mkv"))

    assert (info.tmdb_id, info.title, info.type) == (1396, "Breaking Bad", "episode")
    assert [(m.character, m.gender) for m in info.cast] == [
        ("Walter White", "male"), ("Jane Margolis", "female"), ("Skyler White", "female")]


def test_unknown_title_returns_none():
    assert client_with({"/search/movie": {"results": []}}).lookup(parse_filename("Zzzz.2020.mkv")) is None


def test_long_key_is_sent_as_a_bearer_token():
    seen = []
    token = "eyJ" + "x" * 200
    client_with({"/search/movie": {"results": []}}, seen, key=token).lookup(parse_filename("A.Film.2020.mkv"))
    assert seen[0].headers["Authorization"] == f"Bearer {token}" and "api_key" not in seen[0].url.params


def test_bad_key_is_reported():
    with pytest.raises(TmdbError, match="rejected the API key"):
        client_with({"/search/movie": 401}).lookup(parse_filename("A.Film.2020.mkv"))
