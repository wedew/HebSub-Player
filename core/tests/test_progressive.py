"""Progressive translation: playhead-first order, section-by-section swap, cancel and resume."""
from __future__ import annotations

from hebsub_core.pipeline.translate_stage import pick_next
from hebsub_core.subs import RLM, Cue, parse_srt
from hebsub_core.translate.batching import make_batches

# 200 cues, one every 10 seconds: five batches of 40 covering 0-400 s, 400-800 s, ...
LONG_SRT = "".join(
    f"{n}\n{(n - 1) * 10 // 3600:02d}:{(n - 1) * 10 % 3600 // 60:02d}:{(n - 1) * 10 % 60:02d},000 --> "
    f"{(n - 1) * 10 // 3600:02d}:{(n - 1) * 10 % 3600 // 60:02d}:{(n - 1) * 10 % 60:02d},900\nLine number {n}\n\n"
    for n in range(1, 201))


def first_ids(backend) -> list[int]:
    """The first cue id of each request, in the order the requests were made."""
    return [backend.requested_ids(call["prompt"])[0] for call in backend.calls]


def start(client, store, video):
    store.update({"gemini_api_key": "key"})
    video.with_name(f"{video.stem}.en.srt").write_text(LONG_SRT, encoding="utf-8")
    return client.post("/jobs", json={"path": str(video)}).json()["id"]


def texts(client, job_id) -> list[str]:
    return [c.text.lstrip(RLM) for c in parse_srt(client.get(f"/jobs/{job_id}/subtitles.srt").text)]


# --- choosing the next batch -----------------------------------------------------------
def test_pick_next_goes_forward_from_the_playhead_then_back():
    cues = [Cue(n * 10_000, n * 10_000 + 900, f"line {n}") for n in range(200)]
    pending = make_batches(cues)  # batch i covers [i*400 s, (i+1)*400 s)
    order = []
    while (batch := pick_next(pending, playhead_ms=1_000_000)) is not None:  # viewer at 16:40, inside batch 2
        order.append(batch.index)
        pending.remove(batch)
    assert order == [2, 3, 4, 1, 0]  # on screen now, then what comes next, then back from the nearest
    assert pick_next([], 0) is None


def test_pick_next_at_the_start_is_simply_in_order():
    cues = [Cue(n * 10_000, n * 10_000 + 900, f"line {n}") for n in range(120)]
    pending = make_batches(cues)
    assert [pick_next(pending[i:], 0).index for i in range(3)] == [0, 1, 2]


# --- through the service ---------------------------------------------------------------
def test_translation_starts_where_the_viewer_is(client, store, backend, sample_video, wait_for_job):
    original = backend.generate

    def generate(**kw):
        if not backend.calls:  # as the first request goes out, the viewer jumps to 20:00
            client.post(f"/jobs/{job_id}/playhead", json={"position": 1200.0})
        return original(**kw)

    backend.generate = generate
    job_id = start(client, store, sample_video)
    job = wait_for_job(client, job_id)

    assert job["status"] == "done" and job["subtitle_lang"] == "he"
    # Batch 0 was already on its way; then the batch at 20:00 (cues 121-160), onward, and back.
    assert first_ids(backend) == [1, 121, 161, 81, 41]


def test_subtitle_turns_hebrew_section_by_section(client, store, backend, sample_video, wait_for_job):
    seen = []
    original = backend.generate

    def generate(**kw):
        if backend.calls:  # before every request after the first, look at what is being served
            job = client.get(f"/jobs/{job_id}").json()
            seen.append((job["subtitle_version"], job["subtitle_lang"], job["progress"], texts(client, job_id)))
        return original(**kw)

    backend.generate = generate
    job_id = start(client, store, sample_video)
    job = wait_for_job(client, job_id)

    # After one batch: the first 40 lines are Hebrew, the rest still English, timings untouched.
    version, lang, progress, lines = seen[0]
    assert (lang, progress) == ("he", 0.2)
    assert lines[0] == "תרגום 1" and lines[39] == "תרגום 40" and lines[40] == "Line number 41"
    # Each finished batch publishes a new version for clients to reload.
    assert [s[0] for s in seen] == [version, version + 1, version + 2, version + 3]
    assert [sum(line.startswith("תרגום") for line in s[3]) for s in seen] == [40, 80, 120, 160]

    assert job["subtitle_version"] == version + 4 and job["progress"] is None
    assert all(line.startswith("תרגום") for line in texts(client, job_id))
    english = parse_srt(LONG_SRT)
    final = parse_srt(client.get(f"/jobs/{job_id}/subtitles.srt").text)
    assert [(c.start, c.end) for c in final] == [(c.start, c.end) for c in english]


def test_cancel_stops_new_work_and_the_next_play_resumes(client, store, backend, sample_video, wait_for_job, run_job):
    original = backend.generate

    def generate(**kw):
        if len(backend.calls) == 1:  # while the second batch is being translated, the viewer leaves
            assert client.post(f"/jobs/{job_id}/cancel").status_code == 200
        return original(**kw)

    backend.generate = generate
    job_id = start(client, store, sample_video)
    job = wait_for_job(client, job_id)

    assert job["status"] == "cancelled"
    assert len(backend.calls) == 2  # the request in flight finished; nothing new was started
    assert client.post(f"/jobs/{job_id}/cancel").json()["status"] == "cancelled"  # harmless to repeat

    backend.generate = original
    backend.calls.clear()
    seen_first = []
    again_id = client.post("/jobs", json={"path": str(sample_video)}).json()["id"]
    again = wait_for_job(client, again_id)
    assert again["status"] == "done" and again["subtitle_lang"] == "he"
    assert first_ids(backend) == [81, 121, 161]  # only the three batches that were never done
    assert all(line.startswith("תרגום") for line in texts(client, again_id))


def test_resumed_job_shows_the_finished_part_immediately(client, store, backend, sample_video, wait_for_job):
    original = backend.generate
    backend.generate = lambda **kw: (client.post(f"/jobs/{job_id}/cancel"), original(**kw))[1]
    job_id = start(client, store, sample_video)
    wait_for_job(client, job_id)  # cancelled after one batch

    served = []
    def generate(**kw):
        if not served:  # before the resumed job has translated anything new
            served.append(texts(client, again_id))
        return original(**kw)
    backend.generate = generate
    again_id = client.post("/jobs", json={"path": str(sample_video)}).json()["id"]
    wait_for_job(client, again_id)
    assert served[0][0] == "תרגום 1" and served[0][199] == "Line number 200"


def test_playhead_and_cancel_need_an_existing_job(client):
    assert client.post("/jobs/nope/playhead", json={"position": 1}).status_code == 404
    assert client.post("/jobs/nope/cancel").status_code == 404
