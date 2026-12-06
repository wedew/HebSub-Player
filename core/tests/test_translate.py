"""Translation: output validation, retries, prompt contents, and the pipeline stage."""
from __future__ import annotations

import json

import pytest

from hebsub_core.providers.tmdb import CastMember, TitleInfo
from hebsub_core.subs import RLM, Cue, parse_srt
from hebsub_core.translate.batching import make_batches
from hebsub_core.translate.prompt import batch_prompt, system_prompt
from hebsub_core.translate.translator import BackendError, BatchTranslator
from hebsub_core.translate.validate import InvalidTranslation, clean_hebrew, validate_translation
from samples import ENGLISH_SRT

CUES = [Cue(n * 2000, n * 2000 + 1500, text) for n, text in enumerate(
    ["Hello there.", "How are you?", "♪", "I'm fine,\nthanks.", "42", "Do you want to go?"])]
TITLE = TitleInfo(tmdb_id=1, type="movie", title="Night Train", year=2020, genres=["Drama", "Thriller"],
                  cast=[CastMember(actor="A. Actor", character="Maya", gender="female"),
                        CastMember(actor="B. Actor", character="Daniel", gender="male"),
                        CastMember(actor="C. Actor", character="The Guard")])


def batch(size=10):
    return make_batches(CUES, size)[0]


def answer(pairs) -> str:
    return json.dumps({"translations": [{"id": i, "he": he} for i, he in pairs]}, ensure_ascii=False)


GOOD = [(1, "שלום לך."), (2, "מה שלומך?"), (3, "♪"), (4, "אני בסדר,\nתודה."), (5, "42"), (6, "את רוצה ללכת?")]


# --- output validation -----------------------------------------------------------------
def test_valid_answer_is_accepted():
    assert validate_translation(batch(), answer(GOOD)) == dict(GOOD)


@pytest.mark.parametrize(
    "raw, problem",
    [
        ("not json at all", "not valid JSON"),
        (json.dumps({"lines": []}), 'no "translations" list'),
        (answer(GOOD[:-1]), "Expected 6 translations but got 5"),  # a line was dropped or merged
        (answer(GOOD + [(7, "עוד שורה")]), "Expected 6 translations but got 7"),  # a line was split
        (answer([(1, "שלום לך."), (3, "♪"), (2, "מה שלומך?")] + GOOD[3:]), "id 3 but id 2 was expected"),
        (answer([(1, "שלום לך."), (2, "  ")] + GOOD[2:]), "id 2 is empty"),
        (answer([(1, "Hello there.")] + GOOD[1:]), "id 1 is not in Hebrew"),
        (answer(GOOD[:5] + [(6, "את רוצה ללכת? " * 12)]), "far longer than its source"),
        (json.dumps({"translations": [{"id": 1}] * 6}), 'text field "he"'),
    ],
)
def test_invalid_answers_are_rejected(raw, problem):
    with pytest.raises(InvalidTranslation, match=problem):
        validate_translation(batch(), raw)


def test_lines_without_words_may_stay_as_they_are():
    # "♪" and "42" have nothing to translate; they must not fail the "is Hebrew" check.
    assert validate_translation(batch(), answer(GOOD))[3] == "♪"


def test_hebrew_is_cleaned_of_vowel_points_and_direction_marks():
    assert clean_hebrew("‏שָׁלוֹם   לְךָ.‎ \n\n  מה?") == "שלום לך.\nמה?"


# --- batching --------------------------------------------------------------------------
def test_batches_cover_every_cue_once_with_overlapping_context():
    cues = [Cue(n * 1000, n * 1000 + 800, f"line {n}") for n in range(95)]
    batches = make_batches(cues, size=40)
    assert [len(b.lines) for b in batches] == [40, 40, 15]
    assert [i for b in batches for i in b.ids] == list(range(1, 96))
    assert batches[0].before == [] and [l.id for l in batches[0].after] == [41, 42, 43]
    assert [l.id for l in batches[1].before] == list(range(31, 41))  # the previous lines, for context
    assert batches[1].audio_window() == (40000 - 1500, 79800 + 1500)
    first, second = batches[1].split()
    assert first.ids + second.ids == batches[1].ids
    assert batches[1].key("a") != batches[1].key("b") and batches[1].key("a") == batches[1].key("a")


