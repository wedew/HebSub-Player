from hebsub_core.subs import (
    RLM, Cue, compose_srt, compose_vtt, decode_subtitle_bytes, guess_language, normalize_srt, parse_srt,
)

MESSY = """﻿7
00:00:01,000 --> 00:00:02,500
<i>Hello</i> {\\an8}there.
<font color="#fff">Second line</font>
9
00:00:03.5 --> 00:00:04,000
No blank line before me

12
00:00:10,000 --> 00:00:09,000
Ends before it starts

13
00:00:20,000 --> 00:00:21,000
<i></i>
"""


def test_parse_is_lenient_and_strips_markup():
    cues = parse_srt(MESSY)
    assert cues == [
        Cue(1000, 2500, "Hello there.\nSecond line"),
        Cue(3500, 4000, "No blank line before me"),
    ]


def test_round_trip_renumbers():
    text = normalize_srt(MESSY)
    assert text.startswith("1\n00:00:01,000 --> 00:00:02,500\nHello there.\nSecond line\n\n2\n00:00:03,500")
    assert parse_srt(text) == parse_srt(MESSY)
    assert compose_srt([]) == ""


def test_vtt_marks_hebrew_lines_right_to_left():
    cues = [Cue(1000, 2500, "שלום.\n2024 הייתה שנה טובה"), Cue(3000, 4000, "OK, בסדר <3 & more")]
    vtt = compose_vtt(cues, "he")
    assert vtt.startswith("WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.500\n")
    lines = [l for l in vtt.splitlines() if l and not l[0].isdigit() and l != "WEBVTT"]
    assert all(line.startswith(RLM) for line in lines)  # even lines that begin with digits or Latin
    assert "&lt;3 &amp; more" in vtt
    assert RLM not in compose_vtt([Cue(0, 1000, "Hello")], "en")


def test_decoding_legacy_hebrew_and_utf16():
    hebrew = "שלום עולם, מה שלומך היום?"
    assert decode_subtitle_bytes(hebrew.encode("cp1255"), "he") == hebrew
    assert decode_subtitle_bytes(hebrew.encode("cp1255")) == hebrew  # language unknown
    assert decode_subtitle_bytes(hebrew.encode("utf-16")) == hebrew
    assert decode_subtitle_bytes("﻿café".encode("utf-8")) == "café"
    assert decode_subtitle_bytes("café au lait".encode("cp1252"), "en") == "café au lait"


def test_guess_language():
    assert guess_language("שלום " * 30) == "he"
    assert guess_language("hello world " * 30) == "en"
    assert guess_language("123") is None


def test_legacy_hebrew_punctuation_is_restored_to_logical_order():
    from hebsub_core.subs import fix_legacy_rtl_punctuation, has_legacy_rtl_punctuation

    legacy = [Cue(i * 1000, i * 1000 + 900, text) for i, text in enumerate([
        ".שאת גבר", "?מה קרה", "!לא", "...אני חושב ש", ",טוב\n.בוא נלך", "?מה שלומך -\n.בסדר -",
        "OK",
    ])]
    assert has_legacy_rtl_punctuation(legacy)
    fixed = [c.text for c in fix_legacy_rtl_punctuation(legacy)]
    assert fixed == ["שאת גבר.", "מה קרה?", "לא!", "אני חושב ש...", "טוב,\nבוא נלך.",
                     "- מה שלומך?\n- בסדר.", "OK"]
    assert [(c.start, c.end) for c in fix_legacy_rtl_punctuation(legacy)] == [(c.start, c.end) for c in legacy]


def test_correct_hebrew_is_left_alone():
    from hebsub_core.subs import fix_legacy_rtl_punctuation, has_legacy_rtl_punctuation

    modern = [Cue(i * 1000, i * 1000 + 900, text) for i, text in enumerate([
        "שלום לך.", "מה קרה?", "לא!", "...ואז הוא הלך.", "- מה שלומך?\n- בסדר.", "טוב, בוא נלך.", "כן.", "למה?",
    ])]
    assert not has_legacy_rtl_punctuation(modern)
    assert fix_legacy_rtl_punctuation(modern) is modern


def test_rtl_marks_only_on_lines_with_hebrew():
    from hebsub_core.subs import add_rtl_marks
    marked = add_rtl_marks("Dexter, אתה שומע?\nOK.\n- לאן?\n42")
    assert marked.split("\n") == [f"{RLM}Dexter, אתה שומע?", "OK.", f"{RLM}- לאן?", "42"]
    assert add_rtl_marks(marked) == marked  # never doubled
