from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from hebsub_core.api import create_app
from hebsub_core.binaries import find_tool
from hebsub_core.cache import CacheStore
from hebsub_core.config import Settings, SettingsStore
from hebsub_core.pipeline import default_stages
from hebsub_core.providers.sync import SyncResult
from samples import ENGLISH_SRT, HEBREW_SRT

def _make_video(ffmpeg: str, path: Path, extra_inputs: list[str] = (), extra_args: list[str] = ()) -> None:
    subprocess.run(
        [ffmpeg, "-v", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=5",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
         *extra_inputs,
         "-c:v", "mpeg4", "-b:v", "1M", "-c:a", "aac", *extra_args, "-t", "5", str(path)],
        check=True, timeout=120,
    )


@pytest.fixture(scope="session")
def ffmpeg():
    path = find_tool("ffmpeg")
    if not path:
        pytest.skip("ffmpeg not available (run scripts/fetch_binaries.ps1)")
    return path


@pytest.fixture(scope="session")
def _video_master(ffmpeg, tmp_path_factory):
    path = tmp_path_factory.mktemp("master") / "master.mkv"
    _make_video(ffmpeg, path)
    return path


@pytest.fixture
def sample_video(_video_master, tmp_path):
    """A real 5-second video with a tone and no subtitles, alone in its own folder."""
    folder = tmp_path / "media"
    folder.mkdir()
    path = folder / "Test.Movie.2020.1080p.WEB.mkv"
    path.write_bytes(_video_master.read_bytes())
    return path


@pytest.fixture(scope="session")
def video_with_embedded_subs(ffmpeg, tmp_path_factory):
    """A video holding two text subtitle tracks: English (track 2) and Hebrew (track 3)."""
    folder = tmp_path_factory.mktemp("embedded")
    en, he = folder / "en.srt", folder / "he.srt"
    en.write_text(ENGLISH_SRT, encoding="utf-8")
    he.write_text(HEBREW_SRT, encoding="utf-8")
    path = folder / "Embedded.Show.S01E02.720p.mkv"
    _make_video(
        ffmpeg, path,
        extra_inputs=["-i", str(en), "-i", str(he)],
        extra_args=["-map", "0:v", "-map", "1:a", "-map", "2:s", "-map", "3:s", "-c:s", "srt",
                    "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=heb"],
    )
    en.unlink()
    he.unlink()
    return path


# --- fakes -------------------------------------------------------------------------
class FakeSyncer:
    """Pretends to sync: copies the subtitle, shifted so tests can tell it ran."""

    def __init__(self, name: str = "fake-sync", ok: bool = True) -> None:
        self.name, self.ok, self.calls = name, ok, 0

    def sync(self, video, subtitle_in, subtitle_out) -> SyncResult:
        self.calls += 1
        if not self.ok:
            return SyncResult(False, self.name, detail="no match")
        text = Path(subtitle_in).read_text(encoding="utf-8").replace("00:00:01,000", "00:00:01,250")
        Path(subtitle_out).write_text(text, encoding="utf-8")
        return SyncResult(True, self.name, offset_seconds=0.25, detail="shifted")


class FakeOpenSubtitles:
    """An in-memory stand-in for api.opensubtitles.com, used through httpx.MockTransport."""

    def __init__(self) -> None:
        self.by_hash: dict[str, list[dict]] = {}  # language -> results for a moviehash search
        self.by_name: dict[str, list[dict]] = {}  # language -> results for a title search
        self.files: dict[int, bytes] = {}
        self.searches: list[dict] = []
        self.downloads: list[int] = []
        self.logins = 0
        self.quota_exceeded = False
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "dl.test":
            return httpx.Response(200, content=self.files[int(request.url.path.strip("/"))])
        assert request.headers["Api-Key"] and request.headers["User-Agent"].startswith("HebSubPlayer v")
        path = request.url.path
        if path.endswith("/subtitles"):
            params = dict(request.url.params)
            self.searches.append(params)
            table = self.by_hash if "moviehash" in params else self.by_name
            return httpx.Response(200, json={"data": table.get(params["languages"], [])})
        if path.endswith("/login"):
            self.logins += 1
            return httpx.Response(200, json={"token": "jwt", "base_url": "api.opensubtitles.com"})
        if path.endswith("/download"):
            if self.quota_exceeded:
                return httpx.Response(406, json={"message": "You have downloaded your allowed 5 subtitles for 24h."})
            file_id = json.loads(request.content)["file_id"]
            self.downloads.append(file_id)
            return httpx.Response(200, json={"link": f"https://dl.test/{file_id}", "remaining": 4})
        return httpx.Response(404, json={"message": "not found"})


@pytest.fixture
def opensubtitles():
    return FakeOpenSubtitles()


class FakeBackend:
    """Stands in for Gemini. By default it "translates" every requested line to
    "תרגום <id>". ``script`` can queue other answers (strings) or errors to return first."""

    name = "fake:model"

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.script: list = []

    def generate(self, *, system, prompt, audio, audio_mime, schema) -> str:
        self.calls.append({"system": system, "prompt": prompt, "audio": audio, "audio_mime": audio_mime})
        if self.script:
            answer = self.script.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if answer is not None:
                return answer
        return self.answer_for(prompt)

    @staticmethod
    def requested_ids(prompt: str) -> list[int]:
        payload = json.loads(prompt[prompt.index("{"):])
        return [item["id"] for item in payload["translate"]]

    @classmethod
    def answer_for(cls, prompt: str) -> str:
        return json.dumps({"translations": [{"id": i, "he": f"תרגום {i}"} for i in cls.requested_ids(prompt)]},
                          ensure_ascii=False)


@pytest.fixture
def backend():
    return FakeBackend()


# --- service fixtures ----------------------------------------------------------------
@pytest.fixture
def store(tmp_path):
    store = SettingsStore(tmp_path / "config" / "settings.json")
    # Never download a Whisper model or call real services from the test suite.
    # A TMDB key is present so jobs carry no "key is not set" note; the lookups are faked.
    store.save(Settings(whisper_enabled=False, tmdb_api_key="tmdb-key"))
    return store


@pytest.fixture
def cache(tmp_path):
    return CacheStore(tmp_path / "cache")


@pytest.fixture
def syncer():
    return FakeSyncer()


@pytest.fixture
def client(store, cache, syncer, opensubtitles, backend):
    """The real API and pipeline, with the network (OpenSubtitles, TMDB) and the syncers faked."""
    no_tmdb = httpx.MockTransport(lambda request: httpx.Response(200, json={"results": []}))
    stages = default_stages(store, cache, syncers=[syncer],
                            opensubtitles_transport=opensubtitles.transport, tmdb_transport=no_tmdb,
                            backend_factory=lambda settings: backend,
                            clip=lambda video, start, end: b"audio-bytes",
                            parallel=1)  # one request at a time keeps the order of calls predictable
    with TestClient(create_app(token="", settings_store=store, cache=cache, stages=stages)) as c:
        yield c


def _wait_for_job(client: TestClient, job_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/jobs/{job_id}").json()
        if job["status"] in ("done", "error", "cancelled"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish: {job}")


@pytest.fixture
def wait_for_job():
    return _wait_for_job


@pytest.fixture
def run_job(client):
    """Start a job and wait for it: ``run_job(path=...)`` or ``run_job(filename=..., ...)``."""

    def run(**body) -> dict:
        created = client.post("/jobs", json=body)
        assert created.status_code == 201, created.text
        return _wait_for_job(client, created.json()["id"])

    return run
