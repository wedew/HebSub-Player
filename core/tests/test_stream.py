"""The converted stream for a TV that cannot play a file as it is."""
from __future__ import annotations

import json
import subprocess

import pytest

from hebsub_core.binaries import find_tool
from hebsub_core.stream import keyframe_before


@pytest.fixture(scope="session")
def tv_video(ffmpeg, tmp_path_factory):
    """20 seconds of MPEG-2 video (which is copied, not converted) with a keyframe every
    2 seconds and B-frames, and AC3 sound."""
    path = tmp_path_factory.mktemp("stream") / "Tv.Movie.2021.mkv"
    subprocess.run(
        [ffmpeg, "-v", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=20",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=20",
         "-c:v", "mpeg2video", "-bf", "2", "-g", "50", "-c:a", "ac3", str(path)],
        check=True, timeout=120,
    )
    return path


def _probe(data: bytes, tmp_path) -> dict:
    out = tmp_path / "out.ts"
    out.write_bytes(data)
    result = subprocess.run(
        [find_tool("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(out)],
        capture_output=True, text=True, check=True, timeout=60,
    )
    return json.loads(result.stdout)


def _keyframes(video) -> list[float]:
    result = subprocess.run(
        [find_tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,flags",
         "-of", "csv=p=0", str(video)], capture_output=True, text=True, check=True, timeout=60)
    return sorted(float(line.split(",")[0]) for line in result.stdout.splitlines() if ",K" in line)


def test_keyframe_before(tv_video):
    keyframes = _keyframes(tv_video)
    assert len(keyframes) >= 8
    assert keyframe_before(str(tv_video), 0) == 0
    assert keyframe_before(str(tv_video), 7.3) == max(k for k in keyframes if k <= 7.3)
    assert keyframe_before(str(tv_video), keyframes[5]) == keyframes[5]


def test_stream_copies_the_picture_and_converts_the_sound(client, run_job, tv_video, tmp_path):
    job = run_job(path=str(tv_video))

    plan = client.get(f"/jobs/{job['id']}/stream/start", params={"at": 7.3}).json()
    assert plan["video"] == "copy" and (plan["video_codec"], plan["audio_codec"]) == ("mpeg2video", "ac3")
    assert plan["start"] == max(k for k in _keyframes(tv_video) if k <= 7.3)

    response = client.get(f"/jobs/{job['id']}/stream", params={"start": plan["start"], "video": plan["video"]})
    assert response.status_code == 200 and response.headers["content-type"] == "video/mp2t"
    info = _probe(response.content, tmp_path)
    codecs = {s["codec_type"]: s for s in info["streams"]}
    assert codecs["video"]["codec_name"] == "mpeg2video"
    assert (codecs["audio"]["codec_name"], codecs["audio"]["channels"]) == ("aac", 2)
    # The stream's clock starts at zero and it runs from the keyframe to the end of the video.
    assert float(info["format"]["start_time"]) < 0.2
    assert float(codecs["video"]["duration"]) == pytest.approx(20 - plan["start"], abs=0.1)


def test_stream_converts_a_picture_the_tv_cannot_play(client, run_job, sample_video, tmp_path):
    job = run_job(path=str(sample_video))  # MPEG-4 part 2 video

    plan = client.get(f"/jobs/{job['id']}/stream/start", params={"at": 2}).json()
    assert plan["video"] == "convert" and plan["start"] == 2

    response = client.get(f"/jobs/{job['id']}/stream", params={"start": 2, "video": "convert"})
    assert response.status_code == 200
    info = _probe(response.content, tmp_path)
    assert {s["codec_type"]: s["codec_name"] for s in info["streams"]} == {"video": "h264", "audio": "aac"}
    assert float(info["format"]["duration"]) == pytest.approx(3.0, abs=0.5)


def test_stream_needs_a_video_the_pc_can_read(client):
    job = client.post("/jobs", json={"filename": "Breaking.Bad.S02E05.720p.mkv", "size": 734003200,
                                     "duration": 2820.5, "moviehash": "8e245d9679d31e12"}).json()
    assert client.get(f"/jobs/{job['id']}/stream/start").status_code == 409
    assert client.get(f"/jobs/{job['id']}/stream").status_code == 409
