"""Locate the external command-line tools (ffmpeg, ffprobe, later alass)."""
from __future__ import annotations

import os
import shutil
from pathlib import Path


def _candidate_dirs() -> list[Path]:
    dirs: list[Path] = []
    override = os.environ.get("HEBSUB_FFMPEG_DIR")
    if override:
        dirs.append(Path(override))
    # Development checkout: <repo>/vendor/ffmpeg/bin, filled by scripts/fetch_binaries.ps1.
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "vendor" / "ffmpeg" / "bin"
        if candidate.is_dir():
            dirs.append(candidate)
            break
    return dirs


def find_tool(name: str) -> str | None:
    """Return the full path of ``name`` (e.g. "ffprobe"), or None if it is not installed."""
    exe = f"{name}.exe" if os.name == "nt" else name
    for directory in _candidate_dirs():
        path = directory / exe
        if path.is_file():
            return str(path)
    return shutil.which(name)
