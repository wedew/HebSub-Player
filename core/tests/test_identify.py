import pytest

from hebsub_core.identify import parse_filename


@pytest.mark.parametrize(
    "filename, title, year",
    [
        ("The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv", "The Matrix", 1999),
        ("Inception (2010) [1080p].mp4", "Inception", 2010),
        ("Blade Runner 2049 2017 2160p UHD.mkv", "Blade Runner 2049", 2017),
        (r"D:\Movies\Parasite.2019.KOREAN.720p.WEB-DL.mkv", "Parasite", 2019),
    ],
)
def test_movies(filename, title, year):
    parsed = parse_filename(filename)
    assert parsed.type == "movie"
    assert parsed.title == title
    assert parsed.year == year
    assert parsed.season is None and parsed.episode is None


@pytest.mark.parametrize(
    "filename, title, season, episode",
    [
        ("Breaking.Bad.S02E05.720p.HDTV.x264.mkv", "Breaking Bad", 2, 5),
        ("the.office.us.s03e12.dvdrip.avi", "the office", 3, 12),
        ("Severance - 1x07 - Defiant Jazz.mkv", "Severance", 1, 7),
        ("Friends.S01E01E02.1080p.mkv", "Friends", 1, 1),  # double episode: first one
    ],
)
def test_episodes(filename, title, season, episode):
    parsed = parse_filename(filename)
    assert parsed.type == "episode"
    assert parsed.title.lower() == title.lower()
    assert (parsed.season, parsed.episode) == (season, episode)


def test_unparseable_name_still_returns_something():
    # A camera-style name carries no real title or year; parsing must not fail.
    # (guessit reads the digits as an episode number, so the type is not asserted.)
    parsed = parse_filename("VID_0001.mp4")
    assert parsed.type in ("movie", "episode")
    assert parsed.year is None


def test_title_with_a_subtitle_part_is_kept_whole():
    name = "Dexter - Resurrection (2025) S02E06 Panic Attack (1080p AMZN Webrip x265 10bit EAC3 5.1 English - JBENT)[TAoE].mkv"
    parsed = parse_filename(name)
    assert parsed.title == "Dexter Resurrection"
    assert (parsed.type, parsed.year, parsed.season, parsed.episode) == ("episode", 2025, 2, 6)
