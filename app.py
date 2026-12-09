"""Shazam clone: own fingerprint engine + Shazam fallback + synced lyrics.

Run locally:  streamlit run app.py
Secrets (.streamlit/secrets.toml or Streamlit Cloud settings):
    DATABASE_URL    = "postgresql://..."   # Supabase pooler URI; omit for in-memory demo mode
    ADMIN_PASSWORD  = "..."                # optional, protects the Library tab
"""
from __future__ import annotations

import hashlib
import hmac
import html
import logging
import os
import re
import time
from pathlib import Path
from typing import Optional

import streamlit as st

from engine import fingerprint as fp
from engine.audio import AudioDecodeError, load_mono
from engine.lyrics import current_index, fetch_lyrics, position_s
from engine.recognize import Match, RecognitionError, recognize
from engine.store import DuplicateSongError, MemoryStore, PostgresStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("shazam_app")

REFRESH_S = 0.3
LINES_BEFORE, LINES_AFTER = 2, 5
AUDIO_TYPES = ["mp3", "wav", "flac", "ogg", "m4a"]
BG, DIM, NEAR, ACCENT = "#06232b", "#5f8f96", "#9cc4c9", "#f5b942"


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
def cached_lyrics(artist: str, title: str):
    return fetch_lyrics(artist, title)


def inject_css() -> None:
    st.markdown(
        f"""<style>
        .lyr-wrap {{ padding: 1rem 0.25rem; line-height: 1.35; }}
        .lyr {{ color: {DIM}; font-size: 1.05rem; margin: 0.35rem 0; }}
        .lyr.near {{ color: {NEAR}; }}
        .lyr.now {{ color: {ACCENT}; font-size: 1.8rem; font-weight: 700; margin: 0.8rem 0; }}
        .meta h2 {{ color: {ACCENT}; margin: 0; }}
        .meta p {{ color: {NEAR}; margin: 0; }}
        </style>""",
        unsafe_allow_html=True,
    )


# --------------------------------------------------------------------------
# Listen tab
# --------------------------------------------------------------------------
def handle_sample(store, data: bytes, use_fallback: bool) -> None:
    received = time.monotonic()
    with st.spinner("Listening..."):
        try:
            match: Optional[Match] = recognize(store, data, use_fallback)
        except RecognitionError as exc:
            st.error(str(exc))
            return
        except AudioDecodeError as exc:
            st.error(str(exc))
            return

    if match is None:
        st.warning("No match. Move closer to the speaker, or record a bit longer.")
        return

    with st.spinner("Fetching lyrics..."):
        lyrics = cached_lyrics(match.artist, match.title)

    st.session_state["now"] = {
        "match": match,
        "lyrics": lyrics,
        "anchor_mono": received,        # sample ended when the recording arrived
        "anchor_pos": match.position_s,
    }
    st.session_state["nudge"] = 0.0
    log.info("Matched %s - %s via %s", match.artist, match.title, match.source)


@st.fragment(run_every=REFRESH_S)
def lyric_view() -> None:
    now = st.session_state.get("now")
    if not now:
        st.info("Record a few seconds of a song to begin.")
        return
    lyrics = now["lyrics"]
    if lyrics is None:
        st.warning("Song identified, but no lyrics were found online.")
        return
    if not lyrics.synced:
        st.warning("Only unsynced lyrics are available for this song.")
        st.text(lyrics.plain or "")
        return

    pos = position_s(now["anchor_mono"], now["anchor_pos"], st.session_state.get("nudge", 0.0))
    times = [t for t, _ in lyrics.synced]
    idx = current_index(times, pos)
    lo, hi = max(0, idx - LINES_BEFORE), min(len(times), idx + LINES_AFTER + 1)

    rows = []
    if idx < 0:
        rows.append('<div class="lyr now">...</div>')
    for i in range(lo, hi):
        cls = "now" if i == idx else ("near" if abs(i - idx) == 1 else "")
        text = html.escape(lyrics.synced[i][1]) or "&#9834;"
        rows.append(f'<div class="lyr {cls}">{text}</div>')
    st.markdown(f'<div class="lyr-wrap">{"".join(rows)}</div>', unsafe_allow_html=True)
    st.caption(f"Position {int(pos // 60)}:{pos % 60:04.1f}")


def listen_tab(store, use_fallback: bool) -> None:
    audio = st.audio_input("Record 6 to 10 seconds of music playing nearby", key="mic")
    if audio is not None:
        data = audio.getvalue()
        digest = hashlib.md5(data).hexdigest()
        if st.session_state.get("last_digest") != digest:
            st.session_state["last_digest"] = digest
            handle_sample(store, data, use_fallback)

    now = st.session_state.get("now")
    if now:
        m: Match = now["match"]
        cols = st.columns([1, 3])
        if m.cover_url:
            cols[0].image(m.cover_url, use_container_width=True)
        source = (f"Matched in your library ({m.votes} aligned hashes)"
                  if m.source == "library" else "Matched via the Shazam global catalog")
        cols[1].markdown(
            f'<div class="meta"><h2>{html.escape(m.title)}</h2>'
            f"<p>{html.escape(m.artist)}</p><p>{source}</p></div>",
            unsafe_allow_html=True,
        )
        st.slider("Sync nudge (seconds). Raise if lyrics lag, lower if they run ahead",
                  -5.0, 5.0, 0.0, 0.1, key="nudge")
    lyric_view()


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
6. Lyrics come from LRCLIB and are scrolled from the matched song position.
"""
    )


# --------------------------------------------------------------------------
def main() -> None:
    st.set_page_config(page_title="Shazam", page_icon="🎧", layout="centered")
    inject_css()
    store, backend = get_store()

    st.title("Shazam")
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
