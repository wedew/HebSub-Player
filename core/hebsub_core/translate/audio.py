"""Cut the audio that goes with one translation batch."""
from __future__ import annotations

import subprocess

from ..binaries import find_tool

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
