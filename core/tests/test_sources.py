"""The provider fallback order, and the local sources (cache, embedded track, sidecar file)."""
from __future__ import annotations

import pytest

from hebsub_core.identify import parse_filename
from hebsub_core.jobs import MatchType
from hebsub_core.media import StreamInfo, probe
from hebsub_core.pipeline.search_stage import build_steps
from hebsub_core.providers.base import FoundSubtitle, SearchRequest, SourceError, find_first
from hebsub_core.providers.local import CachedSource, EmbeddedSource, SidecarSource

from samples import ENGLISH_SRT, HEBREW_SRT


class FakeSource:
    def __init__(self, name: str, has: dict[str, str] | None = None, error: str | None = None) -> None:
        self.name, self.has, self.error = name, has or {}, error

    def find(self, request, lang):
        if self.error:
            raise SourceError(self.error)
        if lang in self.has:
            return FoundSubtitle(lang, self.has[lang], MatchType.name, needs_sync=True)
        return None


def request(path=None, streams=()) -> SearchRequest:
    name = "Movie.2020.mkv"
    return SearchRequest(filename=name, moviehash="0" * 16, parsed=parse_filename(name),
                         path=path, streams=list(streams))


def steps(**having):
    """build_steps with fake sources; ``having`` maps a source name to the languages it holds."""
    sources = {
        name: FakeSource(name, {lang: (HEBREW_SRT if lang == "he" else ENGLISH_SRT) for lang in having.get(name, ())})
        for name in ("cache", "embedded", "sidecar", "opensubtitles", "whisper")
    }
    return build_steps(**sources)


FULL_ORDER = [
    "cache:he",
    "embedded:he", "sidecar:he", "opensubtitles:he",
    "cache:en",
    "embedded:en", "sidecar:en", "opensubtitles:en",
    "whisper:en",
]


def test_every_source_is_tried_in_the_specified_order_when_nothing_is_found():
    outcome = find_first(steps(), request())
    assert outcome.found is None
    assert outcome.tried == FULL_ORDER


@pytest.mark.parametrize(
    "having, expected_last, expected_lang",
    [
        # a. a cached Hebrew result beats everything
        ({"cache": ["he", "en"], "embedded": ["he"], "opensubtitles": ["he"]}, "cache:he", "he"),
        # b. existing Hebrew, in the order embedded -> sidecar -> OpenSubtitles
        ({"embedded": ["he", "en"], "sidecar": ["he"], "opensubtitles": ["he"]}, "embedded:he", "he"),
        ({"sidecar": ["he"], "opensubtitles": ["he"], "embedded": ["en"]}, "sidecar:he", "he"),
        ({"opensubtitles": ["he", "en"], "embedded": ["en"], "sidecar": ["en"]}, "opensubtitles:he", "he"),
        # Hebrew from the last Hebrew source still beats English from the first English source
        ({"opensubtitles": ["he"], "cache": ["en"]}, "opensubtitles:he", "he"),
        # c. English, in the order (cache) -> embedded -> sidecar -> OpenSubtitles
        ({"cache": ["en"], "embedded": ["en"]}, "cache:en", "en"),
        ({"embedded": ["en"], "sidecar": ["en"], "opensubtitles": ["en"]}, "embedded:en", "en"),
        ({"sidecar": ["en"], "opensubtitles": ["en"], "whisper": ["en"]}, "sidecar:en", "en"),
        ({"opensubtitles": ["en"], "whisper": ["en"]}, "opensubtitles:en", "en"),
        # d. transcription only when nothing else exists
        ({"whisper": ["en"]}, "whisper:en", "en"),
    ],
)
def test_search_stops_at_the_first_hit(having, expected_last, expected_lang):
    outcome = find_first(steps(**having), request())
    assert outcome.found.lang == expected_lang
    assert outcome.tried == FULL_ORDER[: FULL_ORDER.index(expected_last) + 1]


def test_a_failing_source_is_skipped_and_reported():
    chain = [(FakeSource("opensubtitles", error="daily limit reached"), "he"),
             (FakeSource("opensubtitles", error="daily limit reached"), "en"),
             (FakeSource("whisper", {"en": ENGLISH_SRT}), "en")]
    outcome = find_first(chain, request())
    assert outcome.found.lang == "en"
    assert outcome.problems == ["daily limit reached"]  # reported once, not per language