# --- prompt ----------------------------------------------------------------------------
def test_system_prompt_demands_gender_agreement_and_lists_the_cast():
    prompt = system_prompt(TITLE)
    assert "את רוצה ללכת" in prompt and "אתה רוצה ללכת" in prompt  # addressee gender examples
    assert "אני עייפה" in prompt and "אני עייף" in prompt  # speaker gender examples
    assert "Natural, spoken" in prompt and "exactly one item for every id" in prompt
    assert "Title: Night Train (2020). Film." in prompt and "Genre: Drama, Thriller" in prompt
    assert "- Maya: female" in prompt and "- Daniel: male" in prompt and "- The Guard: unknown" in prompt
    assert "No cast list" in system_prompt(None, "Some File")


def test_batch_prompt_with_and_without_audio():
    b = make_batches(CUES, 3)[1]  # lines 4-6, with 1-3 as context
    with_audio = batch_prompt(b, {2: "מה שלומך?"}, audio_start_ms=4500)
    payload = json.loads(with_audio[with_audio.index("{"):])
    assert [i["id"] for i in payload["translate"]] == [4, 5, 6]
    assert payload["translate"][0] == {"id": 4, "en": "I'm fine,\nthanks.", "at": "0:01"}
    assert payload["context_before"][1] == {"en": "How are you?", "he": "מה שלומך?"}  # earlier Hebrew for consistency
    assert "attached audio" in with_audio

    text_only = batch_prompt(b, {}, audio_start_ms=None)
    assert "No audio is available" in text_only and '"at"' not in text_only
    assert "previous answer was rejected: Expected 3" in batch_prompt(b, {}, None, feedback="Expected 3 but got 2.")


# --- retry behaviour ---------------------------------------------------------------------
def translator(backend, **kw):
    return BatchTranslator(backend, TITLE, sleep=lambda seconds: None, **kw)


def test_a_mismatched_batch_is_retried_with_the_reason(backend):
    backend.script = [answer(GOOD[:-1])]  # first answer drops a line; the second is the default, correct one
    result = translator(backend).translate(batch())
    assert sorted(result) == [1, 2, 3, 4, 5, 6]
    assert len(backend.calls) == 2
    assert "rejected" not in backend.calls[0]["prompt"]
    assert "rejected: Expected 6 translations but got 5" in backend.calls[1]["prompt"]


def test_a_batch_that_keeps_failing_is_split_in_two(backend):
    cues = [Cue(n * 1000, n * 1000 + 800, f"line {n}") for n in range(16)]
    b = make_batches(cues, 16)[0]
    backend.script = ["garbage"] * 3  # all three attempts at the full batch fail
    result = translator(backend).translate(b)
    assert sorted(result) == list(range(1, 17))
    assert [len(backend.requested_ids(c["prompt"])) for c in backend.calls] == [16, 16, 16, 8, 8]


def test_lines_that_never_translate_are_left_out_not_invented(backend):
    backend.script = ["garbage"] * 3
    assert translator(backend).translate(batch()) == {}  # too small to split: caller keeps the English


def test_temporary_errors_are_retried_but_fatal_ones_stop(backend):
    backend.script = [BackendError("rate limited", retry_after=1)]
    assert len(translator(backend).translate(batch())) == 6

    backend.script = [BackendError("bad key", fatal=True)]
    with pytest.raises(BackendError, match="bad key"):
        translator(backend).translate(batch())


def test_a_line_with_letters_of_another_alphabet_is_asked_for_again(backend):
    # Seen in real output: an Arabic letter in the middle of a Hebrew word.
    backend.script = [answer(GOOD[:1] + [(2, "מה שلومך?")] + GOOD[2:]), answer([(2, "מה שלומך?")])]
    result = translator(backend).translate(batch())
    assert result == dict(GOOD)
    first, repair = backend.calls
    assert backend.requested_ids(repair["prompt"]) == [2]  # only the bad line, not the whole batch
    assert "The translation of id 2" in repair["prompt"] and "has letters that are not Hebrew" in repair["prompt"]
    context = json.loads(repair["prompt"][repair["prompt"].index("{"):])
    assert context["context_before"] == [{"en": "Hello there.", "he": "שלום לך."}]
    assert [line["en"] for line in context["context_after"]] == ["♪", "I'm fine,\nthanks.", "42"]


