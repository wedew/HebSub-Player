from hebsub_player.settings_dialog import collect_changes
from hebsub_player.status import format_time, status_text


def test_stage_texts():
    assert status_text({"status": "running", "stage": "searching"}) == ("Searching subtitles", False)
    assert status_text({"status": "running", "stage": "syncing"}) == ("Syncing", False)
    assert status_text({"status": "running", "stage": "translating", "progress": 0.4}) == ("Translating 40%", False)
    transcribing = {"status": "running", "stage": "searching", "message": "Transcribing audio", "progress": 0.12}
    assert status_text(transcribing) == ("Transcribing audio 12%", False)


def test_error_and_done():
    text, is_error = status_text({"status": "error", "error": "No subtitles found"})
    assert is_error and "No subtitles found" in text
    ready = {"status": "done", "subtitles_ready": True, "audio_synced": True}
    assert status_text({**ready, "subtitle_lang": "he"}) == ("Hebrew subtitles ready", False)
    assert status_text({**ready, "subtitle_lang": "en"}) == ("English subtitles loaded", False)
    assert "timing may be off" in status_text({**ready, "subtitle_lang": "he", "audio_synced": False})[0]
    assert status_text({"status": "done", "subtitles_ready": False}) == ("", False)


def test_format_time():
    assert format_time(None) == "--:--"
    assert format_time(65) == "1:05"
    assert format_time(3725.9) == "1:02:05"


def test_settings_send_only_the_secrets_that_were_typed():
    changes = collect_changes({"gemini_api_key": "  abc ", "tmdb_api_key": "", "opensubtitles_api_key": "  "},
                              {"gemini_model": "m", "whisper_enabled": False})
    assert changes == {"gemini_api_key": "abc", "gemini_model": "m", "whisper_enabled": False}


def test_welcome_lists_only_the_missing_keys():
    from hebsub_player.welcome import missing_keys, welcome_text

    assert missing_keys({}) == ["OpenSubtitles", "Gemini", "TMDB"]
    assert missing_keys({"opensubtitles_api_key_set": True, "gemini_api_key_set": True,
                         "tmdb_api_key_set": True}) == []
    missing = missing_keys({"opensubtitles_api_key_set": True, "gemini_api_key_set": False})
    assert missing == ["Gemini", "TMDB"]
    text = welcome_text(missing)
    assert "Gemini" in text and "TMDB" in text and "OpenSubtitles" not in text
