"""Shazam clone: own fingerprint engine + Shazam fallback + synced lyrics.

Run locally:  streamlit run app.py
Secrets (.streamlit/secrets.toml or Streamlit Cloud settings):
    DATABASE_URL    = "postgresql://..."   # Supabase pooler URI; omit for in-memory demo mode
    ADMIN_PASSWORD  = "..."                # optional, protects the Library tab
"""
from __future__ import annotations

import base64
import hmac
import logging
import os
import re
from pathlib import Path
from typing import Optional

import streamlit as st

from engine import fingerprint as fp
from engine.audio import AudioDecodeError, load_mono
from components.listener import listener
from engine.lyrics import fetch_lyrics
from engine.recognize import Match, RecognitionError, recognize
from engine.store import DuplicateSongError, MemoryStore, PostgresStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("shazam_app")

LISTEN_SECONDS = 8
AUDIO_TYPES = ["mp3", "wav", "flac", "ogg", "m4a"]


# --------------------------------------------------------------------------
# Config and resources
# --------------------------------------------------------------------------
def secret(name: str) -> Optional[str]:
    try:
        value = st.secrets.get(name)
    except Exception:  # no secrets file present
        value = None
    return value or os.environ.get(name)


@st.cache_resource(show_spinner="Connecting to database...")
def get_store():
    dsn = secret("DATABASE_URL")
    if not dsn:
        return MemoryStore(), "in-memory demo (no DATABASE_URL set, songs are lost on restart)"
    try:
        store = PostgresStore(dsn)
        store.init()
        return store, "Supabase Postgres"
    except Exception:
        log.exception("Database connection failed")
        return MemoryStore(), "in-memory demo (database connection failed, check DATABASE_URL)"


@st.cache_data(ttl=3600, show_spinner=False)
def cached_lyrics(artist: str, title: str, duration_hint=None):
    return fetch_lyrics(artist, title, duration_hint)


def inject_css() -> None:
    """Immersive dark shell: hide Streamlit chrome, pill tabs, midnight-teal background."""
    st.markdown(
        """<style>
        #MainMenu, footer, header[data-testid="stHeader"] { visibility: hidden; height: 0; }
        .stApp { background: #020d12; }
        .block-container { padding: 0.5rem 0.75rem 2rem; max-width: 540px; }
        .stTabs [role="tablist"] { gap: 8px; justify-content: center; border-bottom: 0 !important; }
        .stTabs button[role="tab"] { height: 40px; padding: 0 18px; border-radius: 20px; background: #072630; color: #8fb0b6; }
        .stTabs button[role="tab"][aria-selected="true"] { background: #f5b942; color: #1b1200; font-weight: 700; }
        .stTabs button[role="tab"][aria-selected="true"] p { color: #1b1200; }
        .stTabs [data-baseweb="tab-highlight"], .stTabs [data-baseweb="tab-border"] { display: none !important; }
        h1 { text-align: center; }
        iframe { border: 0; border-radius: 20px; }
        </style>""",
        unsafe_allow_html=True,
    )


# --------------------------------------------------------------------------
# Listen tab
# --------------------------------------------------------------------------
def process_recording(store, value: dict, use_fallback: bool) -> dict:
    """Turn a browser recording into the payload the listener component renders."""
    rid = value["id"]
    try:
        data = base64.b64decode(value["wav_b64"])
        match: Optional[Match] = recognize(store, data, use_fallback)
    except (RecognitionError, AudioDecodeError) as exc:
        return {"id": rid, "status": "error", "message": str(exc)}
    except Exception as exc:
        log.exception("Recording processing failed")
        return {"id": rid, "status": "error", "message": f"Unexpected error: {exc}"}

    if match is None:
        return {"id": rid, "status": "nomatch"}

    lyrics = cached_lyrics(match.artist, match.title, match.duration_s)
    log.info("Matched %s - %s via %s", match.artist, match.title, match.source)
    return {
        "id": rid,
        "status": "match",
        "title": match.title,
        "artist": match.artist,
        "source": match.source,
        "votes": match.votes,
        "cover_url": match.cover_url,
        # song position at the END of the clip; the browser adds elapsed time itself
        "position_s": match.position_s,
        "lyrics": None if lyrics is None else {
            "synced": [[t, text] for t, text in lyrics.synced],
            "plain": lyrics.plain,
        },
    }


def listen_tab(store, use_fallback: bool) -> None:
    result = st.session_state.get("listener_result")
    value = listener(result=result, listen_seconds=LISTEN_SECONDS, key="listener")
    if value and value.get("id") != st.session_state.get("last_recording_id"):
        st.session_state["last_recording_id"] = value["id"]
        st.session_state["listener_result"] = process_recording(store, value, use_fallback)
        st.rerun()


