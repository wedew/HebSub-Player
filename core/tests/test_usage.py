"""The "words left to translate today" estimate."""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from hebsub_core.config import Settings
from hebsub_core.translate.gemini import GeminiBackend
from hebsub_core.translate.translator import BackendError
from hebsub_core.usage import DEFAULT_WORDS_PER_REQUEST, GeminiUsage, pacific_time

SETTINGS = Settings(gemini_api_key="the-key", gemini_model="main", gemini_fallback_model="spare",
                    gemini_daily_requests=0)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 12, 20, 0, tzinfo=timezone.utc)  # noon on the Pacific coast

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def usage(tmp_path, clock):
    return GeminiUsage(tmp_path / "gemini_usage.json", now=clock)


def test_pacific_time_follows_summer_time():
    assert pacific_time(datetime(2026, 1, 15, 12, tzinfo=timezone.utc)).hour == 4
    assert pacific_time(datetime(2026, 7, 15, 12, tzinfo=timezone.utc)).hour == 5
    # 2026: summer time starts on 8 March and ends on 1 November, at 2:00 at night there.
    assert pacific_time(datetime(2026, 3, 8, 9, 59, tzinfo=timezone.utc)).hour == 1
    assert pacific_time(datetime(2026, 3, 8, 10, 0, tzinfo=timezone.utc)).hour == 3
    assert pacific_time(datetime(2026, 11, 1, 8, 59, tzinfo=timezone.utc)).hour == 1
    assert pacific_time(datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)).hour == 1


def test_nothing_is_known_before_a_limit_is(usage):
    report = usage.report(SETTINGS)
    assert report["words_left"] is None and "Nothing translated today yet" in report["text"]
    assert report["resets_in"] == 12 * 3600
    assert "not set" in usage.report(Settings())["text"]
    assert Settings().gemini_daily_requests == 20  # what the free tier gives the default model


def test_words_left_come_from_the_limits_in_settings(usage):
    settings = SETTINGS.model_copy(update={"gemini_daily_requests": 20, "gemini_fallback_daily_requests": 30})
    usage.use_key("the-key")
    for _ in range(5):
        usage.add_request("main")
    usage.add_words(900)
    report = usage.report(settings)
    assert report["requests_left"] == 45 and report["words_today"] == 900
    # Too few requests to measure yet: 45 requests of 250 words, rounded to hundreds.
    assert report["words_per_request"] == DEFAULT_WORDS_PER_REQUEST and report["words_left"] == 11200
    assert report["text"] == "About 11,200 words left to translate today (45 Gemini requests)."

    for _ in range(5):
        usage.add_request("main")
    usage.add_words(1100)  # 2000 words in 10 requests
    report = usage.report(settings)
    assert report["words_per_request"] == 200 and report["words_left"] == 40 * 200

    # Only the main model's limit is known: the estimate is a lower bound.
    report = usage.report(SETTINGS.model_copy(update={"gemini_daily_requests": 20}))
    assert report["text"].startswith("At least 2,000 words") and "spare is not known" in report["text"]


def test_the_count_survives_a_restart_and_starts_again_the_next_day(usage, clock, tmp_path):
    settings = SETTINGS.model_copy(update={"gemini_daily_requests": 20, "gemini_fallback_model": ""})
    usage.use_key("the-key")
    usage.add_request("main")
    usage.daily_quota_spent("main", None)
    again = GeminiUsage(tmp_path / "gemini_usage.json", now=clock)
    report = again.report(settings)
    assert report["requests_today"] == 1 and report["words_left"] == 0
    assert report["text"] == "Today's Gemini quota is used up. It starts again in 12 h 0 min."

    clock.now = datetime(2026, 12, 13, 8, 1, tzinfo=timezone.utc)  # just after midnight there
    report = again.report(settings)
    assert report["requests_today"] == 0 and report["requests_left"] == 20


def test_another_key_starts_from_nothing(usage):
    usage.use_key("the-key")
    usage.add_request("main")
    usage.daily_quota_spent("main", 50)
    assert usage.report(SETTINGS)["models"][0]["daily_limit"] == 50
    other = SETTINGS.model_copy(update={"gemini_api_key": "other-key"})
    assert usage.report(other)["models"][0] == {"model": "main", "requests_today": 0, "daily_limit": None,
                                                "requests_left": None, "spent": False}


def test_a_learned_limit_is_dropped_when_more_requests_get_through(usage, clock):
    usage.use_key("the-key")
    usage.add_request("main")
    usage.add_request("main")
    usage.daily_quota_spent("main", None)  # the refusal did not name the limit: it is what was counted
    assert usage.report(SETTINGS)["models"][0]["daily_limit"] == 2
    clock.now = datetime(2026, 12, 13, 20, 0, tzinfo=timezone.utc)
    for _ in range(3):
        usage.add_request("main")
    assert usage.report(SETTINGS)["models"][0]["daily_limit"] is None


def test_a_damaged_file_is_ignored(tmp_path):
    path = tmp_path / "gemini_usage.json"
    path.write_text('{"today": [1, 2]', encoding="utf-8")
    assert GeminiUsage(path).report(SETTINGS)["requests_today"] == 0


def test_the_backend_counts_requests_and_learns_the_limit(usage):
    answers = [
        httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}),
        httpx.Response(503, json={"error": {"message": "overloaded"}}),
        httpx.Response(429, json={"error": {"message": "You exceeded your current quota.", "details": [
            {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
                {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "20"}]}]}}),
    ]
    backend = GeminiBackend("the-key", "main", transport=httpx.MockTransport(lambda request: answers.pop(0)),
                            usage=usage)
    call = dict(system="s", prompt="p", audio=None, audio_mime=None, schema={})
    usage.use_key("the-key")
    backend.generate(**call)
    with pytest.raises(BackendError):
        backend.generate(**call)  # not answered: not counted
    with pytest.raises(BackendError) as caught:
        backend.generate(**call)
    assert caught.value.daily_limit == 20
    assert usage.report(SETTINGS)["models"][0] == {"model": "main", "requests_today": 1, "daily_limit": 20,
                                                   "requests_left": 0, "spent": True}


def test_translated_words_are_counted_and_devices_may_read_the_estimate(store, cache, syncer, opensubtitles,
                                                                        backend, sample_video, tmp_path):
    from fastapi.testclient import TestClient

    from conftest import _wait_for_job
    from hebsub_core.api import create_app
    from hebsub_core.pipeline import default_stages
    from samples import ENGLISH_SRT

    sample_video.with_suffix(".en.srt").write_text(ENGLISH_SRT, encoding="utf-8")
    store.update({"gemini_api_key": "the-key", "save_next_to_video": False})
    usage = GeminiUsage(tmp_path / "gemini_usage.json")
    usage.use_key("the-key")  # the real backend factory does this; the fake one here does not
    no_tmdb = httpx.MockTransport(lambda request: httpx.Response(200, json={"results": []}))
    stages = default_stages(store, cache, syncers=[syncer], opensubtitles_transport=opensubtitles.transport,
                            tmdb_transport=no_tmdb, backend_factory=lambda settings: backend,
                            clip=lambda video, start, end: b"audio", parallel=1, usage=usage)
    with TestClient(create_app(token="", settings_store=store, cache=cache, stages=stages, usage=usage)) as client:
        job = _wait_for_job(client, client.post("/jobs", json={"path": str(sample_video)}).json()["id"])
        assert job["subtitle_lang"] == "he"
        report = client.get("/usage").json()
    assert report["key_set"] and report["words_today"] > 0 and "the-key" not in str(report)
