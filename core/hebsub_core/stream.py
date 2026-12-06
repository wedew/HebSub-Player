"""Convert a video while it is being streamed, for a TV that cannot play the file as it is.

The output is an MPEG transport stream written to a pipe, so nothing is stored on disk and
FFmpeg works only as fast as the TV reads. Such a stream cannot be seeked: to jump, the
client asks for a new stream that starts at another time. The stream's own clock starts at
zero, so the client adds the start time to know where it is in the video.
"""
from __future__ import annotations

import logging
import subprocess
import threading

from .binaries import find_tool
from .media import StreamInfo

log = logging.getLogger(__name__)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Video formats that go into a transport stream untouched and that TVs play.
COPY_VIDEO = {"h264", "hevc", "mpeg2video"}
# H.264 encoders, fastest first: graphics cards (NVIDIA, Intel, AMD), Windows' own, then software.
# The bundled FFmpeg is an LGPL build, so it has no x264.
_ENCODERS = ["h264_nvenc", "h264_qsv", "h264_amf", "h264_mf", "libopenh264"]
_working_encoder: str | None = None


class StreamError(RuntimeError):
    """A failure with a message that is fit to show to the user."""


def first_codec(streams: list[StreamInfo], kind: str) -> str | None:
    return next((s.codec for s in streams if s.type == kind), None)


def must_convert_video(streams: list[StreamInfo]) -> bool:
    return first_codec(streams, "video") not in COPY_VIDEO


def _input(source: str) -> list[str]:
    if source.lower().startswith("http://"):
        # The TV's file server drops a connection that stood still (the viewer paused).
        return ["-reconnect", "1", "-reconnect_on_network_error", "1", "-reconnect_delay_max", "10", "-i", source]
    return ["-i", source]


def keyframe_before(source: str, seconds: float) -> float:
    """The time of the last video keyframe at or before ``seconds``.

    A copied video stream can only start on a keyframe. Starting the stream exactly there
    keeps its clock exact, which the subtitle timing depends on."""
    ffprobe = find_tool("ffprobe")
    if seconds <= 0 or not ffprobe:
        return 0.0
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0", "-read_intervals", f"{seconds:.3f}%+#1",
             "-show_entries", "packet=pts_time", "-of", "csv=p=0", source],
            capture_output=True, text=True, creationflags=_NO_WINDOW, timeout=60,
        )
        found = float(result.stdout.split()[0].strip(","))
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        return max(0.0, seconds)
    return max(0.0, min(found, seconds))


def _command(ffmpeg: str, source: str, start: float, encoder: str | None) -> list[str]:
    if encoder:
        pixels = "yuv420p" if encoder.startswith("lib") else "nv12"
        video = ["-vf", f"scale=-2:'min(1080,ih)',format={pixels}", "-c:v", encoder,
                 "-b:v", "8M", "-maxrate", "10M", "-bufsize", "16M", "-g", "48"]
    else:
        video = ["-c:v", "copy"]
        # ``start`` is a keyframe (see keyframe_before). FFmpeg aims a little before the time
        # it is given when the video has B-frames, which would land on the keyframe before
        # this one; asking for slightly later makes the copy begin exactly at ``start``.
        start += 0.15 if start > 0 else 0
    seek = ["-ss", f"{start:.3f}"] if start > 0 else []
    return [ffmpeg, "-nostdin", "-v", "error", *seek, *_input(source),
            "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn", *video,
            # Stereo AAC is the one audio format every TV plays.
            "-c:a", "aac", "-ac", "2", "-b:a", "192k",
            # No start delay: the stream's clock begins at zero.
            "-muxdelay", "0", "-muxpreload", "0", "-f", "mpegts", "pipe:1"]


def _log_errors(process: subprocess.Popen) -> None:
    for line in process.stderr:
        text = line.decode("utf-8", "replace").strip()
        if text:
            log.warning("ffmpeg (stream): %s", text)


def _start(command: list[str]) -> tuple[subprocess.Popen, bytes]:
    """Run FFmpeg and wait for its first output. No output means it could not do the job."""
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               stdin=subprocess.DEVNULL, bufsize=0, creationflags=_NO_WINDOW)
    threading.Thread(target=_log_errors, args=(process,), daemon=True).start()
    first = process.stdout.read(65536)
    if not first:
        process.kill()
        process.wait()
    return process, first


def open_stream(source: str, start: float, convert_video: bool) -> tuple[subprocess.Popen, bytes]:
    """Start converting ``source`` from ``start`` seconds. Returns the FFmpeg process and the
    first bytes of its output; the caller reads the rest from ``process.stdout`` and must
    kill the process when the client goes away."""
    global _working_encoder
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        raise StreamError("The PC cannot convert the video: ffmpeg was not found")
    if not convert_video:
        candidates: list[str | None] = [None]
    elif _working_encoder:
        candidates = [_working_encoder]
    else:
        candidates = list(_ENCODERS)
    for encoder in candidates:
        try:
            process, first = _start(_command(ffmpeg, source, start, encoder))
        except OSError as exc:
            raise StreamError(f"The PC cannot convert the video: {exc}") from exc
        if first:
            if encoder:
                _working_encoder = encoder
            return process, first
    raise StreamError("The PC could not convert this video")


class ActiveStreams:
    """At most one conversion per job: a new one (after a seek) replaces the old one."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._processes: dict[str, subprocess.Popen] = {}

    def replace(self, job_id: str, process: subprocess.Popen) -> None:
        with self._lock:
            old = self._processes.get(job_id)
            self._processes[job_id] = process
        if old:
            old.kill()

    def stop(self, job_id: str, process: subprocess.Popen | None = None) -> None:
        """Stop the job's conversion; with ``process``, only if it is still that one."""
        with self._lock:
            current = self._processes.get(job_id)
            if current is not None and (process is None or current is process):
                del self._processes[job_id]
        target = process or current
        if target:
            target.kill()