def test_a_subtitle_with_no_usable_cues_does_not_count_as_a_hit():
    chain = [(FakeSource("sidecar", {"en": "not a subtitle file"}), "en"),
             (FakeSource("opensubtitles", {"en": ENGLISH_SRT}), "en")]
    assert find_first(chain, request()).tried == ["sidecar:en", "opensubtitles:en"]


def test_found_text_is_normalized():
    found = find_first([(FakeSource("s", {"en": ENGLISH_SRT}), "en")], request()).found
    assert "<i>" not in found.text and "How are you?" in found.text


# --- local sources ---------------------------------------------------------------------
def test_local_sources_skip_themselves_without_a_file():
    """Metadata-only mode: the service cannot read the video, so only cache and network apply."""
    assert EmbeddedSource().find(request(path=None), "en") is None
    assert SidecarSource().find(request(path=None), "en") is None


def test_cached_source(cache):
    source, req = CachedSource(cache), request()
    assert source.find(req, "he") is None and source.find(req, "en") is None
    entry = cache.entry(req.moviehash)
    entry.write(entry.synced_path("en"), ENGLISH_SRT)
    assert source.find(req, "he") is None
    assert source.find(req, "en").match_type is MatchType.cache
    entry.write(entry.hebrew_path, HEBREW_SRT)
    assert source.find(req, "he").text == HEBREW_SRT


@pytest.mark.parametrize(
    "files, lang, expected",
    [
        (["Movie.2020.he.srt", "Movie.2020.en.srt"], "he", "Movie.2020.he.srt"),
        (["Movie.2020.heb.srt", "Movie.2020.eng.srt"], "en", "Movie.2020.eng.srt"),
        (["Movie.2020.srt"], "en", "Movie.2020.srt"),  # untagged: judged by its alphabet
        (["Movie.2020.srt"], "he", None),
        (["Movie.2020.fr.srt", "Other.Movie.en.srt", "Movie.2020.en.txt"], "en", None),
    ],
)
def test_sidecar_matching(tmp_path, files, lang, expected):
    video = tmp_path / "Movie.2020.mkv"
    video.write_bytes(b"")
    body = "1\n00:00:01,000 --> 00:00:02,000\n" + "This is an English subtitle line. " * 3 + "\n"
    for name in files:
        (tmp_path / name).write_text(HEBREW_SRT * 5 if ".he" in name else body, encoding="utf-8")
    found = SidecarSource().find(request(path=str(video)), lang)
    assert (found.detail if found else None) == expected
    if found:
        assert found.match_type is MatchType.sidecar and found.needs_sync


def test_untagged_hebrew_sidecar_in_legacy_encoding(tmp_path):
    video = tmp_path / "Movie.2020.mkv"
    video.write_bytes(b"")
    (tmp_path / "Movie.2020.srt").write_bytes((HEBREW_SRT * 5).encode("cp1255"))
    found = SidecarSource().find(request(path=str(video)), "he")
    assert found is not None and "שלום לך." in found.text
    assert SidecarSource().find(request(path=str(video)), "en") is None


def test_embedded_track_choice_prefers_full_text_tracks():
    streams = [
        StreamInfo(index=0, type="video", codec="h264"),
        StreamInfo(index=2, type="subtitle", codec="hdmv_pgs_subtitle", language="eng"),  # image: unusable
        StreamInfo(index=3, type="subtitle", codec="subrip", language="eng", forced=True),
        StreamInfo(index=4, type="subtitle", codec="ass", language="eng", hearing_impaired=True),
        StreamInfo(index=5, type="subtitle", codec="subrip", language="eng"),
        StreamInfo(index=6, type="subtitle", codec="subrip", language="heb"),
    ]
    assert EmbeddedSource.pick_stream(streams, "en").index == 5
    assert EmbeddedSource.pick_stream(streams, "he").index == 6
    assert EmbeddedSource.pick_stream(streams[:2], "en") is None  # only the image track
    assert EmbeddedSource.pick_stream(streams[:4], "en").index == 4  # SDH beats forced
    assert EmbeddedSource.pick_stream(streams[:3], "en").index == 3  # forced only when nothing else


def test_embedded_tracks_are_extracted_with_ffmpeg(video_with_embedded_subs):
    info = probe(video_with_embedded_subs)
    req = request(path=str(video_with_embedded_subs), streams=info.streams)
    hebrew = EmbeddedSource().find(req, "he")
    english = EmbeddedSource().find(req, "en")
    assert "שלום לך." in hebrew.text and "Hello there." in english.text
    assert hebrew.match_type is MatchType.embedded
    assert not hebrew.needs_sync  # embedded tracks are never synced