# --------------------------------------------------------------------------
# Library tab
# --------------------------------------------------------------------------
def parse_name(filename: str) -> tuple[str, str]:
    """'Artist - Title.mp3' -> (artist, title). Falls back to 'Unknown'."""
    stem = re.sub(r"\s+", " ", Path(filename).stem.replace("_", " ")).strip()
    if " - " in stem:
        artist, title = stem.split(" - ", 1)
        return artist.strip(), title.strip()
    return "Unknown", stem


def ingest(store, files) -> None:
    bar = st.progress(0.0)
    for i, f in enumerate(files, start=1):
        artist, title = parse_name(f.name)
        try:
            samples, duration = load_mono(f.getvalue())
            hashes, times = fp.fingerprint(samples)
            if len(hashes) < 50:
                st.warning(f"{f.name}: too little audio content to fingerprint")
            else:
                store.add_song(title, artist, duration, hashes, times)
                st.success(f"Added {artist} - {title} ({len(hashes):,} hashes)")
        except DuplicateSongError:
            st.info(f"{artist} - {title} is already in the library")
        except AudioDecodeError as exc:
            st.error(f"{f.name}: {exc}")
        except Exception as exc:
            log.exception("Ingest failed for %s", f.name)
            st.error(f"{f.name}: {exc}")
        bar.progress(i / len(files))


def library_tab(store) -> None:
    admin_pw = secret("ADMIN_PASSWORD")
    unlocked = True
    if admin_pw:
        entered = st.text_input("Admin password", type="password")
        unlocked = hmac.compare_digest(entered.encode(), admin_pw.encode())
        if entered and not unlocked:
            st.error("Wrong password")

    if unlocked:
        st.caption("Name files as 'Artist - Title.mp3'. Only upload music you have the rights to. "
                   "Only fingerprints are stored, never the audio.")
        files = st.file_uploader("Add songs", type=AUDIO_TYPES, accept_multiple_files=True)
        if files and st.button("Fingerprint and add", type="primary"):
            ingest(store, files)

    songs = store.list_songs()
    if not songs:
        st.info("The library is empty. Songs you add are recognized by the engine itself.")
        return
    st.dataframe(
        [{"id": s.id, "artist": s.artist, "title": s.title,
          "minutes": round(s.duration_s / 60, 1), "hashes": s.fp_count} for s in songs],
        hide_index=True, use_container_width=True,
    )
    if unlocked:
        labels = {f"{s.artist} - {s.title}": s.id for s in songs}
        pick = st.selectbox("Remove a song", ["(none)"] + list(labels))
        if pick != "(none)" and st.button("Delete"):
            store.delete_song(labels[pick])
            st.rerun()


# --------------------------------------------------------------------------
# About tab
# --------------------------------------------------------------------------
def about_tab(store, backend: str) -> None:
    songs = store.list_songs()
    c1, c2, c3 = st.columns(3)
    c1.metric("Songs", len(songs))
    c2.metric("Hashes", f"{sum(s.fp_count for s in songs):,}")
    c3.metric("Frame", f"{fp.FRAME_S * 1000:.0f} ms")
    st.caption(f"Storage: {backend}")
    st.markdown(
        """
**How recognition works**

1. The clip is resampled to 11.025 kHz mono and turned into a spectrogram with an FFT.
2. Only the loudest local peaks are kept, a sparse constellation of (frequency, time) points.
3. Each peak is paired with the next few peaks, and every pair becomes a hash of
   (frequency 1, frequency 2, time gap).
4. The hashes are looked up in the database. Each hit votes for an offset, the time difference
   between the song and the clip. A true match piles its votes onto one offset.
5. If nothing in your library matches, the clip goes to the Shazam global catalog.
6. Lyrics come from LRCLIB. The lyric clock runs in your browser, anchored to the moment recording stopped, so server delay never shifts the lines.
"""
    )


# --------------------------------------------------------------------------
def main() -> None:
    st.set_page_config(page_title="Listen", page_icon="🎵", layout="centered")
    inject_css()
    store, backend = get_store()

    with st.sidebar:
        use_fallback = st.toggle("Shazam fallback for songs not in my library", value=True)
        st.caption(f"Storage: {backend}")
        if backend.startswith("in-memory") and secret("DATABASE_URL") and st.button("Retry database"):
            get_store.clear()
            st.rerun()

    listen, library, about = st.tabs(["Listen", "Library", "How it works"])
    with listen:
        listen_tab(store, use_fallback)
    with library:
        library_tab(store)
    with about:
        about_tab(store, backend)


main()
