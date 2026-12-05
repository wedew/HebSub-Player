"""Cut the audio that goes with one translation batch."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable

from ..binaries import find_tool
from ..media import run_ffmpeg

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
AUDIO_MIME = "audio/ogg"
MAX_CLIP_SECONDS = 600  # a batch spanning more than this (long silences) is sent without audio


def extract_clip(video_path: str, start_ms: int, end_ms: int) -> bytes | None:
    """Mono 16 kHz Opus of [start, end] from the video's first audio track, or None when
    it cannot be produced. Speech stays clear at this size (about 180 KB per minute), and
    Gemini downsamples audio to 16 kHz mono anyway."""
    ffmpeg = find_tool("ffmpeg")
    duration = (end_ms - start_ms) / 1000
    if not ffmpeg or duration <= 0 or duration > MAX_CLIP_SECONDS:
        return None
    try:
        result = subprocess.run(
            [ffmpeg, "-v", "error", "-ss", f"{start_ms / 1000:.3f}", "-t", f"{duration:.3f}",
             "-i", video_path, "-map", "0:a:0", "-vn", "-sn", "-ac", "1", "-ar", "16000",
             "-c:a", "libopus", "-b:a", "24k", "-f", "ogg", "pipe:1"],
            capture_output=True, creationflags=_NO_WINDOW, timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or len(result.stdout) < 1000:
        return None
    return result.stdout


def fetch_audio(url: str, target: Path, duration: float | None,
                on_progress: Callable[[float | None], None] = lambda fraction: None,
                cancelled: Callable[[], bool] = lambda: False) -> bool:
    """Save the first audio track of a video served over HTTP as a small local file (mono Opus).

    Reading a video over the network is slow, and the sync tools would each read all of it.
    Fetching the audio once makes them fast, and it is the one long step whose progress can
    be measured: ``on_progress`` gets the fraction done (None when the duration is unknown).
    Timings are unchanged, so the local file stands in for the video wherever only the
    audio matters. Returns False when the file could not be made."""
    done = run_ffmpeg(
        ["-i", url, "-map", "0:a:0", "-vn", "-sn", "-dn", "-ac", "1", "-ar", "48000",
         "-c:a", "libopus", "-b:a", "64k", "-f", "matroska", str(target)],
        duration, on_progress, cancelled)
    ok = done and target.is_file() and target.stat().st_size > 1000
    if not ok:
        target.unlink(missing_ok=True)
    return ok
