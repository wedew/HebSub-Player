from __future__ import annotations

import json

from fastapi.testclient import TestClient

from hebsub_core.api import create_app
from hebsub_core.moviehash import moviehash
from hebsub_core.subs import RLM
from samples import ENGLISH_SRT, HEBREW_SRT, os_result

METADATA_JOB = {"filename": "Breaking.Bad.S02E05.720p.mkv", "size": 734003200,
                "duration": 2820.5, "moviehash": "8E245D9679D31E12"}


def sidecar(video, lang: str, text: str):
    path = video.with_name(f"{video.stem}.{lang}.srt")
    path.write_text(text, encoding="utf-8")
    return path


def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["service"] == "hebsub-core"


# --- job mode A: full ---------------------------------------------------------
def test_full_mode_identifies_the_file(client, run_job, sample_video):
    sidecar(sample_video, "en", ENGLISH_SRT)
    job = run_job(path=str(sample_video))

    assert job["status"] == "done", job
    assert job["mode"] == "full"
    assert job["media"]["moviehash"] == moviehash(sample_video)
    assert job["media"]["size"] == sample_video.stat().st_size
    assert 4.5 < job["media"]["duration"] < 5.5
    assert {s["type"] for s in job["media"]["streams"]} == {"video", "audio"}
    assert job["parsed"] == {"type": "movie", "title": "Test Movie", "year": 2020, "season": None, "episode": None}


def test_full_mode_sidecar_english_is_synced_and_served(client, run_job, syncer, sample_video):
    sidecar(sample_video, "en", ENGLISH_SRT)
    job = run_job(path=str(sample_video))

    assert (job["match_type"], job["subtitle_lang"], job["audio_synced"]) == ("sidecar", "en", True)
    assert job["subtitles_ready"] and job["subtitle_version"] == 1
    assert syncer.calls == 1

    srt = client.get(f"/jobs/{job['id']}/subtitles.srt")
    assert srt.status_code == 200 and srt.headers["x-subtitle-language"] == "en"
    assert "00:00:01,250 --> 00:00:02,500\nHello there." in srt.text  # the synced timing
    assert "<i>" not in srt.text

    vtt = client.get(f"/jobs/{job['id']}/subtitles.vtt")
    assert vtt.headers["content-type"].startswith("text/vtt")
    assert vtt.text.startswith("WEBVTT") and "00:00:01.250 --> 00:00:02.500" in vtt.text
    assert client.get(f"/jobs/{job['id']}/subtitles.ass").status_code == 404


def test_full_mode_existing_hebrew_wins_over_english(client, run_job, sample_video):
    sidecar(sample_video, "en", ENGLISH_SRT)
    sidecar(sample_video, "he", HEBREW_SRT)
    job = run_job(path=str(sample_video))

    assert (job["match_type"], job["subtitle_lang"]) == ("sidecar", "he")
    vtt = client.get(f"/jobs/{job['id']}/subtitles.vtt").text
    assert f"{RLM}שלום לך." in vtt and f"{RLM}מה שלומך?" in vtt


def test_full_mode_embedded_track_is_not_synced(client, run_job, syncer, video_with_embedded_subs):
    job = run_job(path=str(video_with_embedded_subs))
    assert (job["match_type"], job["subtitle_lang"], job["audio_synced"]) == ("embedded", "he", True)
    assert syncer.calls == 0
    assert job["parsed"]["type"] == "episode"


def test_full_mode_falls_back_to_opensubtitles_and_caches_the_download(
        client, run_job, store, opensubtitles, sample_video):
    store.update({"opensubtitles_api_key": "key"})
    opensubtitles.by_hash["en"] = [os_result(7, "Test.Movie.2020.1080p.WEB", hash_match=True)]
    opensubtitles.files[7] = ENGLISH_SRT.encode()

    first = run_job(path=str(sample_video))
    assert (first["match_type"], first["subtitle_lang"], first["audio_synced"]) == ("hash", "en", True)

    second = run_job(path=str(sample_video))
    assert (second["match_type"], second["source_match_type"]) == ("cache", "hash")
    assert second["subtitle_lang"] == "en" and second["audio_synced"]
    assert opensubtitles.downloads == [7]  # the daily download quota was spent only once


