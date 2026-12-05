"""Full mode for a video the client serves over HTTP (a TV playing from its USB drive)."""
from __future__ import annotations

import functools
import json
import threading
from pathlib import Path
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import pytest

from hebsub_core.api.app import _with_host
from hebsub_core.moviehash import moviehash, moviehash_from_url
from samples import ENGLISH_SRT


class _RangeHandler(SimpleHTTPRequestHandler):
    """Static files with single-range support, which http.server lacks."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.translate_path(self.path)
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            self.send_error(404)
            return
        header = self.headers.get("Range")
        if header:
            first, _, last = header.split("=")[1].partition("-")
            start = int(first) if first else len(data) - int(last)
            end = min(int(last), len(data) - 1) if first and last else len(data) - 1
            body = data[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        else:
            body = data
            self.send_response(200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self):
        """Like the TV's file server: saves the body as <video stem>.srt and reports the path."""
        body = self.rfile.read(int(self.headers["Content-Length"]))
        target = Path(self.translate_path(self.path)).with_suffix(".srt")
        if target.exists():
            self.send_response(409)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        target.write_bytes(body)
        answer = json.dumps({"saved": target.as_posix()}).encode()
        self.send_response(201)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


@pytest.fixture
def served(sample_video):
    """Serves the sample video's folder; returns a function giving a file's URL."""
    handler = functools.partial(_RangeHandler, directory=str(sample_video.parent))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield lambda name: f"http://127.0.0.1:{server.server_address[1]}/{quote(name)}"
    server.shutdown()
    server.server_close()


def test_moviehash_from_url_matches_the_file(served, sample_video):
    assert moviehash_from_url(served(sample_video.name)) == (moviehash(sample_video), sample_video.stat().st_size)


def test_url_job_runs_in_full_mode(client, run_job, syncer, served, sample_video):
    sub = sample_video.with_name(f"{sample_video.stem}.en.srt")
    sub.write_text(ENGLISH_SRT, encoding="utf-8")
    job = run_job(url=served(sample_video.name), filename=sample_video.name,
                  sidecars=[{"name": sub.name, "url": served(sub.name)}])

    assert job["status"] == "done", job
    assert job["mode"] == "full"
    assert job["media"]["moviehash"] == moviehash(sample_video)
    assert job["media"]["size"] == sample_video.stat().st_size
    assert 4.5 < job["media"]["duration"] < 5.5
    assert (job["match_type"], job["audio_synced"]) == ("sidecar", True)
    assert syncer.calls == 1
    assert job["saved_subtitle"] is None  # nothing is written on the client's drive
    assert client.get(f"/jobs/{job['id']}/subtitles.vtt").status_code == 200
    assert client.get(f"/jobs/{job['id']}/video").status_code == 409


def test_url_job_needs_a_filename_and_http(client):
    assert client.post("/jobs", json={"url": "http://10.0.0.5:8766/file"}).status_code == 422
    assert client.post("/jobs", json={"url": "file:///C:/secret", "filename": "a.mkv"}).status_code == 422


def test_unreachable_url_fails_with_a_clear_message(run_job):
    job = run_job(url="http://127.0.0.1:9/file", filename="Movie.2020.mkv")
    assert job["status"] == "error" and "Cannot read the video" in job["error"]


def test_a_device_can_only_point_at_itself():
    assert _with_host("http://127.0.0.1:8766/file?path=%2Fa%20b.mkv&k=t", "192.168.1.7") == \
        "http://192.168.1.7:8766/file?path=%2Fa%20b.mkv&k=t"
    assert _with_host("http://evil.example/x", "192.168.1.7") == "http://192.168.1.7/x"


def test_url_job_syncs_against_locally_fetched_audio(client, run_job, syncer, cache, served, sample_video):
    sub = sample_video.with_name(f"{sample_video.stem}.en.srt")
    sub.write_text(ENGLISH_SRT, encoding="utf-8")
    seen, real_sync = [], syncer.sync

    def sync(video, subtitle_in, subtitle_out):
        seen.append((str(video), Path(video).is_file()))
        return real_sync(video, subtitle_in, subtitle_out)

    syncer.sync = sync
    job = run_job(url=served(sample_video.name), filename=sample_video.name,
                  sidecars=[{"name": sub.name, "url": served(sub.name)}])

    assert job["status"] == "done" and job["audio_synced"], job
    # The sync tool got a local audio file, not the URL, and the file is removed afterwards.
    assert len(seen) == 1 and seen[0][0].endswith("remote-audio.tmp.mka") and seen[0][1]
    assert not Path(seen[0][0]).exists()
    events = client.get(f"/jobs/{job['id']}/events").text
    assert "Reading the audio over the network" in events and "Syncing to the audio" in events


def test_fetch_audio_reports_progress_and_keeps_timing(served, sample_video, tmp_path):
    from hebsub_core.media import probe
    from hebsub_core.translate.audio import fetch_audio

    reports, target = [], tmp_path / "audio.mka"
    assert fetch_audio(served(sample_video.name), target, 5.0, reports.append)
    assert reports[0] == 0.0 and reports[-1] > 0.9 and reports == sorted(reports)
    info = probe(target)
    assert [s.type for s in info.streams] == ["audio"] and 4.5 < info.duration < 5.5
    assert not fetch_audio("http://127.0.0.1:9/none", tmp_path / "no.mka", 5.0)


def test_finished_hebrew_is_sent_to_the_client_to_save(client, run_job, store, served, sample_video):
    store.update({"gemini_api_key": "key"})
    sub = sample_video.with_name(f"{sample_video.stem}.en.srt")
    sub.write_text(ENGLISH_SRT, encoding="utf-8")
    job = run_job(url=served(sample_video.name), filename=sample_video.name, save_url=served(sample_video.name),
                  sidecars=[{"name": sub.name, "url": served(sub.name)}])

    assert job["status"] == "done" and job["subtitle_lang"] == "he", job
    saved = sample_video.with_suffix(".srt")
    assert job["saved_subtitle"] == saved.as_posix()
    data = saved.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf") and b"\r\n" in data and "תרגום" in data.decode("utf-8-sig")


def test_nothing_is_sent_when_hebrew_is_already_next_to_the_video(client, run_job, served, sample_video):
    from samples import HEBREW_SRT

    sub = sample_video.with_name(f"{sample_video.stem}.he.srt")
    sub.write_text(HEBREW_SRT, encoding="utf-8")
    job = run_job(url=served(sample_video.name), filename=sample_video.name, save_url=served(sample_video.name),
                  sidecars=[{"name": sub.name, "url": served(sub.name)}])

    assert job["status"] == "done" and job["subtitle_lang"] == "he", job
    assert job["saved_subtitle"] is None and not sample_video.with_suffix(".srt").exists()