def test_a_line_that_stays_foreign_is_left_in_english_but_a_latin_name_is_kept(backend):
    arabic = answer([(2, "מה שلومך?")])
    backend.script = [answer(GOOD[:1] + [(2, "מה שلومך?")] + GOOD[2:]), arabic, arabic, arabic]
    result = translator(backend).translate(batch())
    assert sorted(result) == [1, 3, 4, 5, 6] and len(backend.calls) == 4  # never shown with Arabic letters

    backend.calls.clear()
    latin = answer([(1, "שלום FBI.")])
    backend.script = [answer([(1, "שלום FBI.")] + GOOD[1:]), latin, latin, latin]
    assert translator(backend).translate(batch())[1] == "שלום FBI."

    # A service error during the repair must not cost the lines that were fine.
    backend.script = [answer(GOOD[:1] + [(2, "מה שلومך?")] + GOOD[2:]), BackendError("quota", fatal=True)]
    assert sorted(translator(backend).translate(batch())) == [1, 3, 4, 5, 6]


def test_the_answer_names_speaker_and_listener_before_the_hebrew():
    from hebsub_core.translate.prompt import RESPONSE_SCHEMA

    item = RESPONSE_SCHEMA["properties"]["translations"]["items"]
    assert item["propertyOrdering"] == ["id", "speaker", "speaker_gender", "listener", "listener_gender", "he"]
    assert set(item["required"]) == set(item["properties"])
    prompt = system_prompt(TITLE)
    assert "אני בטוחה שאתה יודע" in prompt and "Speakers do not alternate" in prompt
    assert "Hebrew letters only" in prompt
    # The extra fields are for the model's reasoning; only the Hebrew is used.
    raw = json.dumps({"translations": [{"id": i, "speaker": "Maya", "speaker_gender": "female",
                                        "listener": "Daniel", "listener_gender": "male", "he": he}
                                       for i, he in GOOD]}, ensure_ascii=False)
    assert validate_translation(batch(), raw) == dict(GOOD)


def test_audio_is_sent_when_given_and_text_only_works_without(backend):
    t = translator(backend)
    t.translate(batch(), audio=b"opus", audio_mime="audio/ogg", audio_start_ms=0)
    t.translate(batch())
    with_audio, text_only = backend.calls
    assert with_audio["audio"] == b"opus" and with_audio["audio_mime"] == "audio/ogg"
    assert text_only["audio"] is None and "No audio is available" in text_only["prompt"]
    assert "- Maya: female" in text_only["system"]  # the cast list is always there


# --- the pipeline stage ------------------------------------------------------------------
def sidecar(video, text=ENGLISH_SRT):
    video.with_name(f"{video.stem}.en.srt").write_text(text, encoding="utf-8")


def test_full_mode_translates_with_audio_and_keeps_timings(client, run_job, store, backend, sample_video):
    store.update({"gemini_api_key": "key"})
    sidecar(sample_video)
    job = run_job(path=str(sample_video))

    assert job["status"] == "done" and job["warning"] is None, job
    assert (job["subtitle_lang"], job["match_type"], job["subtitle_version"]) == ("he", "sidecar", 2)
    english = parse_srt(client.app.state.cache.entry(job["media"]["moviehash"]).synced_path("en").read_text("utf-8"))
    hebrew = parse_srt(client.get(f"/jobs/{job['id']}/subtitles.srt").text)
    assert [(c.start, c.end) for c in hebrew] == [(c.start, c.end) for c in english]  # same cues, same timings
    assert [c.text for c in hebrew] == [RLM + "תרגום 1", RLM + "תרגום 2"]  # served with direction marks
    assert backend.calls[0]["audio"] == b"audio-bytes"
    assert "‏תרגום 1" in client.get(f"/jobs/{job['id']}/subtitles.vtt").text


def test_second_play_is_instant_from_the_cache(run_job, store, backend, syncer, sample_video):
    store.update({"gemini_api_key": "key"})
    sidecar(sample_video)
    run_job(path=str(sample_video))
    calls, syncs = len(backend.calls), syncer.calls

    again = run_job(path=str(sample_video))
    assert (again["match_type"], again["subtitle_lang"], again["audio_synced"]) == ("cache", "he", True)
    assert len(backend.calls) == calls and syncer.calls == syncs  # nothing was redone


def test_metadata_mode_translates_from_text_and_cast_only(run_job, store, backend, opensubtitles):
    from samples import os_result
    store.update({"gemini_api_key": "key", "opensubtitles_api_key": "key"})
    opensubtitles.by_name["en"] = [os_result(6, "Breaking.Bad.S02E05.720p")]
    opensubtitles.files[6] = ENGLISH_SRT.encode()

    job = run_job(filename="Breaking.Bad.S02E05.720p.mkv", size=734003200, duration=2820.5,
                  moviehash="8e245d9679d31e12")
    assert (job["status"], job["subtitle_lang"], job["match_type"], job["audio_synced"]) == ("done", "he", "name", False)
    assert backend.calls[0]["audio"] is None and "No audio is available" in backend.calls[0]["prompt"]


