"""Synced lyrics from LRCLIB (https://lrclib.net)."""
from __future__ import annotations

import bisect
import logging
import re
import time
from dataclasses import dataclass
from typing import Optional

import requests

log = logging.getLogger(__name__)

LRCLIB_SEARCH_URL = "https://lrclib.net/api/search"
HTTP_TIMEOUT_S = 8
LRC_TS = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")


@dataclass(frozen=True)
class Lyrics:
    synced: tuple  # ((seconds, text), ...) sorted by time
    plain: Optional[str]


def parse_lrc(lrc: str) -> tuple:
    """Parse LRC text into sorted (seconds, line) pairs. Supports multi-stamp lines."""
    out = []
    for raw in lrc.splitlines():
        stamps = list(LRC_TS.finditer(raw))
        if not stamps:
            continue
        text = LRC_TS.sub("", raw).strip()
        for m in stamps:
            mins, secs, frac = int(m.group(1)), int(m.group(2)), m.group(3)
            out.append((mins * 60 + secs + (float(f"0.{frac}") if frac else 0.0), text))
    out.sort(key=lambda item: item[0])
    return tuple(out)


def _search(params: dict) -> list:
    resp = requests.get(
        LRCLIB_SEARCH_URL, params=params, timeout=HTTP_TIMEOUT_S,
        headers={"User-Agent": "shazam-streamlit/1.0"},
    )
    resp.raise_for_status()
    data = resp.json()
    return data if isinstance(data, list) else []


def fetch_lyrics(artist: str, title: str) -> Optional[Lyrics]:
    """Prefer synced lyrics, fall back to plain text, else None."""
    plain_fallback = None
    for params in ({"track_name": title, "artist_name": artist},
                   {"q": f"{artist} {title}"}, {"q": title}):
        try:
            hits = _search(params)
        except (requests.RequestException, ValueError):
            log.exception("LRCLIB lookup failed for %s", params)
            continue
        for hit in hits:
            if hit.get("syncedLyrics"):
                parsed = parse_lrc(hit["syncedLyrics"])
                if parsed:
                    return Lyrics(parsed, hit.get("plainLyrics"))
            if not plain_fallback and hit.get("plainLyrics"):
                plain_fallback = hit["plainLyrics"]
    return Lyrics(tuple(), plain_fallback) if plain_fallback else None


def position_s(anchor_mono: float, anchor_pos: float, nudge_s: float = 0.0) -> float:
    """Song position from a monotonic anchor, so it never drifts across reruns."""
    return anchor_pos + (time.monotonic() - anchor_mono) + nudge_s


def current_index(times: list, position: float) -> int:
    return bisect.bisect_right(times, position) - 1
