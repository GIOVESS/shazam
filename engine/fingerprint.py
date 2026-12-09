"""Landmark fingerprinting (Wang 2003 style).

Pipeline
    samples -> STFT spectrogram (dB) -> local-maximum peaks (the "constellation")
    -> anchor/target peak pairs -> 26-bit hashes (f1, f2, dt) stored with anchor time

Hash layout (int32):  f1:10 bits | f2:10 bits | dt:6 bits
"""
from __future__ import annotations

import numpy as np
from scipy.ndimage import maximum_filter
from scipy.signal import stft

SAMPLE_RATE = 11025
N_FFT = 1024
HOP = 512
FRAME_S = HOP / SAMPLE_RATE  # about 46 ms per frame

PEAK_NEIGHBORHOOD = (15, 9)   # (freq bins, frames) a peak must dominate
MIN_REL_DB = -25.0            # ignore peaks this far below the loudest bin
FREQ_MIN_BIN = 8              # skip DC and rumble
FREQ_MAX_BIN = 500            # about 5.4 kHz

FAN_OUT = 8                   # target peaks paired per anchor
DT_MIN, DT_MAX = 1, 63        # target zone in frames (up to about 2.9 s)
DF_MAX = 128                  # max frequency distance in bins


def spectrogram_db(x: np.ndarray) -> np.ndarray:
    """Magnitude spectrogram in dB, shape (freq_bins, frames)."""
    _, _, z = stft(
        x, fs=SAMPLE_RATE, window="hann", nperseg=N_FFT,
        noverlap=N_FFT - HOP, boundary=None, padded=False,
    )
    return 20.0 * np.log10(np.abs(z) + 1e-10)


def find_peaks(db: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return (freq_idx, time_idx) of constellation peaks sorted by time."""
    if db.size == 0 or db.shape[1] < 2:
        return np.empty(0, np.int64), np.empty(0, np.int64)
    if db.max() < -60.0:  # near silence
        return np.empty(0, np.int64), np.empty(0, np.int64)

    band = db[FREQ_MIN_BIN:FREQ_MAX_BIN]
    local_max = maximum_filter(band, size=PEAK_NEIGHBORHOOD, mode="constant", cval=-200.0)
    mask = (band == local_max) & (band > band.max() + MIN_REL_DB)
    f, t = np.nonzero(mask)
    f = f + FREQ_MIN_BIN
    order = np.lexsort((f, t))
    return f[order].astype(np.int64), t[order].astype(np.int64)


def pair_hashes(f: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Vectorised anchor/target pairing. Returns (hashes int32, anchor_times int32)."""
    n = len(t)
    if n < 2:
        return np.empty(0, np.int32), np.empty(0, np.int32)

    keys = []
    for k in range(1, min(FAN_OUT, n - 1) + 1):
        dt = t[k:] - t[:-k]
        f1, f2 = f[:-k], f[k:]
        ok = (dt >= DT_MIN) & (dt <= DT_MAX) & (np.abs(f2 - f1) <= DF_MAX)
        if not ok.any():
            continue
        h = (f1[ok] << 16) | (f2[ok] << 6) | dt[ok]
        keys.append((h << 32) | t[:-k][ok])
    if not keys:
        return np.empty(0, np.int32), np.empty(0, np.int32)

    uniq = np.unique(np.concatenate(keys))
    return (uniq >> 32).astype(np.int32), (uniq & 0xFFFFFFFF).astype(np.int32)


def fingerprint(samples: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Fingerprint mono samples at SAMPLE_RATE. Returns (hashes, anchor_times)."""
    db = spectrogram_db(samples.astype(np.float32, copy=False))
    f, t = find_peaks(db)
    return pair_hashes(f, t)
