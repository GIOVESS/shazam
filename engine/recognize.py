"""Recognition: own fingerprint library first, ShazamIO as global-catalog fallback."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Optional

from . import fingerprint as fp
from .audio import load_mono
from .store import Store, accept, rank_candidates

log = logging.getLogger(__name__)


class RecognitionError(Exception):
    pass


@dataclass(frozen=True)
class Match:
    title: str
    artist: str
    source: str                 # "library" or "shazam"
    position_s: float           # song position at the END of the sample
    votes: Optional[int] = None
    cover_url: Optional[str] = None
    duration_s: Optional[float] = None  # known only for library songs


def recognize_local(store: Store, data: bytes) -> Optional[Match]:
    samples, duration = load_mono(data)
    hashes, times = fp.fingerprint(samples)
    log.info("query fingerprint: %d hashes from %.1fs", len(hashes), duration)

    best = accept(rank_candidates(store.match_rows(hashes, times)))
    if best is None:
        return None
    song = store.get_song(best.song_id)
    if song is None:
        return None
    # delta is in frames: song_frame - query_frame, so the sample starts at delta * FRAME_S
    return Match(
        title=song.title, artist=song.artist, source="library",
        position_s=best.delta * fp.FRAME_S + duration, votes=best.votes,
        duration_s=song.duration_s,
    )


def _to_wav(samples, sr: int) -> bytes:
    import io

    import numpy as np
    import soundfile as sf

    buf = io.BytesIO()
    sf.write(buf, np.clip(samples, -1.0, 1.0), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


async def _shazam(data: bytes) -> dict:
    from shazamio import Shazam

    return await Shazam().recognize(data)


SHAZAM_MAX_CLIP_S = 12.0  # Shazam signs a 12 s window; keep the clip inside it


def recognize_shazam(data: bytes) -> Optional[Match]:
    """Global catalog lookup.

    matchOffset is the song position at the START of the signed audio, so the song
    position at the end of the clip is offset + clip length. The clip must be at most
    one signing window, otherwise the offset would refer to an unknown slice of it.
    """
    samples, duration = load_mono(data)
    if duration > SHAZAM_MAX_CLIP_S:
        keep = int(SHAZAM_MAX_CLIP_S * fp.SAMPLE_RATE)
        samples, duration = samples[-keep:], SHAZAM_MAX_CLIP_S
        data = _to_wav(samples, fp.SAMPLE_RATE)
    try:
        result = asyncio.run(_shazam(data))
    except Exception as exc:
        log.exception("Shazam fallback failed")
        raise RecognitionError(f"Global catalog lookup failed: {exc}") from exc

    track = result.get("track")
    if not track:
        return None
    matches = result.get("matches") or []
    offset = float(matches[0].get("offset", 0.0)) if matches else 0.0
    return Match(
        title=track.get("title", "Unknown"), artist=track.get("subtitle", "Unknown"),
        source="shazam", position_s=offset + duration,
        cover_url=(track.get("images") or {}).get("coverart"),
    )


def recognize(store: Store, data: bytes, use_fallback: bool = True) -> Optional[Match]:
    """Library match if confident, otherwise the global catalog, otherwise None."""
    try:
        local = recognize_local(store, data)
    except Exception as exc:
        log.exception("Local recognition failed")
        raise RecognitionError(f"Could not process audio: {exc}") from exc
    if local is not None or not use_fallback:
        return local
    return recognize_shazam(data)
