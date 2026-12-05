"""The HTTP API. Every client (Windows player now, webOS later) uses only this."""
from __future__ import annotations

import asyncio
import hmac
import os
from pathlib import Path
from typing import Sequence
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel

from .. import __version__
from ..cache import CacheStore
from ..config import SettingsStore
from ..jobs import Job, JobManager, JobRequest, JobStatus, Stage
from ..lan import LanAccess, PairingError
from ..media import VIDEO_EXTENSIONS, is_video_file
from ..pipeline import default_stages
from ..subs import compose_srt, compose_vtt, parse_srt, with_rtl_marks

_MEDIA_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mkv": "video/x-matroska", ".webm": "video/webm",
    ".avi": "video/x-msvideo", ".mov": "video/quicktime", ".ts": "video/mp2t",
}


class LibraryFolders(BaseModel):
    folders: list[str]


class PairRequest(BaseModel):
    code: str
    device_name: str = "Device"


# Addresses that mean "this PC". "testclient" is the host name Starlette's test client reports.
_LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}


class Playhead(BaseModel):
    position: float  # seconds from the start of the video


class LibraryItem(BaseModel):
    path: str
    name: str
    folder: str
    size: int


def _with_host(url: str, host: str) -> str:
    """``url`` with its host replaced by ``host``; the port, path and query are kept."""
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        port = None
    address = f"[{host}]" if ":" in host else host
    return urlunsplit(("http", f"{address}:{port}" if port else address, parts.path, parts.query, ""))


