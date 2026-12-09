"""Recognition: own fingerprint library first, ShazamIO as global-catalog fallback."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional
from urllib.parse import quote

import requests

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
    shazam_url: Optional[str] = None
    spotify_url: Optional[str] = None
    apple_music_url: Optional[str] = None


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
        duration_s=song.duration_s, cover_url=itunes_cover(song.title, song.artist),
    )


def _to_wav(samples, sr: int) -> bytes:
    import io

    import numpy as np
    import soundfile as sf

    buf = io.BytesIO()
    sf.write(buf, np.clip(samples, -1.0, 1.0), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


SHAZAM_MAX_CLIP_S = 12.0  # Shazam signs a 12 s window; keep the clip inside it
SHAZAM_ATTEMPTS = 2
SHAZAM_TIMEOUT_S = 20.0


def _get(obj, *path, default=None):
    """Read a path from a pydantic model or a plain dict, whichever the library returns."""
    cur = obj
    for key in path:
        if cur is None:
            return default
        if isinstance(cur, dict):
            cur = cur.get(key)
        elif isinstance(cur, (list, tuple)):
            cur = cur[key] if isinstance(key, int) and -len(cur) <= key < len(cur) else None
        else:
            cur = getattr(cur, key, None)
    return default if cur is None else cur


async def _shazam(data: bytes):
    """One lookup with a hard timeout and a small bounded retry (the library default is 20)."""
    from shazamio import Shazam

    last: Optional[Exception] = None
    for attempt in range(1, SHAZAM_ATTEMPTS + 1):
        try:
            return await asyncio.wait_for(Shazam().recognize(data), SHAZAM_TIMEOUT_S)
        except Exception as exc:  # network, timeout, response schema
            last = exc
            log.warning("Shazam attempt %d/%d failed: %s", attempt, SHAZAM_ATTEMPTS, exc)
            await asyncio.sleep(0.6 * attempt)
    assert last is not None
    raise last


def _spotify_url(track) -> Optional[str]:
    query = _get(track, "spotify_uri_query")
    if query:
        return "https://open.spotify.com/search/" + quote(str(query))
    for provider in _get(track, "providers", default=[]) or []:
        if str(_get(provider, "type", default="")).upper() == "SPOTIFY":
            uri = _get(provider, "actions", 0, "uri")
            if uri and "spotify:search:" in uri:
                return "https://open.spotify.com/search/" + quote(uri.split("spotify:search:")[1])
    return None


def parse_shazam(result, duration: float) -> Optional[Match]:
    """Normalise a ShazamIO result (pydantic ResponseTrack or legacy dict) into a Match."""
    track = _get(result, "track")
    if not track:
        return None
    offset = _get(result, "matches", 0, "offset", default=0.0)
    cover = _get(track, "photo_url") or _get(track, "images", "coverarthq") or _get(track, "images", "coverart")
    return Match(
        title=str(_get(track, "title", default="Unknown")),
        artist=str(_get(track, "subtitle", default="Unknown")),
        source="shazam",
        position_s=max(0.0, float(offset)) + duration,
        cover_url=cover,
        shazam_url=_get(track, "shazam_url"),
        spotify_url=_spotify_url(track),
        apple_music_url=_get(track, "apple_music_url"),
    )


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
    return parse_shazam(result, duration)


@lru_cache(maxsize=512)
def itunes_cover(title: str, artist: str) -> Optional[str]:
    """Best-effort cover art for songs that only exist in the private library."""
    try:
        resp = requests.get(
            "https://itunes.apple.com/search",
            params={"term": f"{artist} {title}", "entity": "song", "limit": 1},
            timeout=4,
        )
        resp.raise_for_status()
        hits = resp.json().get("results") or []
        art = hits[0].get("artworkUrl100") if hits else None
        return art.replace("100x100", "600x600") if art else None
    except Exception as exc:
        log.info("iTunes cover lookup failed: %s", exc)
        return None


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
