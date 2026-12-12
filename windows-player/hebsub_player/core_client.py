"""HTTP client for the core service, plus a Qt thread that follows one job's events."""
from __future__ import annotations

import json

import httpx
from PySide6.QtCore import QThread, Signal


class CoreClient:
    def __init__(self, base_url: str, token: str | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def _client(self, timeout: float | None = 10.0) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, headers=self.headers, timeout=timeout)

    def create_job(self, path: str) -> dict:
        with self._client() as c:
            r = c.post("/jobs", json={"path": path})
            if r.status_code >= 400:
                raise RuntimeError(_error_text(r))
            return r.json()

    def get_subtitles(self, job_id: str) -> tuple[str, str]:
        """Return (SRT text, language) of the best subtitle the job has right now."""
        with self._client() as c:
            r = c.get(f"/jobs/{job_id}/subtitles.srt")
            if r.status_code >= 400:
                raise RuntimeError(_error_text(r))
            return r.text, r.headers.get("x-subtitle-language", "")

    def set_playhead(self, job_id: str, position: float) -> None:
        with self._client(timeout=3.0) as c:
            c.post(f"/jobs/{job_id}/playhead", json={"position": position})

    def cancel_job(self, job_id: str) -> None:
        with self._client(timeout=3.0) as c:
            c.post(f"/jobs/{job_id}/cancel")

    def get_settings(self) -> dict:
        with self._client() as c:
            r = c.get("/settings")
            r.raise_for_status()
            return r.json()

    def get_usage(self) -> dict:
        """The estimate of how many words can still be translated today; ``text`` is ready to show."""
        with self._client(timeout=3.0) as c:
            r = c.get("/usage")
            r.raise_for_status()
            return r.json()

    def get_lan(self) -> dict:
        with self._client() as c:
            r = c.get("/lan")
            r.raise_for_status()
            return r.json()

    def forget_device(self, device_id: str) -> None:
        with self._client() as c:
            c.delete(f"/lan/devices/{device_id}").raise_for_status()

    def put_settings(self, changes: dict) -> dict:
        with self._client() as c:
            r = c.put("/settings", json=changes)
            if r.status_code >= 400:
                raise RuntimeError(_error_text(r))
            return r.json()

    def iter_job_events(self, job_id: str):
        """Yield job snapshots (dicts) as the service reports them, until the job finishes."""
        with self._client(timeout=None) as c, c.stream("GET", f"/jobs/{job_id}/events") as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if line.startswith("data: "):
                    yield json.loads(line[6:])["job"]


def _error_text(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None
    return str(detail) if detail else f"Core service error {response.status_code}"


class JobWatcher(QThread):
    """Starts a job for a file and emits every state change. One watcher per opened file."""

    updated = Signal(dict)  # job snapshot
    failed = Signal(str)  # could not reach the service / start the job

    def __init__(self, client: CoreClient, path: str, parent=None) -> None:
        super().__init__(parent)
        self._client = client
        self._path = path
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            job = self._client.create_job(self._path)
            if self._cancelled:
                return
            self.updated.emit(job)
            for snapshot in self._client.iter_job_events(job["id"]):
                if self._cancelled:
                    return
                self.updated.emit(snapshot)
        except Exception as exc:  # network or service failure: show it, keep playing
            if not self._cancelled:
                self.failed.emit(str(exc))
