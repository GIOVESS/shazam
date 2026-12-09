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
from engine.recognize import Match, RecognitionError, itunes_cover, recognize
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
    """Immersive dark shell: hide Streamlit chrome, midnight-teal background."""
    st.markdown(
        """<style>
        #MainMenu, footer, header[data-testid="stHeader"] { visibility: hidden; height: 0; }
        .stApp { background: #020d12; }
        .block-container { padding: 0.5rem 0.75rem 2rem; max-width: 540px; }
        h1 { text-align: center; }
        iframe { border: 0; border-radius: 20px; }
        </style>""",
        unsafe_allow_html=True,
    )


# --------------------------------------------------------------------------
# Listen tab
# --------------------------------------------------------------------------
DEVICE_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")


def clean_device(value) -> Optional[str]:
    """Device ids are random strings made by the browser. Anything else is ignored."""
    return value if isinstance(value, str) and DEVICE_RE.match(value) else None


def library_payload(store, device: Optional[str]) -> Optional[dict]:
    """Recognition history of one device, shaped for the Library screen."""
    if not device:
        return None
    try:
        rows = store.list_history(device, 200)
    except Exception:
        log.exception("History lookup failed")
        return None
    return {
        "songs": len(rows),
        "artists": len({r.artist.lower() for r in rows}),
        "recent": [
            {"id": r.id, "title": r.title, "artist": r.artist, "cover_url": r.cover_url,
             "spotify_url": r.spotify_url, "found_at": r.found_at}
            for r in rows
        ],
    }


def remember(store, device: Optional[str], match: Match) -> None:
    if not device:
        return
    try:
        cover = match.cover_url or itunes_cover(match.title, match.artist)
        store.add_history(device, match.title, match.artist, cover, match.spotify_url, match.source)
    except Exception:
        log.exception("Could not save history")


def process_recording(store, value: dict, use_fallback: bool, device: Optional[str] = None) -> dict:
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

    remember(store, device, match)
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
        "spotify_url": match.spotify_url,
        # song position at the END of the clip; the browser adds elapsed time itself
        "position_s": match.position_s,
        "lyrics": None if lyrics is None else {
            "synced": [[t, text] for t, text in lyrics.synced],
            "plain": lyrics.plain,
        },
    }


def listen_tab(store, use_fallback: bool) -> None:
    device = st.session_state.get("device")
    value = listener(
        result=st.session_state.get("listener_result"),
        library=library_payload(store, device),
        listen_seconds=LISTEN_SECONDS,
        key="listener",
    )
    if not value or value.get("id") == st.session_state.get("last_event_id"):
        return
    st.session_state["last_event_id"] = value["id"]
    kind = value.get("kind", "recording")
    value_device = clean_device(value.get("device"))
    if value_device:
        st.session_state["device"] = value_device
    device = st.session_state.get("device")

    if kind == "recording":
        st.session_state["listener_result"] = process_recording(store, value, use_fallback, device)
    elif kind == "delete" and device and isinstance(value.get("entry_id"), int):
        try:
            store.delete_history(device, value["entry_id"])
        except Exception:
            log.exception("History delete failed")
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
def main() -> None:
    st.set_page_config(page_title="Listen", page_icon="🎵", layout="centered", initial_sidebar_state="collapsed")
    inject_css()
    store, backend = get_store()

    with st.sidebar:
        use_fallback = st.toggle("Shazam fallback for songs not in my library", value=True)
        st.caption(f"Storage: {backend}")
        if backend.startswith("in-memory") and secret("DATABASE_URL") and st.button("Retry database"):
            get_store.clear()
            st.rerun()
        with st.expander("Library admin"):
            library_tab(store)

    listen_tab(store, use_fallback)


main()
