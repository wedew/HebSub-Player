"""Audio decoding for transcription (the speech model itself is not run in tests)."""
from __future__ import annotations

import numpy as np

from hebsub_core.providers.whisper import SAMPLE_RATE, decode_audio


def test_decode_audio_gives_mono_16k_samples(sample_video):
    audio = decode_audio(str(sample_video))
    assert audio.dtype == np.float32 and audio.ndim == 1
    assert abs(len(audio) / SAMPLE_RATE - 5.0) < 0.3
    assert 0.01 < float(np.abs(audio).max()) <= 1.0  # the tone is there and in range
