"""LAN access: off by default, pairing code required, paired devices are restricted."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from hebsub_core.api import create_app
from hebsub_core.lan import LOCK_SECONDS, MAX_FAILED_ATTEMPTS, LanAccess, PairingError
from samples import HEBREW_SRT

TV = ("192.168.1.50", 40000)  # a caller that is not this PC


@pytest.fixture
def app(store, cache):
    return create_app(token="player-token", settings_store=store, cache=cache)


@pytest.fixture
def player(app):
    with TestClient(app, headers={"Authorization": "Bearer player-token"}) as c:
        yield c


@pytest.fixture
def tv(app):
    with TestClient(app, client=TV) as c:
        yield c


def pair(app, tv, name="Living room TV") -> dict:
    response = tv.post("/pair", json={"code": app.state.lan.code, "device_name": name})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def test_lan_is_off_by_default_and_pairing_is_refused(app, tv, store):
    assert store.load().lan_enabled is False
    response = tv.post("/pair", json={"code": app.state.lan.code})
    assert response.status_code == 403 and "turned off" in response.json()["detail"]
    assert store.load().lan_devices == []


def test_unpaired_device_gets_nothing(app, tv, store):
    store.update({"lan_enabled": True})
    assert tv.get("/health").status_code == 200
    for path in ("/jobs", "/library", "/settings", "/lan"):
        assert tv.get(path).status_code == 401, path


def test_without_a_player_token_only_this_pc_is_trusted(store, cache):
    app = create_app(token="", settings_store=store, cache=cache)
    with TestClient(app) as local, TestClient(app, client=TV) as remote:
        assert local.get("/jobs").status_code == 200
        assert remote.get("/jobs").status_code == 401


def test_pairing_gives_a_token_and_only_its_hash_is_stored(app, tv, player, store):
    store.update({"lan_enabled": True})
    assert tv.post("/pair", json={"code": "not-it"}).status_code == 403
    headers = pair(app, tv)
    token = headers["Authorization"][7:]

    assert tv.get("/jobs", headers=headers).status_code == 200
    assert tv.get("/jobs", params={"token": token}).status_code == 200  # for <video> and <track> URLs
    saved = store.load().lan_devices
    assert [d["name"] for d in saved] == ["Living room TV"]
    assert token not in store._path.read_text(encoding="utf-8")
    assert "lan_devices" not in player.get("/settings").json()


def test_paired_device_cannot_touch_settings_or_lan_management(app, tv, player, store):
    store.update({"lan_enabled": True, "gemini_api_key": "secret"})
    headers = pair(app, tv)
    assert tv.get("/settings", headers=headers).status_code == 403
    assert tv.put("/settings", headers=headers, json={"lan_enabled": False}).status_code == 403
    assert tv.put("/library/folders", headers=headers, json={"folders": ["C:/"]}).status_code == 403
    assert tv.get("/lan", headers=headers).status_code == 403
    assert player.get("/lan").json()["devices"][0]["name"] == "Living room TV"


def test_paired_device_is_limited_to_library_folders(app, tv, player, store, sample_video, tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    inside = library / "Test.Movie.2020.mkv"
    inside.write_bytes(sample_video.read_bytes())
    inside.with_suffix(".he.srt").write_text(HEBREW_SRT, encoding="utf-8")
    store.update({"lan_enabled": True, "library_folders": [str(library)]})
    headers = pair(app, tv)

    assert tv.post("/jobs", headers=headers, json={"path": str(sample_video)}).status_code == 403
    job = tv.post("/jobs", headers=headers, json={"path": str(inside)})
    assert job.status_code in (200, 201), job.text
    video = tv.get(f"/jobs/{job.json()['id']}/video", headers={**headers, "Range": "bytes=0-9"})
    assert video.status_code == 206 and len(video.content) == 10

    # A job the PC's own player opened for a file outside the library is not streamed to devices.
    private = player.post("/jobs", json={"path": str(sample_video)}).json()
    assert tv.get(f"/jobs/{private['id']}/video", headers=headers).status_code == 403
    assert player.get(f"/jobs/{private['id']}/video", headers={"Range": "bytes=0-9"}).status_code == 206


def test_metadata_only_job_from_a_paired_device(app, tv, store):
    store.update({"lan_enabled": True})
    headers = pair(app, tv)
    job = tv.post("/jobs", headers=headers, json={
        "filename": "Breaking.Bad.S02E05.720p.mkv", "size": 123456789, "duration": 2800.0,
        "moviehash": "8e245d9679d31e12"})
    assert job.status_code in (200, 201), job.text
    assert job.json()["mode"] == "metadata"


def test_removed_device_and_disabled_lan_lose_access(app, tv, player, store):
    store.update({"lan_enabled": True})
    first, second = pair(app, tv, "TV 1"), pair(app, tv, "TV 2")
    devices = player.get("/lan").json()["devices"]
    assert player.delete(f"/lan/devices/{devices[0]['id']}").status_code == 204
    assert player.delete("/lan/devices/nope").status_code == 404
    assert tv.get("/jobs", headers=first).status_code == 401
    assert tv.get("/jobs", headers=second).status_code == 200

    store.update({"lan_enabled": False})
    assert tv.get("/jobs", headers=second).status_code == 401


def test_settings_cannot_inject_devices(player, store):
    player.put("/settings", json={"lan_devices": [{"id": "x", "name": "evil", "token_hash": "0" * 64, "paired_at": 0}]})
    assert store.load().lan_devices == []


def test_wrong_codes_lock_pairing_and_replace_the_code(store):
    store.update({"lan_enabled": True})
    now = [0.0]
    lan = LanAccess(store, clock=lambda: now[0])
    original = lan.code
    wrong = "x" + original[1:]
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(PairingError):
            lan.pair(wrong, "tv")
    with pytest.raises(PairingError) as locked:
        lan.pair(lan.code, "tv")  # even the right code waits out the lock
    assert locked.value.status == 429
    now[0] += LOCK_SECONDS + 1
    assert lan.pair(lan.code, "tv")


def test_cors_allows_a_tv_web_app(app, tv):
    response = tv.options("/jobs", headers={"Origin": "file://", "Access-Control-Request-Method": "POST",
                                            "Access-Control-Request-Headers": "authorization,content-type"})
    assert response.status_code == 200 and response.headers["access-control-allow-origin"] == "*"


def test_timing_flag(client, run_job, store, opensubtitles):
    from samples import ENGLISH_SRT, os_result
    store.update({"opensubtitles_api_key": "key"})
    request = {"filename": "Breaking.Bad.S02E05.720p.mkv", "size": 123456789, "duration": 2800.0,
               "moviehash": "8e245d9679d31e12"}
    opensubtitles.by_name["en"] = [os_result(6, "Breaking.Bad.S02E05.720p")]
    opensubtitles.files[6] = ENGLISH_SRT.encode()
    by_name = run_job(**request)
    assert (by_name["match_type"], by_name["audio_synced"], by_name["timing_may_be_off"]) == ("name", False, True)
