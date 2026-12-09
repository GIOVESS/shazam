"""Fingerprint stores and match ranking.

A store answers one question: for the query hashes, how many votes does each
(song, time offset) pair receive? A real match shows up as a sharp spike at one
offset, because every matching hash agrees on `song_time - query_time`.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Protocol

import numpy as np

log = logging.getLogger(__name__)

MIN_VOTES = 15     # minimum aligned hash votes to accept a match
MIN_RATIO = 1.25   # best song must beat the runner-up by this factor
SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schema.sql"


class DuplicateSongError(Exception):
    pass


@dataclass(frozen=True)
class Song:
    id: int
    title: str
    artist: str
    duration_s: float
    fp_count: int


@dataclass(frozen=True)
class HistoryEntry:
    id: int
    title: str
    artist: str
    cover_url: Optional[str]
    spotify_url: Optional[str]
    source: str
    found_at: float  # unix seconds


@dataclass(frozen=True)
class Candidate:
    song_id: int
    delta: int   # song_frame - query_frame at the best alignment
    votes: int


class Store(Protocol):
    def add_song(self, title: str, artist: str, duration_s: float,
                 hashes: np.ndarray, times: np.ndarray) -> int: ...
    def match_rows(self, hashes: np.ndarray, times: np.ndarray) -> list: ...
    def get_song(self, song_id: int) -> Optional[Song]: ...
    def list_songs(self) -> list: ...
    def delete_song(self, song_id: int) -> None: ...
    def add_history(self, device: str, title: str, artist: str, cover_url: Optional[str],
                    spotify_url: Optional[str], source: str) -> None: ...
    def list_history(self, device: str, limit: int = 200) -> list: ...
    def delete_history(self, device: str, entry_id: int) -> None: ...


HISTORY_CAP = 500  # per device, oldest entries are dropped beyond this


# --------------------------------------------------------------------------
# Ranking (shared by all stores)
# --------------------------------------------------------------------------
def rank_candidates(rows: Iterable) -> list:
    """rows: (song_id, delta, count). Returns candidates, best first.

    Votes for neighbouring deltas are summed (+/- 1 frame) because the same
    alignment can straddle two frame boundaries.
    """
    per_song: dict = {}
    for sid, delta, cnt in rows:
        per_song.setdefault(int(sid), {})[int(delta)] = int(cnt)

    scored = []
    for sid, hist in per_song.items():
        best_delta, best = max(
            ((d, hist.get(d - 1, 0) + c + hist.get(d + 1, 0)) for d, c in hist.items()),
            key=lambda pair: pair[1],
        )
        scored.append(Candidate(sid, best_delta, best))
    scored.sort(key=lambda c: -c.votes)
    return scored


def accept(cands: list) -> Optional[Candidate]:
    """Apply confidence rules. None means no trustworthy match."""
    if not cands:
        return None
    best = cands[0]
    runner = cands[1].votes if len(cands) > 1 else 0
    if best.votes >= MIN_VOTES and best.votes >= MIN_RATIO * runner:
        return best
    return None


# --------------------------------------------------------------------------
# In-memory store (tests, demo mode without a database)
# --------------------------------------------------------------------------
class MemoryStore:
    def __init__(self) -> None:
        self._songs: dict = {}
        self._next_id = 1
        self._h = np.empty(0, np.int32)
        self._t = np.empty(0, np.int32)
        self._s = np.empty(0, np.int64)
        self._index = None  # lazily sorted view
        self._history: list = []   # (device, HistoryEntry)
        self._next_hid = 1

    def add_song(self, title, artist, duration_s, hashes, times) -> int:
        if any(s.title == title and s.artist == artist for s in self._songs.values()):
            raise DuplicateSongError(f"{artist} - {title} already exists")
        sid = self._next_id
        self._next_id += 1
        self._songs[sid] = Song(sid, title, artist, float(duration_s), int(len(hashes)))
        self._h = np.concatenate([self._h, hashes.astype(np.int32)])
        self._t = np.concatenate([self._t, times.astype(np.int32)])
        self._s = np.concatenate([self._s, np.full(len(hashes), sid, np.int64)])
        self._index = None
        return sid

    def _sorted(self):
        if self._index is None:
            order = np.argsort(self._h, kind="stable")
            self._index = (self._h[order], self._t[order], self._s[order])
        return self._index

    def match_rows(self, hashes, times) -> list:
        if not len(self._h) or not len(hashes):
            return []
        h, t, s = self._sorted()
        lo = np.searchsorted(h, hashes, "left")
        hi = np.searchsorted(h, hashes, "right")
        counts = hi - lo
        total = int(counts.sum())
        if total == 0:
            return []
        starts = np.repeat(lo, counts)
        within = np.arange(total) - np.repeat(np.cumsum(counts) - counts, counts)
        idx = starts + within
        delta = t[idx].astype(np.int64) - np.repeat(times.astype(np.int64), counts)
        song = s[idx]
        key = (song << 40) | (delta + (1 << 39))
        uniq, cnt = np.unique(key, return_counts=True)
        keep = cnt >= 3
        uniq, cnt = uniq[keep], cnt[keep]
        return [
            (int(k >> 40), int((k & ((1 << 40) - 1)) - (1 << 39)), int(c))
            for k, c in zip(uniq, cnt)
        ]

    def get_song(self, song_id):
        return self._songs.get(song_id)

    def list_songs(self):
        return sorted(self._songs.values(), key=lambda s: s.id)

    def delete_song(self, song_id) -> None:
        if song_id not in self._songs:
            return
        keep = self._s != song_id
        self._h, self._t, self._s = self._h[keep], self._t[keep], self._s[keep]
        del self._songs[song_id]
        self._index = None

    def add_history(self, device, title, artist, cover_url, spotify_url, source) -> None:
        import time

        entry = HistoryEntry(self._next_hid, title, artist, cover_url, spotify_url, source, time.time())
        self._next_hid += 1
        self._history.append((device, entry))

    def list_history(self, device, limit=200) -> list:
        rows = [e for d, e in self._history if d == device]
        return sorted(rows, key=lambda e: -e.id)[:limit]

    def delete_history(self, device, entry_id) -> None:
        self._history = [(d, e) for d, e in self._history if not (d == device and e.id == entry_id)]


# --------------------------------------------------------------------------
# PostgreSQL store (Supabase)
# --------------------------------------------------------------------------
class PostgresStore:
    """Works with any Postgres. On Supabase use the pooler connection string.

    prepare_threshold=None keeps it compatible with transaction-mode poolers.
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self):
        import psycopg

        return psycopg.connect(self._dsn, prepare_threshold=None, connect_timeout=10)

    def init(self) -> None:
        with self._connect() as conn:
            conn.execute(SCHEMA_PATH.read_text())

    def add_song(self, title, artist, duration_s, hashes, times) -> int:
        import psycopg

        try:
            with self._connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO shazam.songs (title, artist, duration_s, fp_count) "
                    "VALUES (%s, %s, %s, %s) RETURNING id",
                    (title, artist, float(duration_s), int(len(hashes))),
                )
                sid = cur.fetchone()[0]
                with cur.copy("COPY shazam.fingerprints (hash, song_id, t) FROM STDIN") as cp:
                    for h, t in zip(hashes.tolist(), times.tolist()):
                        cp.write_row((h, sid, t))
                return int(sid)
        except psycopg.errors.UniqueViolation as exc:
            raise DuplicateSongError(f"{artist} - {title} already exists") from exc

    def match_rows(self, hashes, times) -> list:
        if not len(hashes):
            return []
        sql = (
            "SELECT f.song_id, f.t - q.t AS delta, COUNT(*) AS votes "
            "FROM unnest(%s::int[], %s::int[]) AS q(hash, t) "
            "JOIN shazam.fingerprints f ON f.hash = q.hash "
            "GROUP BY f.song_id, delta HAVING COUNT(*) >= 3 "
            "ORDER BY votes DESC LIMIT 400"
        )
        with self._connect() as conn:
            return conn.execute(sql, (hashes.tolist(), times.tolist())).fetchall()

    def get_song(self, song_id):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, title, artist, duration_s, fp_count FROM shazam.songs WHERE id = %s",
                (song_id,),
            ).fetchone()
        return Song(*row) if row else None

    def list_songs(self):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, title, artist, duration_s, fp_count FROM shazam.songs ORDER BY id"
            ).fetchall()
        return [Song(*r) for r in rows]

    def delete_song(self, song_id) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM shazam.songs WHERE id = %s", (song_id,))

    def add_history(self, device, title, artist, cover_url, spotify_url, source) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO shazam.history (device, title, artist, cover_url, spotify_url, source) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (device, title, artist, cover_url, spotify_url, source),
            )
            conn.execute(
                "DELETE FROM shazam.history WHERE device = %s AND id NOT IN ("
                "SELECT id FROM shazam.history WHERE device = %s ORDER BY found_at DESC, id DESC LIMIT %s)",
                (device, device, HISTORY_CAP),
            )

    def list_history(self, device, limit=200) -> list:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, title, artist, cover_url, spotify_url, source, "
                "EXTRACT(EPOCH FROM found_at)::float8 FROM shazam.history "
                "WHERE device = %s ORDER BY found_at DESC, id DESC LIMIT %s",
                (device, limit),
            ).fetchall()
        return [HistoryEntry(*r) for r in rows]

    def delete_history(self, device, entry_id) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM shazam.history WHERE device = %s AND id = %s", (device, entry_id))