def test_metadata_mode_reuses_a_full_mode_translation(run_job, store, backend, sample_video):
    store.update({"gemini_api_key": "key"})
    sidecar(sample_video)
    full = run_job(path=str(sample_video))
    calls = len(backend.calls)

    later = run_job(filename="on-usb.mkv", size=1, duration=5.0, moviehash=full["media"]["moviehash"])
    assert (later["match_type"], later["subtitle_lang"], later["audio_synced"]) == ("cache", "he", True)
    assert len(backend.calls) == calls


def test_without_a_gemini_key_english_is_shown_with_a_note(run_job, backend, sample_video):
    sidecar(sample_video)
    job = run_job(path=str(sample_video))
    assert job["status"] == "done" and job["subtitle_lang"] == "en"
    assert "Gemini API key is not set" in job["warning"] and backend.calls == []


def test_a_rejected_key_keeps_english_and_says_why(run_job, store, backend, sample_video):
    store.update({"gemini_api_key": "wrong"})
    backend.script = [BackendError("Gemini rejected the API key (check it in Settings)", fatal=True)]
    sidecar(sample_video)
    job = run_job(path=str(sample_video))
    assert job["status"] == "done" and job["subtitle_lang"] == "en"
    assert "Showing English: Gemini rejected the API key" in job["warning"]


def test_partial_failure_shows_what_exists_and_the_next_play_finishes_it(
        client, run_job, store, backend, sample_video):
    store.update({"gemini_api_key": "key"})
    many = "".join(f"{n}\n00:00:{n:02d},000 --> 00:00:{n:02d},800\nLine number {n}\n\n" for n in range(1, 46))
    sidecar(sample_video, many)  # 45 cues: one batch of 40 and one of 5

    # The 5-line batch fails every attempt (it is too small to split); the other succeeds.
    original = backend.generate
    def flaky(**kw):
        if len(backend.requested_ids(kw["prompt"])) == 5:
            backend.calls.append(kw)
            return "garbage"
        return original(**kw)
    backend.generate = flaky
    first = run_job(path=str(sample_video))
    assert first["subtitle_lang"] == "he" and "5 of 45 lines could not be translated" in first["warning"]
    texts = [c.text.lstrip(RLM) for c in parse_srt(client.get(f"/jobs/{first["id"]}/subtitles.srt").text)]
    assert texts[0] == "תרגום 1" and texts[44] == "Line number 45"  # English kept where missing

    backend.generate = original
    backend.calls.clear()
    second = run_job(path=str(sample_video))
    assert second["warning"] is None and second["subtitle_lang"] == "he"
    assert [len(backend.requested_ids(c["prompt"])) for c in backend.calls] == [5]  # only the missing batch
    texts = [c.text.lstrip(RLM) for c in parse_srt(client.get(f"/jobs/{second["id"]}/subtitles.srt").text)]
    assert texts[44] == "תרגום 45"


# --- the Gemini backend (HTTP faked) -------------------------------------------------------
def gemini(handler):
    import httpx
    from hebsub_core.translate.gemini import GeminiBackend
    return GeminiBackend("the-key", "gemini-test", transport=httpx.MockTransport(handler))


def test_gemini_request_carries_system_prompt_schema_and_audio():
    import base64, httpx
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"translations": []}'}]}}]})

    backend = gemini(handler)
    out = backend.generate(system="SYS", prompt="PROMPT", audio=b"opus-bytes", audio_mime="audio/ogg", schema={"type": "object"})
    assert out == '{"translations": []}' and backend.name == "gemini:gemini-test"
    request = seen[0]
    assert request.url.path.endswith("/models/gemini-test:generateContent")
    assert request.headers["x-goog-api-key"] == "the-key" and "the-key" not in str(request.url)
    body = json.loads(request.content)
    assert body["system_instruction"]["parts"][0]["text"] == "SYS"
    audio_part, text_part = body["contents"][0]["parts"]
    assert base64.b64decode(audio_part["inline_data"]["data"]) == b"opus-bytes"
    assert audio_part["inline_data"]["mime_type"] == "audio/ogg" and text_part == {"text": "PROMPT"}
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["responseJsonSchema"] == {"type": "object"}

    backend.generate(system="SYS", prompt="PROMPT", audio=None, audio_mime=None, schema={})
    assert json.loads(seen[1].content)["contents"][0]["parts"] == [{"text": "PROMPT"}]  # text only


