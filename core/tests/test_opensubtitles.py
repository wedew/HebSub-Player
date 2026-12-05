from __future__ import annotations

import pytest

from hebsub_core.config import Settings
from hebsub_core.identify import parse_filename
from hebsub_core.jobs import MatchType
from hebsub_core.providers.base import SearchRequest, SourceError
from hebsub_core.providers.opensubtitles import OpenSubtitlesSource, pick_best
from samples import ENGLISH_SRT, HEBREW_SRT, os_result

HASH = "8e245d9679d31e12"


def make_source(fake, **settings) -> OpenSubtitlesSource:
    current = Settings(opensubtitles_api_key="key", **settings)
    return OpenSubtitlesSource(lambda: current, transport=fake.transport)


def request(filename="Breaking.Bad.S02E05.720p.HDTV.x264-GRP.mkv", tmdb_id=None) -> SearchRequest:
    return SearchRequest(filename=filename, moviehash=HASH, parsed=parse_filename(filename), tmdb_id=tmdb_id)


def test_exact_hash_match_is_used_first(opensubtitles):
    opensubtitles.by_hash["he"] = [os_result(10, "Other.Release", hash_match=False),
                                   os_result(20, "Breaking.Bad.S02E05.GRP", hash_match=True)]
    opensubtitles.by_name["he"] = [os_result(30, "name result")]
    opensubtitles.files[20] = HEBREW_SRT.encode()

    found = make_source(opensubtitles).find(request(), "he")

    assert found.match_type is MatchType.hash and found.lang == "he"
    assert "שלום לך." in found.text
    assert opensubtitles.downloads == [20]
    assert len(opensubtitles.searches) == 1  # no title search was needed
    assert opensubtitles.searches[0]["moviehash"] == HASH and opensubtitles.searches[0]["languages"] == "he"


def test_falls_back_to_title_season_and_episode(opensubtitles):
    opensubtitles.by_name["en"] = [os_result(30, "Breaking.Bad.S02E05.720p.HDTV.x264-GRP")]
    opensubtitles.files[30] = ENGLISH_SRT.encode()

    found = make_source(opensubtitles).find(request(), "en")

    assert found.match_type is MatchType.name
    by_hash, by_name = opensubtitles.searches
    assert "moviehash" in by_hash and "moviehash" not in by_name
    assert by_name["query"] == "breaking bad"
    assert (by_name["season_number"], by_name["episode_number"], by_name["type"]) == ("2", "5", "episode")
    assert list(by_name) == sorted(by_name)  # the API wants parameters in alphabetical order


def test_title_search_uses_the_tmdb_id_when_known(opensubtitles):
    make_source(opensubtitles).find(request(tmdb_id=1396), "en")
    assert opensubtitles.searches[1]["parent_tmdb_id"] == "1396" and "query" not in opensubtitles.searches[1]

    opensubtitles.searches.clear()
    make_source(opensubtitles).find(request("The.Matrix.1999.1080p.mkv", tmdb_id=603), "en")
    assert opensubtitles.searches[1] == {"ai_translated": "exclude", "languages": "en", "tmdb_id": "603", "type": "movie"}

    opensubtitles.searches.clear()
    make_source(opensubtitles).find(request("The.Matrix.1999.1080p.mkv"), "en")
    assert (opensubtitles.searches[1]["query"], opensubtitles.searches[1]["year"]) == ("the matrix", "1999")


def test_nothing_found_downloads_nothing(opensubtitles):
    assert make_source(opensubtitles).find(request(), "he") is None
    assert opensubtitles.downloads == []


def test_missing_api_key_is_a_clear_error(opensubtitles):
    source = OpenSubtitlesSource(lambda: Settings(), transport=opensubtitles.transport)
    with pytest.raises(SourceError, match="API key is not set"):
        source.find(request(), "he")
    assert opensubtitles.searches == []


def test_daily_limit_is_a_clear_error(opensubtitles):
    opensubtitles.by_name["en"] = [os_result(30, "x")]
    opensubtitles.quota_exceeded = True
    with pytest.raises(SourceError, match="daily download limit"):
        make_source(opensubtitles).find(request(), "en")