def test_full_mode_failed_sync_keeps_the_subtitle_and_warns(client, run_job, syncer, sample_video):
    syncer.ok = False
    sidecar(sample_video, "en", ENGLISH_SRT)
    job = run_job(path=str(sample_video))

    assert job["status"] == "done" and job["subtitles_ready"]
    assert job["audio_synced"] is False and "timing may be off" in job["warning"]
    assert "00:00:01,000 -->" in client.get(f"/jobs/{job['id']}/subtitles.srt").text  # original timing


def test_no_subtitles_anywhere_is_a_clear_error(client, run_job, sample_video):
    job = run_job(path=str(sample_video))
    assert job["status"] == "error"
    assert job["error"].startswith("No subtitles found") and "OpenSubtitles API key is not set" in job["error"]
    assert client.get(f"/jobs/{job['id']}/subtitles.srt").status_code == 404


def test_full_mode_missing_file_is_rejected(client, tmp_path):
    assert client.post("/jobs", json={"path": str(tmp_path / "nope.mkv")}).status_code == 400


def test_full_mode_unreadable_file_ends_in_a_clear_error(run_job, tmp_path):
    junk = tmp_path / "Not.A.Video.2021.mkv"
    junk.write_bytes(b"this is not a video " * 20000)
    job = run_job(path=str(junk))
    assert job["status"] == "error" and "Not a readable media file" in job["error"]


# --- job mode B: metadata-only ------------------------------------------------
def test_metadata_mode_hash_match(client, run_job, store, opensubtitles, syncer):
    store.update({"opensubtitles_api_key": "key"})
    opensubtitles.by_hash["he"] = [os_result(5, "Breaking.Bad.S02E05", hash_match=True)]
    opensubtitles.files[5] = HEBREW_SRT.encode()

    job = run_job(**METADATA_JOB)

    assert job["status"] == "done", job
    assert job["mode"] == "metadata" and job["media"]["path"] is None
    assert job["media"]["moviehash"] == "8e245d9679d31e12"
    assert (job["parsed"]["season"], job["parsed"]["episode"]) == (2, 5)
    # The response says how the subtitle was matched, and that no audio sync was possible.
    assert (job["match_type"], job["subtitle_lang"], job["audio_synced"]) == ("hash", "he", False)
    assert syncer.calls == 0
    assert "שלום לך." in client.get(f"/jobs/{job['id']}/subtitles.vtt").text
    assert client.get(f"/jobs/{job['id']}/video").status_code == 409  # nothing to stream


def test_metadata_mode_name_match_is_reported_as_such(run_job, store, opensubtitles):
    store.update({"opensubtitles_api_key": "key"})
    opensubtitles.by_name["en"] = [os_result(6, "Breaking.Bad.S02E05.720p")]
    opensubtitles.files[6] = ENGLISH_SRT.encode()

    job = run_job(**METADATA_JOB)
    assert (job["match_type"], job["subtitle_lang"], job["audio_synced"]) == ("name", "en", False)


def test_metadata_mode_reuses_a_full_mode_result_for_the_same_hash(client, run_job, sample_video, opensubtitles):
    sidecar(sample_video, "he", HEBREW_SRT)
    full = run_job(path=str(sample_video))
    assert full["audio_synced"]

    later = run_job(filename="renamed-on-usb.mkv", size=sample_video.stat().st_size,
                    duration=5.0, moviehash=full["media"]["moviehash"])

    assert later["status"] == "done", later
    assert (later["match_type"], later["source_match_type"]) == ("cache", "sidecar")
    assert later["subtitle_lang"] == "he" and later["audio_synced"] is True  # synced back in full mode
    assert opensubtitles.searches == []  # answered from the cache alone
    assert "00:00:01,250" in client.get(f"/jobs/{later['id']}/subtitles.srt").text


