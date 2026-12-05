"""Last resort: write English subtitles from the audio with faster-whisper."""
from __future__ import annotations

import logging
import subprocess
from typing import Callable

from ..binaries import find_tool
from ..config import Settings
from ..jobs import MatchType
from ..subs import Cue, compose_srt
from .base import FoundSubtitle, SearchRequest, SourceError

log = logging.getLogger(__name__)

MAX_CUE_SECONDS = 7.0
MAX_CUE_CHARS = 84  # two lines of 42
SAMPLE_RATE = 16000  # what Whisper models expect


def decode_audio(path: str):
    """The file's first audio track as mono 16 kHz samples, decoded by our own FFmpeg.
    faster-whisper's built-in decoder (PyAV) is avoided: its releases break against each other,
    and FFmpeg is already here and reads every format the player does."""
    import numpy as np

    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        raise SourceError("Transcription is unavailable: ffmpeg was not found")
    result = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-i", path, "-vn", "-map", "0:a:0", "-ac", "1",
         "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"],
        capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode != 0 or not result.stdout:
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["no audio"]
        raise SourceError(f"Could not read the audio track: {detail[0]}")
    return np.frombuffer(result.stdout, dtype=np.int16).astype(np.float32) / 32768.0


class WhisperSource:
    """Transcribes (English audio) or translates (other languages) into English cues.
    The model is downloaded on first use and runs on the GPU when one is usable."""

    name = "whisper"

    def __init__(self, get_settings: Callable[[], Settings]) -> None:
        self._get_settings = get_settings
        self._model = None
        self._model_name: str | None = None
        self._cpu_only = False  # set after the GPU turned out to be unusable

    def _load(self, name: str):
        if self._model is None or name != self._model_name:
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise SourceError("Transcription is unavailable: faster-whisper is not installed") from exc
            if self._cpu_only:
                self._model = WhisperModel(name, device="cpu", compute_type="int8")
            else:
                try:
                    self._model = WhisperModel(name, device="auto", compute_type="default")
                except Exception:
                    # Typically a GPU without the CUDA libraries installed: use the CPU.
                    log.warning("Whisper could not use the default device; falling back to CPU", exc_info=True)
                    self._model = WhisperModel(name, device="cpu", compute_type="int8")
            self._model_name = name
        return self._model

    def _transcribe(self, model_name: str, audio, request: SearchRequest):
        model = self._load(model_name)
        segments, info = model.transcribe(audio, vad_filter=True, word_timestamps=True)
        if info.language != "en":
            # Whisper can translate any spoken language straight into English.
            segments, info = model.transcribe(audio, task="translate", language=info.language,
                                              vad_filter=True, word_timestamps=True)
        total = info.duration or request.duration or 0
        cues: list[Cue] = []
        for segment in segments:  # lazy: the work happens while iterating
            cues.extend(_segment_to_cues(segment))
            if total:
                request.progress("Transcribing audio", min(1.0, segment.end / total))
        return cues, info

    def find(self, request: SearchRequest, lang: str) -> FoundSubtitle | None:
        settings = self._get_settings()
        if lang != "en" or not request.path or not settings.whisper_enabled:
            return None
        remote = request.path.lower().startswith("http://")
        request.progress("Reading the audio over the network" if remote else "Preparing transcription", None)
        try:
            audio = decode_audio(request.path)
            try:
                cues, info = self._transcribe(settings.whisper_model, audio, request)
            except Exception:
                if self._cpu_only or self._model is None or self._model.model.device == "cpu":
                    raise
                # A GPU that loads the model can still fail on the first real work, typically
                # because the CUDA libraries are not installed. Do it again on the CPU.
                log.warning("Whisper failed on the GPU; trying again on the CPU", exc_info=True)
                self._cpu_only, self._model = True, None
                cues, info = self._transcribe(settings.whisper_model, audio, request)
        except SourceError:
            raise
        except Exception as exc:
            log.exception("Transcription failed")
            raise SourceError(f"Transcription failed: {exc}") from exc
        if not cues:
            return None
        # Whisper timings come from this file's audio, so no sync is needed.
        return FoundSubtitle("en", compose_srt(cues), MatchType.transcribed, needs_sync=False,
                             detail=f"faster-whisper {settings.whisper_model}, spoken language {info.language}")


def _segment_to_cues(segment) -> list[Cue]:
    """One Whisper segment becomes one cue, or several when it is too long to read."""
    words = segment.words or []
    text = segment.text.strip()
    too_long = (segment.end - segment.start) > MAX_CUE_SECONDS or len(text) > MAX_CUE_CHARS
    if not words or not too_long:
        return [Cue(int(segment.start * 1000), int(segment.end * 1000), text)] if text else []
    cues, current = [], []
    for word in words:
        current.append(word)
        joined = "".join(w.word for w in current).strip()
        if len(joined) >= MAX_CUE_CHARS * 0.7 or word.end - current[0].start >= MAX_CUE_SECONDS * 0.7:
            cues.append(Cue(int(current[0].start * 1000), int(word.end * 1000), joined))
            current = []
    if current:
        joined = "".join(w.word for w in current).strip()
        if joined:
            cues.append(Cue(int(current[0].start * 1000), int(current[-1].end * 1000), joined))
    return cues
