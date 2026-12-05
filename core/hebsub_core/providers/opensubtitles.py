"""OpenSubtitles REST API (https://api.opensubtitles.com/api/v1), called directly with httpx.

Search is free; each /download counts against a daily quota (5 per day with only an
API key, more when logged in), so every download is cached by the caller.
"""
from __future__ import annotations

import re
import time
from typing import Callable

import httpx

from .. import __version__
from ..config import Settings
from ..identify import ParsedName
from ..jobs import MatchType
from ..subs import decode_subtitle_bytes
from .base import FoundSubtitle, SearchRequest, SourceError

BASE_URL = "https://api.opensubtitles.com/api/v1"
USER_AGENT = f"HebSubPlayer v{__version__}"
_WORD = re.compile(r"[a-z0-9]+")


class OpenSubtitlesClient:
    def __init__(self, api_key: str, username: str = "", password: str = "",
                 transport: httpx.BaseTransport | None = None) -> None:
        self._username, self._password = username, password
        self._logged_in = False
        self._transport = transport
        self._http = httpx.Client(
            base_url=BASE_URL, timeout=20, follow_redirects=True, transport=transport,
            headers={"Api-Key": api_key, "User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        # Download links are plain file URLs on another host; the API key is not sent to them.
        self._files = httpx.Client(timeout=30, follow_redirects=True, transport=transport,
                                   headers={"User-Agent": USER_AGENT})

    def close(self) -> None:
        self._http.close()
        self._files.close()

    def _request(self, method: str, url: str, **kwargs) -> dict:
        for attempt in range(2):
            try:
                response = self._http.request(method, url, **kwargs)
            except httpx.HTTPError as exc:
                raise SourceError(f"Could not reach OpenSubtitles: {exc}") from exc
            if response.status_code == 429 and attempt == 0:
                time.sleep(1.5)
                continue
            break
        if response.status_code < 400:
            try:
                return response.json()
            except ValueError as exc:
                raise SourceError("OpenSubtitles sent an unreadable reply") from exc
        try:
            message = response.json().get("message") or ""
        except ValueError:
            message = ""
        if response.status_code == 401 and url == "/login":
            raise SourceError("OpenSubtitles rejected the username or password")
        if response.status_code in (401, 403):
            raise SourceError("OpenSubtitles rejected the API key")
        if response.status_code == 406:
            raise SourceError(f"OpenSubtitles daily download limit reached. {message}".strip())
        if response.status_code == 429:
            raise SourceError("OpenSubtitles is rate-limiting requests; try again in a minute")
        raise SourceError(f"OpenSubtitles error {response.status_code}. {message}".strip())

    def _login_if_configured(self) -> None:
        """Logging in is optional; it only raises the download quota to the user's own."""
        if self._logged_in or not (self._username and self._password):
            return
        data = self._request("POST", "/login", json={"username": self._username, "password": self._password})
        self._http.headers["Authorization"] = f"Bearer {data['token']}"
        if data.get("base_url"):  # VIP users are moved to another host
            self._http.base_url = f"https://{data['base_url']}/api/v1"
        self._logged_in = True

    def search(self, **params) -> list[dict]:
        # The API asks for lowercase values and alphabetically sorted parameters, defaults omitted.
        clean = {k: str(v).lower() for k, v in sorted(params.items()) if v not in (None, "")}
        return self._request("GET", "/subtitles", params=clean).get("data") or []

    def download(self, file_id: int) -> bytes:
        self._login_if_configured()
        data = self._request("POST", "/download", json={"file_id": file_id})
        link = data.get("link")
        if not link:
            raise SourceError(f"OpenSubtitles gave no download link. {data.get('message', '')}".strip())
        try:
            response = self._files.get(link)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise SourceError(f"Could not download the subtitle file: {exc}") from exc
        return response.content


def _release_overlap(release: str, filename: str) -> int:
    """How many name tokens (group, source, resolution...) the release shares with our file.
    A subtitle made for the same release is the most likely to be in sync."""
    return len(set(_WORD.findall(release.lower())) & set(_WORD.findall(filename.lower())))


def is_same_title(attrs: dict, parsed: ParsedName) -> bool:
    """Guard for free-text searches, which can return unrelated titles: the result must be
    for the title (and season/episode, and roughly the year) parsed from our file name."""
    feature = attrs.get("feature_details") or {}
    wanted = set(_WORD.findall((parsed.title or "").lower()))
    names = [feature[key] for key in ("parent_title", "title", "movie_name") if feature.get(key)]
    if wanted and names and not any(wanted <= set(_WORD.findall(name.lower())) for name in names):
        return False
    if parsed.type == "episode":
        for key, value in (("season_number", parsed.season), ("episode_number", parsed.episode)):
            if value is not None and feature.get(key) not in (None, value):
                return False
        # A year in an episode's file name is when the series (or season) began, so an
        # episode dated before it belongs to an older series of the same name.
        if parsed.year and feature.get("year") and int(feature["year"]) < parsed.year - 1:
            return False
    elif parsed.year and feature.get("year") and abs(int(feature["year"]) - parsed.year) > 1:
        return False
    return True


def pick_best(results: list[dict], filename: str, hash_only: bool,
              title_check: ParsedName | None = None) -> dict | None:
    """Choose one search result: exact-hash matches first, then same release, trusted, popular.
    With ``title_check``, results for a different title are ignored."""
    scored = []
    for item in results:
        attrs = item.get("attributes") or {}
        files = attrs.get("files") or []
        if len(files) != 1 or not files[0].get("file_id"):
            continue  # multi-part subtitles do not fit a single video file
        hash_match = bool(attrs.get("moviehash_match"))
        if hash_only and not hash_match:
            continue
        if title_check is not None and not hash_match and not is_same_title(attrs, title_check):
            continue
        score = (
            hash_match,
            _release_overlap(attrs.get("release") or "", filename),
            bool(attrs.get("from_trusted")),
            int(attrs.get("download_count") or 0),
        )
        scored.append((score, item))
    return max(scored, key=lambda pair: pair[0])[1] if scored else None


class OpenSubtitlesSource:
    name = "opensubtitles"

    def __init__(self, get_settings: Callable[[], Settings],
                 transport: httpx.BaseTransport | None = None) -> None:
        self._get_settings = get_settings
        self._transport = transport
        self._client: OpenSubtitlesClient | None = None
        self._client_key: tuple | None = None

    def _client_for(self, settings: Settings) -> OpenSubtitlesClient:
        key = (settings.opensubtitles_api_key, settings.opensubtitles_username, settings.opensubtitles_password)
        if self._client is None or key != self._client_key:
            if self._client:
                self._client.close()
            self._client = OpenSubtitlesClient(*key, transport=self._transport)
            self._client_key = key
        return self._client

    def find(self, request: SearchRequest, lang: str) -> FoundSubtitle | None:
        settings = self._get_settings()
        if not settings.opensubtitles_api_key:
            raise SourceError("The OpenSubtitles API key is not set (open Settings to add it)")
        client = self._client_for(settings)

        # 1. Exact file match by moviehash: made for this very file.
        results = client.search(moviehash=request.moviehash, languages=lang, ai_translated="exclude")
        best, match = pick_best(results, request.filename, hash_only=True), MatchType.hash
        # 2. Match by title (and season/episode).
        if best is None:
            results = client.search(**self._name_query(request), languages=lang, ai_translated="exclude")
            # A search by TMDB id is exact; a search by words needs the title checked.
            check = None if request.tmdb_id else request.parsed
            best, match = pick_best(results, request.filename, hash_only=False, title_check=check), MatchType.name
        if best is None:
            return None

        attrs = best["attributes"]
        data = client.download(attrs["files"][0]["file_id"])
        return FoundSubtitle(lang, decode_subtitle_bytes(data, lang), match, needs_sync=True,
                             detail=attrs.get("release") or attrs["files"][0].get("file_name") or "")

    @staticmethod
    def _name_query(request: SearchRequest) -> dict:
        parsed = request.parsed
        if parsed.type == "episode":
            query: dict = {"type": "episode", "season_number": parsed.season, "episode_number": parsed.episode}
            if request.tmdb_id:
                query["parent_tmdb_id"] = request.tmdb_id
            else:
                query["query"] = parsed.title or request.filename
            return query
        if request.tmdb_id:
            return {"type": "movie", "tmdb_id": request.tmdb_id}
        return {"type": "movie", "query": parsed.title or request.filename, "year": parsed.year}
