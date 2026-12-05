"""The finished Hebrew subtitle is saved next to the video and reused from there."""
from __future__ import annotations

import shutil

from hebsub_core.subs import RLM, parse_srt
from samples import HEBREW_SRT, os_result


# Long enough for an untagged "Movie.srt" to be recognised by its alphabet, as real files are.
LINES = 14
LONG_ENGLISH = "".join(f"{n}\n00:00:{n:02d},000 --> 00:00:{n:02d},800\nThis is spoken line number {n}\n\n"
                       for n in range(1, LINES + 1))
TRANSLATED = [RLM + f"תרגום {n}" for n in range(1, LINES + 1)]


def english_sidecar(video, name=None):
    path = video.with_name(name or f"{video.stem}.en.srt")
    path.write_text(LONG_ENGLISH, encoding="utf-8")
    return path


def test_translation_is_saved_with_the_videos_own_name(run_job, store, sample_video):
    store.update({"gemini_api_key": "key"})
    english_sidecar(sample_video)
    job = run_job(path=str(sample_video))

    saved = sample_video.with_suffix(".srt")
    assert job["saved_subtitle"] == str(saved) and job["warning"] is None
    raw = saved.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw  # the form other players and TVs expect
    cues = parse_srt(raw.decode("utf-8-sig"))
    assert [c.text for c in cues] == TRANSLATED
    assert not list(sample_video.parent.glob("*.tmp"))


def test_saved_file_is_used_when_the_cache_is_gone(client, run_job, store, backend, sample_video):
    store.update({"gemini_api_key": "key"})
    english_sidecar(sample_video)
    first = run_job(path=str(sample_video))
    shutil.rmtree(client.app.state.cache.entry(first["media"]["moviehash"]).dir)
    calls = len(backend.calls)

    again = run_job(path=str(sample_video))
    assert (again["match_type"], again["subtitle_lang"]) == ("sidecar", "he")
    assert len(backend.calls) == calls  # nothing was translated again
    assert again["saved_subtitle"] is None  # and nothing was written again
    served = parse_srt(client.get(f"/jobs/{again['id']}/subtitles.srt").text)
    assert [c.text for c in served] == TRANSLATED  # marks are not doubled


def test_second_play_from_the_cache_does_not_write_again(run_job, store, sample_video):
    store.update({"gemini_api_key": "key"})
    english_sidecar(sample_video)
    run_job(path=str(sample_video))
    saved = sample_video.with_suffix(".srt")
    stamp = saved.stat().st_mtime_ns

    again = run_job(path=str(sample_video))
    assert again["match_type"] == "cache" and again["saved_subtitle"] is None
    assert saved.stat().st_mtime_ns == stamp


def test_an_existing_subtitle_file_is_never_overwritten(run_job, store, sample_video):
    store.update({"gemini_api_key": "key"})
    english = english_sidecar(sample_video, f"{sample_video.stem}.srt")  # the plain name is taken
    job = run_job(path=str(sample_video))

    assert job["saved_subtitle"] == str(sample_video.with_name(f"{sample_video.stem}.he.srt"))
    assert english.read_text(encoding="utf-8") == LONG_ENGLISH


def test_hebrew_downloaded_as_is_is_saved_too(run_job, store, opensubtitles, sample_video):
    store.update({"opensubtitles_api_key": "key"})
    opensubtitles.by_name["he"] = [os_result(3, "Test.Movie.2020.1080p.WEB")]
    opensubtitles.files[3] = HEBREW_SRT.encode()
    job = run_job(path=str(sample_video))

    assert job["subtitle_lang"] == "he"
    assert sample_video.with_suffix(".srt").is_file() and job["saved_subtitle"]


def test_nothing_is_saved_when_turned_off_or_still_english(run_job, store, sample_video):
    english_sidecar(sample_video)
    run_job(path=str(sample_video))  # no Gemini key: English only
    assert not sample_video.with_suffix(".srt").exists()

    store.update({"gemini_api_key": "key", "save_next_to_video": False})
    job = run_job(path=str(sample_video))
    assert job["subtitle_lang"] == "he" and job["saved_subtitle"] is None
    assert not sample_video.with_suffix(".srt").exists()


def test_incomplete_translation_is_not_saved(run_job, store, backend, sample_video):
    store.update({"gemini_api_key": "key"})
    english_sidecar(sample_video)
    backend.generate = lambda **kw: "garbage"
    job = run_job(path=str(sample_video))
    assert job["saved_subtitle"] is None and not sample_video.with_suffix(".srt").exists()


def test_metadata_only_mode_saves_nothing(run_job, store, opensubtitles):
    store.update({"opensubtitles_api_key": "key"})
    opensubtitles.by_name["he"] = [os_result(4, "Breaking.Bad.S02E05.720p")]
    opensubtitles.files[4] = HEBREW_SRT.encode()
    job = run_job(filename="Breaking.Bad.S02E05.720p.mkv", size=123456789, duration=2800.0,
                  moviehash="8e245d9679d31e12")
    assert job["subtitle_lang"] == "he" and job["saved_subtitle"] is None


def test_a_folder_that_cannot_be_written_is_only_a_warning(run_job, store, sample_video, monkeypatch):
    import hebsub_core.pipeline.save_stage as save_stage

    real_replace = save_stage.os.replace

    def refuse(src, dst):
        if str(dst).endswith(".srt") and str(dst).startswith(str(sample_video.parent)):
            raise PermissionError(13, "Access is denied")
        real_replace(src, dst)

    monkeypatch.setattr(save_stage.os, "replace", refuse)
    store.update({"gemini_api_key": "key"})
    english_sidecar(sample_video)
    job = run_job(path=str(sample_video))
    assert job["status"] == "done" and job["subtitle_lang"] == "he"
    assert "could not be saved next to the video" in job["warning"]


def test_video_with_its_own_hebrew_track_gets_no_file(run_job, video_with_embedded_subs):
    job = run_job(path=str(video_with_embedded_subs))
    assert (job["match_type"], job["subtitle_lang"], job["saved_subtitle"]) == ("embedded", "he", None)
    assert not list(video_with_embedded_subs.parent.glob("*.srt"))


def test_translation_of_an_embedded_english_track_is_saved_also_from_the_cache(
        run_job, store, ffmpeg, tmp_path):
    from conftest import _make_video

    english = tmp_path / "en.srt"
    english.write_text(LONG_ENGLISH, encoding="utf-8")
    video = tmp_path / "show" / "Some.Show.S01E01.720p.mkv"
    video.parent.mkdir()
    _make_video(ffmpeg, video, extra_inputs=["-i", str(english)],
                extra_args=["-map", "0:v", "-map", "1:a", "-map", "2:s", "-c:s", "srt",
                            "-metadata:s:s:0", "language=eng"])
    store.update({"gemini_api_key": "key"})
    saved = video.with_suffix(".srt")

    first = run_job(path=str(video))
    assert first["match_type"] == "embedded" and first["saved_subtitle"] == str(saved)

    saved.unlink()  # as for a video translated before this feature existed
    again = run_job(path=str(video))
    assert again["match_type"] == "cache" and again["saved_subtitle"] == str(saved)
    assert saved.is_file()