def test_login_happens_once_and_only_when_credentials_are_set(opensubtitles):
    opensubtitles.by_name["en"] = [os_result(30, "x")]
    opensubtitles.files[30] = ENGLISH_SRT.encode()

    make_source(opensubtitles).find(request(), "en")
    assert opensubtitles.logins == 0

    source = make_source(opensubtitles, opensubtitles_username="u", opensubtitles_password="p")
    source.find(request(), "en")
    source.find(request(), "en")
    assert opensubtitles.logins == 1


def test_pick_best_prefers_same_release_then_trusted_then_popular():
    filename = "Movie.2020.1080p.BluRay.x264-SPARKS.mkv"
    results = [
        os_result(1, "Movie.2020.720p.WEB-DL", downloads=9000),
        os_result(2, "Movie.2020.1080p.BluRay.x264-SPARKS", downloads=5),
        os_result(3, "Movie.2020.CD1", downloads=99999, files=2),  # multi-part: never chosen
    ]
    assert pick_best(results, filename, hash_only=False)["id"] == "2"
    assert pick_best(results, filename, hash_only=True) is None
    same = [os_result(4, "Movie", downloads=50), os_result(5, "Movie", downloads=10, trusted=True)]
    assert pick_best(same, filename, hash_only=False)["id"] == "5"
    assert pick_best([], filename, hash_only=False) is None


def test_word_search_results_for_another_title_are_ignored(opensubtitles):
    def result(file_id, **feature):
        item = os_result(file_id, "Some.Release", downloads=1000 - file_id)
        item["attributes"]["feature_details"] = feature
        return item

    opensubtitles.by_name["en"] = [
        result(1, title="Sample People", year=2021),  # different title
        result(2, title="The Matrix Reloaded", year=2003),  # contains the words, wrong year
        result(3, title="The Matrix", year=1999),
    ]
    opensubtitles.files[3] = ENGLISH_SRT.encode()
    make_source(opensubtitles).find(request("The.Matrix.1999.1080p.mkv"), "en")
    assert opensubtitles.downloads == [3]

    opensubtitles.downloads.clear()
    opensubtitles.by_name["en"] = [
        result(4, parent_title="Breaking Bad", title="Other", season_number=2, episode_number=6),
        result(5, parent_title="Breaking Bad", title="Breakage", season_number=2, episode_number=5),
    ]
    opensubtitles.files[5] = ENGLISH_SRT.encode()
    make_source(opensubtitles).find(request(), "en")
    assert opensubtitles.downloads == [5]

    opensubtitles.downloads.clear()
    opensubtitles.by_name["en"] = [result(6, title="Unrelated Film", year=2020)]
    assert make_source(opensubtitles).find(request("Speech.Sample.2021.720p.mkv"), "en") is None
    assert opensubtitles.downloads == []


def test_same_named_older_series_is_not_matched(opensubtitles):
    """The reported bug: "Dexter - Resurrection (2025) S02E06" got the 2007 "Dexter" S02E06 subtitle."""
    old = os_result(1, "dexter.s02e06.720p.bluray.x264-sinners", downloads=9000)
    old["attributes"]["feature_details"] = {"parent_title": "Dexter", "title": "Dex, Lies, and Videotape",
                                           "year": 2007, "season_number": 2, "episode_number": 6}
    opensubtitles.by_name["he"] = [old]
    name = "Dexter - Resurrection (2025) S02E06 Panic Attack (1080p AMZN Webrip x265 - JBENT)[TAoE].mkv"
    assert make_source(opensubtitles).find(request(name), "he") is None
    assert opensubtitles.downloads == []
    assert opensubtitles.searches[1]["query"] == "dexter resurrection"

    # Even if the title had been read as plain "Dexter", the year rules the old series out.
    from hebsub_core.identify import ParsedName
    from hebsub_core.providers.opensubtitles import is_same_title
    plain = ParsedName(type="episode", title="Dexter", year=2025, season=2, episode=6)
    assert not is_same_title(old["attributes"], plain)
    assert is_same_title(old["attributes"], plain.model_copy(update={"year": 2006}))
