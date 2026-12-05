"""Align a subtitle to a video's audio: ffsubsync first, alass as the fallback."""
from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

from ..binaries import find_tool
from ..subs import parse_srt

log = logging.getLogger(__name__)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

MAX_OFFSET_SECONDS = 60
MAX_SPLITS = 8  # separate shifts alass may apply (advert breaks, recaps) before it looks wrong
# Speed corrections between the common frame rates (23.976, 24, 25); anything else is suspect.
_KNOWN_SCALES = (1.0, 25 / 23.976, 23.976 / 25, 25 / 24, 24 / 25, 24 / 23.976, 23.976 / 24)


@dataclass
class SyncResult:
    ok: bool
    method: str
    offset_seconds: float | None = None
    detail: str = ""


class Syncer(Protocol):
    name: str

    def sync(self, video: Path | str, subtitle_in: Path, subtitle_out: Path) -> SyncResult: ...


def _output_is_usable(subtitle_in: Path, subtitle_out: Path) -> bool:
    """The synced file must exist and still hold (nearly) all the cues."""
    try:
        before = len(parse_srt(subtitle_in.read_text(encoding="utf-8")))
        after = len(parse_srt(subtitle_out.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return False
    return after > 0 and after >= before * 0.9


def alignment_is_plausible(subtitle_in: Path, subtitle_out: Path) -> tuple[bool, str]:
    """Judge an alignment by how far each cue was moved.

    A subtitle that belongs to this video needs one of two corrections: a constant
    shift, perhaps with a few jumps where an advert break was cut, or a steady drift
    from a frame-rate conversion. Anything else (hundreds of different shifts, or a
    drift at an unknown rate) means the aligner was fitting a subtitle to audio it
    was not written for, such as another episode.
    """
    try:
        before = parse_srt(subtitle_in.read_text(encoding="utf-8"))
        after = parse_srt(subtitle_out.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False, "no output"
    if len(before) != len(after) or len(before) < 2:
        return (len(before) == len(after) and bool(before)), "cue count changed"
    shifts = [(b.start - a.start) / 1000 for a, b in zip(before, after)]
    if abs(shifts[0]) > MAX_OFFSET_SECONDS * 2:
        return False, f"first line moved by {shifts[0]:+.0f} s"

    jumps = sum(1 for prev, cur in zip(shifts, shifts[1:]) if abs(cur - prev) > 0.3)
    if jumps <= MAX_SPLITS:
        return True, f"{jumps + 1} block(s), first shift {shifts[0]:+.1f} s"

    # Many small changes: acceptable only as a steady drift at a known frame-rate ratio.
    span = (before[-1].start - before[0].start) / 1000
    scale = 1 + (shifts[-1] - shifts[0]) / span if span > 0 else 0.0
    if not any(abs(scale - known) < 0.003 for known in _KNOWN_SCALES):
        return False, f"{jumps + 1} different shifts with speed factor {scale:.3f}"
    worst = max(abs(shift - (shifts[0] + (a.start - before[0].start) / 1000 * (scale - 1)))
                for shift, a in zip(shifts, before))
    if worst > 5:
        return False, f"lines stray up to {worst:.0f} s from a steady drift"
    return True, f"steady drift, speed x{scale:.3f}"


class FfsubsyncSyncer:
    name = "ffsubsync"

    def sync(self, video: Path | str, subtitle_in: Path, subtitle_out: Path) -> SyncResult:
        try:
            from ffsubsync.ffsubsync import make_parser, run
        except ImportError as exc:
            return SyncResult(False, self.name, detail=f"ffsubsync is not installed ({exc})")
        ffmpeg = find_tool("ffmpeg")
        if not ffmpeg:
            return SyncResult(False, self.name, detail="ffmpeg was not found")
        args = make_parser().parse_args([
            str(video), "-i", str(subtitle_in), "-o", str(subtitle_out),
            "--ffmpeg-path", str(Path(ffmpeg).parent),
            "--max-offset-seconds", str(MAX_OFFSET_SECONDS),
        ])
        try:
            result = run(args)
        except SystemExit as exc:
            return SyncResult(False, self.name, detail=f"ffsubsync stopped (code {exc.code})")
        except Exception as exc:
            log.exception("ffsubsync failed")
            return SyncResult(False, self.name, detail=str(exc))

        offset = result.get("offset_seconds")
        scale = result.get("framerate_scale_factor") or 1.0
        if result.get("retval") != 0 or not result.get("sync_was_successful"):
            return SyncResult(False, self.name, offset, "ffsubsync reported failure")
        # "Looks wrong" checks: an offset pinned at the search limit, or an odd speed change,
        # means ffsubsync found no real match and only its best bad guess.
        if offset is None or abs(offset) >= MAX_OFFSET_SECONDS - 1:
            return SyncResult(False, self.name, offset, "offset is at the search limit")
        if not any(abs(scale - known) < 0.002 for known in _KNOWN_SCALES):
            return SyncResult(False, self.name, offset, f"implausible speed factor {scale:.4f}")
        if not _output_is_usable(subtitle_in, subtitle_out):
            return SyncResult(False, self.name, offset, "output lost cues")
        return SyncResult(True, self.name, offset, f"offset {offset:+.2f} s, speed x{scale:.3f}")


def find_alass() -> str | None:
    override = os.environ.get("HEBSUB_ALASS")
    if override and Path(override).is_file():
        return override
    for parent in Path(__file__).resolve().parents:
        for name in ("alass-cli.exe", "alass.exe"):
            for sub in ("", "bin"):
                candidate = parent / "vendor" / "alass" / sub / name
                if candidate.is_file():
                    return str(candidate)
    import shutil

    return shutil.which("alass-cli") or shutil.which("alass")


class AlassSyncer:
    """alass is GPL-3.0; it is only ever run as a separate program."""

    name = "alass"

    def sync(self, video: Path | str, subtitle_in: Path, subtitle_out: Path) -> SyncResult:
        exe = find_alass()
        if not exe:
            return SyncResult(False, self.name, detail="alass was not found")
        env = dict(os.environ)
        for tool, variable in (("ffmpeg", "ALASS_FFMPEG_PATH"), ("ffprobe", "ALASS_FFPROBE_PATH")):
            path = find_tool(tool)
            if path:
                env[variable] = path
        try:
            result = subprocess.run(
                [exe, str(video), str(subtitle_in), str(subtitle_out)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                env=env, creationflags=_NO_WINDOW, timeout=1800,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return SyncResult(False, self.name, detail=str(exc))
        if result.returncode != 0:
            last = (result.stderr or result.stdout).strip().splitlines()[-1:] or [""]
            return SyncResult(False, self.name, detail=f"alass failed: {last[0]}")
        if not _output_is_usable(subtitle_in, subtitle_out):
            return SyncResult(False, self.name, detail="output lost cues")
        plausible, why = alignment_is_plausible(subtitle_in, subtitle_out)
        if not plausible:
            return SyncResult(False, self.name, detail=f"alignment looks wrong ({why})")
        return SyncResult(True, self.name, detail=f"aligned by alass: {why}")


def sync_with_fallback(syncers: Sequence[Syncer], video: Path | str, subtitle_in: Path,
                       subtitle_out: Path) -> tuple[SyncResult | None, list[SyncResult]]:
    """Run the syncers in order until one succeeds. Returns (winner or None, all attempts)."""
    attempts: list[SyncResult] = []
    for syncer in syncers:
        subtitle_out.unlink(missing_ok=True)
        try:
            result = syncer.sync(video, subtitle_in, subtitle_out)
        except Exception as exc:
            log.exception("Syncer %s crashed", syncer.name)
            result = SyncResult(False, syncer.name, detail=str(exc))
        attempts.append(result)
        if result.ok:
            return result, attempts
    subtitle_out.unlink(missing_ok=True)
    return None, attempts