def create_app(
    *,
    token: str | None = None,
    settings_store: SettingsStore | None = None,
    cache: CacheStore | None = None,
    stages: Sequence[Stage] | None = None,
) -> FastAPI:
    """Build the service.

    Who may call:
    - the local player, with ``token`` (``Authorization: Bearer <token>`` or ``?token=``);
      when no token is configured, requests from this PC itself are trusted;
    - a paired LAN device, with the token it received from ``POST /pair``. Devices cannot
      read or change settings, and can only open videos inside the library folders.
    ``/health`` and ``/pair`` need no token.
    """
    token = token if token is not None else os.environ.get("HEBSUB_TOKEN") or None
    store = settings_store or SettingsStore()
    cache = cache or CacheStore()
    manager = JobManager(stages if stages is not None else default_stages(store, cache))

    app = FastAPI(title="HebSub Player core", version=__version__)
    app.state.jobs = manager
    app.state.settings = store
    app.state.cache = cache
    lan = LanAccess(store)
    app.state.lan = lan
    # A TV app is a web page from another origin. Access is by token, never by cookie,
    # so allowing any origin does not widen who can call.
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
                       expose_headers=["X-Subtitle-Language", "Content-Range", "Accept-Ranges"])

    def require_token(request: Request) -> None:
        """Work out who is calling: "local" (the player on this PC) or "device" (paired over LAN)."""
        supplied = request.query_params.get("token", "")
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            supplied = header[7:].strip()
        from_this_pc = (request.client.host if request.client else "") in _LOOPBACK
        if token and supplied and hmac.compare_digest(supplied.encode(), token.encode()):
            request.state.role = "local"
        elif not token and from_this_pc:
            request.state.role = "local"
        elif lan.enabled and lan.is_device_token(supplied):
            request.state.role = "device"
        else:
            raise HTTPException(401, "Missing or wrong access token")

    def require_local(request: Request) -> None:
        if getattr(request.state, "role", None) != "local":
            raise HTTPException(403, "Only the player on this PC can do that")

    def in_library(path: Path) -> bool:
        folders = [Path(f).resolve() for f in store.load().library_folders]
        return is_video_file(path) and any(path.is_relative_to(folder) for folder in folders)

    def job_or_404(job_id: str) -> Job:
        try:
            return manager.get(job_id)
        except KeyError:
            raise HTTPException(404, "No such job") from None

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "service": "hebsub-core", "version": __version__}

    @app.post("/pair")
    def pair(body: PairRequest) -> dict:
        """A LAN device sends the pairing code shown on the PC and receives its access token."""
        try:
            return {"token": lan.pair(body.code, body.device_name), "service": "hebsub-core", "version": __version__}
        except PairingError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    api = APIRouter(dependencies=[Depends(require_token)])
    local_only = [Depends(require_local)]

    # --- LAN access (managed from the player only) -----------------------------
    @api.get("/lan", dependencies=local_only)
    def lan_status() -> dict:
        return lan.status()

    @api.delete("/lan/devices/{device_id}", dependencies=local_only, status_code=204)
    def lan_forget(device_id: str) -> None:
        if not lan.remove(device_id):
            raise HTTPException(404, "No such device")

    # --- settings (hold the API keys: never available to LAN devices) -----------
    @api.get("/settings", dependencies=local_only)
    def get_settings() -> dict:
        return store.load().public_view()

    @api.put("/settings", dependencies=local_only)
    def put_settings(changes: dict) -> dict:
        changes.pop("lan_devices", None)
        try:
            return store.update(changes).public_view()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    # --- library --------------------------------------------------------------
    @api.get("/library/folders")
    def get_folders() -> LibraryFolders:
        return LibraryFolders(folders=store.load().library_folders)

    @api.put("/library/folders", dependencies=local_only)
    def put_folders(body: LibraryFolders) -> LibraryFolders:
        missing = [f for f in body.folders if not Path(f).is_dir()]
        if missing:
            raise HTTPException(400, f"Not a folder: {missing[0]}")
        folders = list(dict.fromkeys(str(Path(f).resolve()) for f in body.folders))
        return LibraryFolders(folders=store.update({"library_folders": folders}).library_folders)

    @api.get("/library")
    def scan_library() -> list[LibraryItem]:
        items: list[LibraryItem] = []
        for folder in store.load().library_folders:
            root = Path(folder)
            if not root.is_dir():
                continue
            for dirpath, _dirs, files in os.walk(root):
                for name in files:
                    if Path(name).suffix.lower() in VIDEO_EXTENSIONS:
                        full = Path(dirpath) / name
                        try:
                            size = full.stat().st_size
                        except OSError:
                            continue
                        items.append(LibraryItem(path=str(full), name=name, folder=folder, size=size))
        return sorted(items, key=lambda i: i.path.lower())

    def video_response(path: Path) -> FileResponse:
        if not path.is_file():
            raise HTTPException(404, "File not found")
        # FileResponse handles Range requests (206 Partial Content) itself.
        media_type = _MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
        return FileResponse(path, media_type=media_type)

    @api.get("/library/video")
    def library_video(path: str = Query(...)) -> FileResponse:
        """Stream a library file. Only files inside a configured library folder are served."""
        target = Path(path).resolve()
        if not in_library(target):
            raise HTTPException(403, "That file is not inside a library folder")
        return video_response(target)

    # --- jobs -----------------------------------------------------------------
    @api.post("/jobs", status_code=201)
    def create_job(request: JobRequest, http: Request) -> Job:
        if request.url and not request.path and http.state.role == "device":
            # A device may only offer files it serves itself: whatever host it wrote,
            # the video and its subtitles are fetched from the address that is calling.
            caller = http.client.host if http.client else ""
            request.url = _with_host(request.url, caller)
            for sidecar in request.sidecars:
                sidecar.url = _with_host(sidecar.url, caller)
            if request.save_url:
                request.save_url = _with_host(request.save_url, caller)
        if request.path and http.state.role == "device" and not in_library(Path(request.path).resolve()):
            # A LAN device may only open what the PC's owner put in the library.
            raise HTTPException(403, "That file is not inside a library folder")
        if request.path and not Path(request.path).is_file():
            raise HTTPException(400, f"File not found: {request.path}")
        return manager.create(request)

    @api.get("/jobs")
    def list_jobs() -> list[Job]:
        return manager.list()

    @api.get("/jobs/{job_id}")
    def get_job(job_id: str) -> Job:
        return job_or_404(job_id)

    @api.get("/jobs/{job_id}/events")
    async def job_events(job_id: str, request: Request, after: int = 0) -> StreamingResponse:
        """Server-sent events: one ``job`` event per state change, ending when the job finishes."""
        job_or_404(job_id)
        last_id = request.headers.get("last-event-id", "")
        seq = int(last_id) if last_id.isdigit() else after

        async def stream():
            nonlocal seq
            quiet = 0.0
            while True:
                events = manager.events_after(job_id, seq)
                for event in events:
                    seq = event.seq
                    yield f"id: {event.seq}\nevent: {event.type}\ndata: {event.model_dump_json()}\n\n"
                if events:
                    quiet = 0.0
                    if events[-1].job.status.finished:
                        return
                if await request.is_disconnected():
                    return
                await asyncio.sleep(0.2)
                quiet += 0.2
                if quiet >= 15:
                    quiet = 0.0
                    yield ": keep-alive\n\n"

        return StreamingResponse(
            stream(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @api.post("/jobs/{job_id}/playhead", status_code=204)
    def set_playhead(job_id: str, body: Playhead) -> None:
        """Tell the service where the viewer is, so that part is translated first.
        Clients send this after a seek and every few seconds during playback."""
        job_or_404(job_id)
        manager.set_playhead(job_id, body.position)

    @api.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> Job:
        """Stop working on a job (the viewer opened something else). Finished parts stay cached."""
        job_or_404(job_id)
        return manager.cancel(job_id)

    @api.get("/jobs/{job_id}/video")
    def job_video(job_id: str, http: Request) -> FileResponse:
        job = job_or_404(job_id)
        if not job.media.path:
            raise HTTPException(409, "The video of this job is not on this PC, so it cannot be streamed from here")
        if http.state.role == "device" and not in_library(Path(job.media.path).resolve()):
            # A job the PC's own player started for a file outside the library stays private.
            raise HTTPException(403, "That file is not inside a library folder")
        return video_response(Path(job.media.path))

    @api.get("/jobs/{job_id}/subtitles.{fmt}")
    def job_subtitles(job_id: str, fmt: str):
        """The best subtitle available right now: Hebrew when it exists, otherwise English.
        ``X-Subtitle-Language`` says which. WebVTT is for HTML5 players (webOS)."""
        job = job_or_404(job_id)
        if fmt not in ("srt", "vtt"):
            raise HTTPException(404, "Subtitles are available as .srt or .vtt")
        best = cache.entry(job.media.moviehash).best_subtitle() if job.subtitles_ready else None
        if best is None:
            raise HTTPException(404, "Subtitles are not ready for this job")
        lang, path = best
        cues = parse_srt(path.read_text(encoding="utf-8"))
        headers = {"X-Subtitle-Language": lang, "Cache-Control": "no-store"}
        if fmt == "vtt":
            return Response(compose_vtt(cues, lang), media_type="text/vtt; charset=utf-8", headers=headers)
        # Stored subtitles are plain text; direction marks are added only when serving.
        text = compose_srt(with_rtl_marks(cues) if lang == "he" else cues)
        return Response(text, media_type="application/x-subrip; charset=utf-8", headers=headers)

    app.include_router(api)
    return app
