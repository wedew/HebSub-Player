from __future__ import annotations

import logging
from typing import Callable

import httpx

from ..cache import CacheStore
from ..config import Settings
from ..identify import parse_filename
from ..jobs import JobContext, JobMode, StageError, StageName
from ..media import ProbeError, probe
from ..moviehash import FileTooSmallError, moviehash, moviehash_from_url
from ..providers.tmdb import TitleInfo, TmdbClient, TmdbError

log = logging.getLogger(__name__)


class IdentifyStage:
    """Parse the filename, hash the file and read its streams (full mode), then look
    the title up on TMDB for the cast list. The TMDB result is cached per file."""

    name = StageName.identifying

    def __init__(self, get_settings: Callable[[], Settings], cache: CacheStore,
                 tmdb_transport: httpx.BaseTransport | None = None) -> None:
        self._get_settings = get_settings
        self._cache = cache
        self._tmdb_transport = tmdb_transport

    def run(self, ctx: JobContext) -> None:
        job = ctx.job
        parsed = parse_filename(job.media.filename)
        ctx.update(parsed=parsed)
        if job.mode is JobMode.full:
            size = job.media.size
            try:
                if job.media.path:
                    file_hash = moviehash(job.media.path)
                else:
                    file_hash, size = moviehash_from_url(job.media.url)
                info = probe(job.media.source)
            except (ProbeError, FileTooSmallError) as exc:
                raise StageError(str(exc)) from exc
            except OSError as exc:
                where = "the file" if job.media.path else "the video from the device that is playing it"
                raise StageError(f"Cannot read {where}: {exc.strerror or exc}") from exc
            job = ctx.update_media(moviehash=file_hash, size=size, duration=info.duration, streams=info.streams)
        # In metadata-only mode the client already supplied size, duration and hash.

        entry = self._cache.entry(job.media.moviehash)
        entry.update_meta(filename=job.media.filename, size=job.media.size, parsed=parsed.model_dump())
        title = self._title_info(entry, parsed)
        if title:
            ctx.state["title_info"] = title
            ctx.update(title=title.title)

    def _title_info(self, entry, parsed) -> TitleInfo | None:
        cached = entry.meta().get("title_info")
        if cached:
            try:
                return TitleInfo.model_validate(cached)
            except ValueError:
                pass
        key = self._get_settings().tmdb_api_key
        if not key:
            return None
        client = TmdbClient(key, transport=self._tmdb_transport)
        try:
            title = client.lookup(parsed)
        except TmdbError as exc:
            # The cast list improves translation but nothing depends on it: carry on.
            log.warning("TMDB lookup failed: %s", exc)
            return None
        finally:
            client.close()
        if title:
            entry.update_meta(title_info=title.model_dump())
        return title
