"""Synced lyrics from LRCLIB (https://lrclib.net)."""
from __future__ import annotations

import bisect
import logging
import re
from dataclasses import dataclass
from typing import Optional

import requests

log = logging.getLogger(__name__)

LRCLIB_SEARCH_URL = "https://lrclib.net/api/search"
HTTP_TIMEOUT_S = 8
LRC_TS = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_NORM = re.compile(r"[^a-z0-9]+")
_FEAT = re.compile(r"\s*[\(\[]\s*(feat|ft|with)\b.*?[\)\]]", re.IGNORECASE)


@dataclass(frozen=True)
class Lyrics:
    synced: tuple  # ((seconds, text), ...) sorted by time
    plain: Optional[str]
    duration_s: Optional[float] = None  # duration of the LRCLIB recording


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


def _norm(s: str) -> str:
    return _NORM.sub(" ", _FEAT.sub("", s or "").lower()).strip()


def rank_hits(hits: list, title: str, artist: str, duration_hint: Optional[float]) -> list:
    """Order LRCLIB hits so the best recording version comes first.

    Synced lyrics are timed against one specific recording (album cut, radio edit,
    live, remix). Using a different version shifts every line, so we prefer an exact
    title and artist match, then the closest duration to the song we identified.
    """
    t_norm, a_norm = _norm(title), _norm(artist)

    def score(hit: dict) -> tuple:
        has_sync = bool(hit.get("syncedLyrics"))
        title_ok = _norm(hit.get("trackName", "")) == t_norm
        artist_ok = a_norm and (a_norm in _norm(hit.get("artistName", "")) or _norm(hit.get("artistName", "")) in a_norm)
        dur = hit.get("duration")
        dur_gap = abs(float(dur) - duration_hint) if (duration_hint and dur) else 9999.0
        instrumental = bool(hit.get("instrumental"))
        return (not has_sync, instrumental, not title_ok, not artist_ok, round(dur_gap))

    return sorted(hits, key=score)


def _search(params: dict) -> list:
    resp = requests.get(
        LRCLIB_SEARCH_URL, params=params, timeout=HTTP_TIMEOUT_S,
        headers={"User-Agent": "shazam-streamlit/1.0"},
    )
    resp.raise_for_status()
    data = resp.json()
    return data if isinstance(data, list) else []


def fetch_lyrics(artist: str, title: str, duration_hint: Optional[float] = None) -> Optional[Lyrics]:
    """Best synced lyrics for the song, else plain text, else None."""
    clean_title = _FEAT.sub("", title).strip() or title
    plain_fallback = None
    for params in ({"track_name": clean_title, "artist_name": artist},
                   {"q": f"{artist} {clean_title}"}, {"q": clean_title}):
        try:
            hits = _search(params)
        except (requests.RequestException, ValueError):
            log.exception("LRCLIB lookup failed for %s", params)
            continue
        for hit in rank_hits(hits, clean_title, artist, duration_hint):
            if hit.get("syncedLyrics"):
                parsed = parse_lrc(hit["syncedLyrics"])
                if parsed:
                    return Lyrics(parsed, hit.get("plainLyrics"), hit.get("duration"))
            if not plain_fallback and hit.get("plainLyrics"):
                plain_fallback = hit["plainLyrics"]
    return Lyrics(tuple(), plain_fallback) if plain_fallback else None


def current_index(times: list, position: float) -> int:
    return bisect.bisect_right(times, position) - 1
