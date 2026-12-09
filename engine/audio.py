"""Audio decoding and resampling to the fingerprint format (mono, 11025 Hz)."""
from __future__ import annotations

import io
import logging
from math import gcd

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

log = logging.getLogger(__name__)

TARGET_SR = 11025


class AudioDecodeError(Exception):
    pass


def _decode_ffmpeg(data: bytes) -> tuple[np.ndarray, int]:
    """Fallback for formats libsndfile cannot read (m4a, aac, some mp3)."""
    try:
        from pydub import AudioSegment

        seg = AudioSegment.from_file(io.BytesIO(data))
    except Exception as exc:
        raise AudioDecodeError(f"Unsupported or corrupt audio: {exc}") from exc
    scale = float(1 << (8 * seg.sample_width - 1))
    arr = np.asarray(seg.get_array_of_samples(), dtype=np.float32)
    return arr.reshape(-1, seg.channels) / scale, seg.frame_rate


def resample(x: np.ndarray, sr: int, target: int = TARGET_SR) -> np.ndarray:
    if sr == target:
        return x
    g = gcd(int(sr), int(target))
    return resample_poly(x, target // g, sr // g).astype(np.float32)


def load_mono(data: bytes, target_sr: int = TARGET_SR) -> tuple[np.ndarray, float]:
    """Decode bytes to mono float32 at target_sr. Returns (samples, duration_s)."""
    try:
        x, sr = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    except Exception:
        log.info("libsndfile could not read the input, trying ffmpeg")
        x, sr = _decode_ffmpeg(data)
    mono = x.mean(axis=1)
    if mono.size == 0:
        raise AudioDecodeError("Audio is empty")
    return resample(mono, sr, target_sr), mono.size / float(sr)