def test_full_mode_syncs_a_result_cached_by_a_metadata_job(run_job, store, opensubtitles, syncer, sample_video):
    store.update({"opensubtitles_api_key": "key"})
    opensubtitles.by_name["en"] = [os_result(6, "Test.Movie.2020")]
    opensubtitles.files[6] = ENGLISH_SRT.encode()
    meta = run_job(filename=sample_video.name, size=sample_video.stat().st_size,
                   duration=5.0, moviehash=moviehash(sample_video))
    assert meta["audio_synced"] is False and syncer.calls == 0

    full = run_job(path=str(sample_video))
    assert (full["match_type"], full["source_match_type"], full["audio_synced"]) == ("cache", "name", True)
    assert syncer.calls == 1 and opensubtitles.downloads == [6]


def test_metadata_mode_validation(client):
    assert client.post("/jobs", json={}).status_code == 422
    assert client.post("/jobs", json={"filename": "a.mkv", "size": 5}).status_code == 422
    bad_hash = {"filename": "a.mkv", "size": 5, "duration": 1, "moviehash": "xyz"}
    assert client.post("/jobs", json=bad_hash).status_code == 422


# --- events, streaming, settings, auth -------------------------------------------
def test_event_stream_reports_each_stage_and_ends(client, sample_video):
    sidecar(sample_video, "en", ENGLISH_SRT)
    job_id = client.post("/jobs", json={"path": str(sample_video)}).json()["id"]
    events = []
    with client.stream("GET", f"/jobs/{job_id}/events") as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert events[0]["job"]["status"] == "queued"
    stages = list(dict.fromkeys(e["job"]["stage"] for e in events))
    assert stages == ["queued", "identifying", "searching", "syncing", "translating", "saving", "done"]
    assert events[-1]["job"]["status"] == "done"


def test_video_stream_supports_ranges(client, sample_video):
    job_id = client.post("/jobs", json={"path": str(sample_video)}).json()["id"]
    data = sample_video.read_bytes()

    full = client.get(f"/jobs/{job_id}/video")
    assert full.status_code == 200 and full.headers["accept-ranges"] == "bytes"
    assert full.content == data

    part = client.get(f"/jobs/{job_id}/video", headers={"Range": "bytes=100-199"})
    assert part.status_code == 206
    assert part.headers["content-range"] == f"bytes 100-199/{len(data)}"
    assert part.content == data[100:200]

    tail = client.get(f"/jobs/{job_id}/video", headers={"Range": "bytes=-65536"})
    assert tail.status_code == 206 and tail.content == data[-65536:]


def test_library_scan_and_stream_are_limited_to_library_folders(client, sample_video, tmp_path):
    assert client.get("/library").json() == []
    folder = str(sample_video.parent)
    assert client.put("/library/folders", json={"folders": [folder]}).status_code == 200

    items = client.get("/library").json()
    assert [i["name"] for i in items] == [sample_video.name]
    assert client.get("/library/video", params={"path": items[0]["path"]}).status_code == 200

    outside = tmp_path / "outside.mkv"
    outside.write_bytes(b"x")
    assert client.get("/library/video", params={"path": str(outside)}).status_code == 403
    assert client.put("/library/folders", json={"folders": [str(tmp_path / "missing")]}).status_code == 400


def test_settings_never_return_secrets(client, store):
    r = client.put("/settings", json={"gemini_api_key": "secret-value", "gemini_model": "m"})
    assert r.status_code == 200
    assert "secret-value" not in r.text
    assert r.json()["gemini_api_key_set"] is True and r.json()["opensubtitles_api_key_set"] is False
    assert store.load().gemini_api_key == "secret-value"
    assert "secret-value" not in client.get("/settings").text


def test_token_is_required_when_configured(store, cache):
    with TestClient(create_app(token="s3cret", settings_store=store, cache=cache)) as c:
        assert c.get("/health").status_code == 200
        assert c.get("/jobs").status_code == 401
        assert c.get("/jobs", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.get("/jobs", headers={"Authorization": "Bearer s3cret"}).status_code == 200
        assert c.get("/jobs", params={"token": "s3cret"}).status_code == 200