@pytest.mark.parametrize(
    "status, message, fatal, text",
    [
        (400, "API key not valid. Please pass a valid API key.", True, "rejected the API key"),
        (403, "Permission denied", True, "rejected the API key"),
        (404, "models/x is not found", True, "does not know the model"),
        (429, "Resource exhausted, retry in 12s (requests per minute)", False, "rate-limiting"),
        (429, "You exceeded your current quota, please check your plan and billing details", False, "rate-limiting"),
        (400, "Invalid JSON payload", True, "refused the request"),
        (503, "The model is overloaded", False, "Gemini error 503"),
    ],
)
def test_gemini_errors_are_classified(status, message, fatal, text):
    import httpx
    backend = gemini(lambda request: httpx.Response(status, json={"error": {"message": message}}))
    with pytest.raises(BackendError, match=text) as caught:
        backend.generate(system="s", prompt="p", audio=None, audio_mime=None, schema={})
    assert caught.value.fatal is fatal


def test_gemini_empty_or_blocked_answer_is_retryable():
    import httpx
    backend = gemini(lambda request: httpx.Response(200, json={"candidates": [{"finishReason": "SAFETY"}]}))
    with pytest.raises(BackendError, match="empty answer") as caught:
        backend.generate(system="s", prompt="p", audio=None, audio_mime=None, schema={})
    assert caught.value.fatal is False


def _quota_response(quota_id: str, retry: str):
    import httpx
    return httpx.Response(429, json={"error": {"message": "You exceeded your current quota, please check your plan and billing details.", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": quota_id}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry}]}})


def test_gemini_daily_quota_stops_but_a_per_minute_limit_waits():
    # Both arrive as 429 with the same message; the details tell them apart.
    daily = gemini(lambda r: _quota_response("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "69535s"))
    with pytest.raises(BackendError, match="daily Gemini quota") as caught:
        daily.generate(system="s", prompt="p", audio=None, audio_mime=None, schema={})
    assert caught.value.fatal and caught.value.daily_quota and "free tier" in str(caught.value)

    minute = gemini(lambda r: _quota_response("GenerateContentInputTokensPerModelPerMinute-FreeTier", "12.5s"))
    with pytest.raises(BackendError, match="rate-limiting") as caught:
        minute.generate(system="s", prompt="p", audio=None, audio_mime=None, schema={})
    assert not caught.value.fatal and caught.value.retry_after == 13.5


def test_fallback_model_takes_over_when_the_daily_quota_is_spent(backend):
    from hebsub_core.translate.gemini import FallbackBackend

    class Spent:
        name, calls = "main", 0
        def generate(self, **kw):
            Spent.calls += 1
            raise BackendError("daily quota", fatal=True, daily_quota=True)

    chain = FallbackBackend([Spent(), backend])
    assert chain.name == "main"
    assert len(translator(chain).translate(batch())) == 6
    translator(chain).translate(batch())
    assert Spent.calls == 1 and len(backend.calls) == 2  # the spent model is not asked again

    # A bad key is not a quota problem: no fallback, the error surfaces.
    backend.script = [BackendError("bad key", fatal=True)]
    with pytest.raises(BackendError, match="bad key"):
        translator(FallbackBackend([backend, backend])).translate(batch())

    # When the last model is spent too, the quota error surfaces.
    with pytest.raises(BackendError, match="daily quota"):
        translator(FallbackBackend([Spent(), Spent()])).translate(batch())


def test_a_translation_finished_by_the_fallback_model_says_so(run_job, store, backend, sample_video):
    from types import SimpleNamespace

    # What FallbackBackend looks like once the main model's daily quota is spent.
    backend.name, backend.active = "gemini:strong", SimpleNamespace(name="gemini:weak")
    store.update({"gemini_api_key": "key"})
    sidecar(sample_video)
    job = run_job(path=str(sample_video))
    assert job["subtitle_lang"] == "he"
    assert "daily quota of strong ran out, so weak translated" in job["warning"]


def test_without_a_tmdb_key_the_translation_carries_a_note(run_job, store, sample_video):
    store.update({"gemini_api_key": "key", "tmdb_api_key": ""})
    sidecar(sample_video)
    job = run_job(path=str(sample_video))
    assert job["subtitle_lang"] == "he" and "TMDB API key is not set" in job["warning"]
