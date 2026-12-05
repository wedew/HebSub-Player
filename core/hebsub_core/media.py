"""Read container facts (duration, streams) with ffprobe."""
from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from typing import Callable

from pydantic import BaseModel

from .binaries import find_tool

VIDEO_EXTENSIONS = {
    ".mkv", ".mp4", ".avi", ".mov", ".m4v", ".wmv", ".ts", ".m2ts", ".webm", ".mpg", ".mpeg", ".flv",
}

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ProbeError(RuntimeError):
    pass


class StreamInfo(BaseModel):
    index: int
    type: str  # "video" | "audio" | "subtitle" | ...
    codec: str | None = None
    language: str | None = None
    title: str | None = None
    forced: bool = False
    hearing_impaired: bool = False


class MediaInfo(BaseModel):
    duration: float | None = None
    streams: list[StreamInfo] = []

    def of_type(self, kind: str) -> list[StreamInfo]:
        return [s for s in self.streams if s.type == kind]


def is_video_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in VIDEO_EXTENSIONS


def probe(path: str | Path) -> MediaInfo:
    ffprobe = find_tool("ffprobe")
    if not ffprobe:
        raise ProbeError("ffprobe was not found. Run scripts/fetch_binaries.ps1 or install FFmpeg.")
    result = subprocess.run(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=_NO_WINDOW, timeout=60,
    )
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()[-1:] or ["unknown error"]
        raise ProbeError(f"Not a readable media file: {detail[0]}")
    data = json.loads(result.stdout or "{}")
    streams = [
        StreamInfo(
            index=s.get("index", i),
            type=s.get("codec_type", "unknown"),
            codec=s.get("codec_name"),
            language=(s.get("tags") or {}).get("language"),
            title=(s.get("tags") or {}).get("title"),
            forced=bool((s.get("disposition") or {}).get("forced")),
            hearing_impaired=bool((s.get("disposition") or {}).get("hearing_impaired")),
        )
        for i, s in enumerate(data.get("streams", []))
    ]
    if not any(s.type in ("video", "audio") for s in streams):
        raise ProbeError("Not a readable media file: no video or audio streams")
    raw_duration = (data.get("format") or {}).get("duration")
    try:
        duration = float(raw_duration) if raw_duration is not None else None
    except ValueError:
        duration = None
    return MediaInfo(duration=duration, streams=streams)


def run_ffmpeg(args: list[str], duration: float | None = None,
               on_progress: Callable[[float | None], None] = lambda fraction: None,
               cancelled: Callable[[], bool] = lambda: False) -> bool:
    """Run FFmpeg on ``args`` (everything after the program name) until it ends.

    For steps that read a whole video, which takes minutes when the video comes over the
    network: ``on_progress`` gets the fraction of ``duration`` done so far (None when the
    duration is unknown), and the run is stopped when ``cancelled()`` turns true. There is
    no time limit, because progress is visible. Returns True when FFmpeg succeeded."""
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        return False
    try:
        process = subprocess.Popen(
            [ffmpeg, "-nostdin", "-v", "error", "-y", "-progress", "pipe:1", *args],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            text=True, creationflags=_NO_WINDOW,
        )
    except OSError:
        return False

    def stop_when_cancelled() -> None:
        while process.poll() is None:
            if cancelled():
                process.kill()
                return
            try:
                process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass

    threading.Thread(target=stop_when_cancelled, daemon=True).start()
    on_progress(0.0 if duration else None)
    for line in process.stdout:
        key, _, value = line.strip().partition("=")
        # FFmpeg reports the position as "out_time_us" (microseconds) about twice a second.
        if key == "out_time_us" and duration and value.lstrip("-").isdigit():
            on_progress(max(0.0, min(1.0, int(value) / 1_000_000 / duration)))
    return process.wait() == 0


def percent_steps(report: Callable[[float | None], None]) -> Callable[[float | None], None]:
    """Wrap ``report`` so it is called once per whole percent, not for every FFmpeg report."""
    shown = [-2]

    def step(fraction: float | None) -> None:
        percent = -1 if fraction is None else int(fraction * 100)
        if percent != shown[0]:
            shown[0] = percent
            report(fraction)

    return step
