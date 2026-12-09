"""Engine tests on synthetic music. Run: pytest -q"""
import io

import numpy as np
import pytest
import soundfile as sf

from engine import fingerprint as fp
from engine.audio import load_mono
from engine.lyrics import current_index, parse_lrc
from engine.recognize import recognize_local
from engine.store import MemoryStore, DuplicateSongError

SR = 44100


def make_track(seed: int, seconds: float = 40.0, sr: int = SR) -> np.ndarray:
    """Random melody + bass with harmonics and noisy percussion hits."""
    rng = np.random.default_rng(seed)
    n = int(seconds * sr)
    out = np.zeros(n, np.float32)
    pos = 0
    base = rng.uniform(110, 220)
    steps = rng.choice([0, 2, 3, 5, 7, 8, 10, 12, 14, 15, 17, 19], size=400)
    for step in steps:
        dur = rng.uniform(0.15, 0.5)
        length = int(dur * sr)
        if pos + length >= n:
            break
        tt = np.arange(length) / sr
        f0 = base * 2 ** (step / 12)
        env = np.exp(-4 * tt)
        note = sum(a * np.sin(2 * np.pi * f0 * h * tt) for h, a in ((1, 1.0), (2, 0.5), (3, 0.3)))
        out[pos:pos + length] += (note * env).astype(np.float32) * 0.3
        if rng.random() < 0.5:
            tb = np.arange(length) / sr
            out[pos:pos + length] += 0.2 * np.sin(2 * np.pi * (base / 2) * 2 ** (rng.integers(0, 8) / 12) * tb).astype(np.float32)
        if rng.random() < 0.3:
            hit = int(0.05 * sr)
            out[pos:pos + hit] += rng.normal(0, 0.15, hit).astype(np.float32)
        pos += length
    return out / (np.abs(out).max() + 1e-9)


def to_wav(x: np.ndarray, sr: int = SR) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, x, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def add_noise(x: np.ndarray, snr_db: float, rng) -> np.ndarray:
    p = np.mean(x ** 2)
    noise = rng.normal(0, np.sqrt(p / 10 ** (snr_db / 10)), len(x))
    return (x + noise).astype(np.float32)


@pytest.fixture(scope="module")
def library():
    store = MemoryStore()
    tracks = {}
    for seed in range(1, 6):
        x = make_track(seed)
        tracks[seed] = x
        samples, dur = load_mono(to_wav(x))
        h, t = fp.fingerprint(samples)
        sid = store.add_song(f"Song {seed}", f"Artist {seed}", dur, h, t)
        assert sid == seed
    return store, tracks


def test_fingerprint_density():
    samples, dur = load_mono(to_wav(make_track(1)))
    h, _ = fp.fingerprint(samples)
    per_sec = len(h) / dur
    print(f"hashes per second: {per_sec:.0f}")
    assert 20 < per_sec < 400


def test_hash_fits_int32():
    samples, _ = load_mono(to_wav(make_track(2)))
    h, t = fp.fingerprint(samples)
    assert h.dtype == np.int32 and h.min() >= 0 and t.min() >= 0


@pytest.mark.parametrize("snr_db", [30, 10, 3])
def test_match_with_noise_and_offset(library, snr_db):
    store, tracks = library
    rng = np.random.default_rng(100 + snr_db)
    correct = 0
    trials = 0
    for seed, x in tracks.items():
        for _ in range(2):
            start_s = rng.uniform(2, 28)
            clip = x[int(start_s * SR): int((start_s + 8) * SR)]
            clip = add_noise(clip, snr_db, rng) * rng.uniform(0.4, 1.0)
            m = recognize_local(store, to_wav(np.clip(clip, -1, 1)))
            trials += 1
            if m and m.title == f"Song {seed}":
                correct += 1
                assert abs((m.position_s - 8.0) - start_s) < 0.15, (m.position_s, start_s)
    print(f"snr {snr_db} dB: {correct}/{trials}")
    assert correct / trials >= (0.9 if snr_db >= 10 else 0.7)


def test_unknown_song_not_matched(library):
    store, _ = library
    other = make_track(999)
    rng = np.random.default_rng(7)
    for _ in range(3):
        s = rng.uniform(2, 28)
        clip = add_noise(other[int(s * SR): int((s + 8) * SR)], 15, rng)
        assert recognize_local(store, to_wav(np.clip(clip, -1, 1))) is None


def test_silence_returns_none(library):
    store, _ = library
    assert recognize_local(store, to_wav(np.zeros(8 * SR, np.float32))) is None


def test_duplicate_and_delete():
    store = MemoryStore()
    h = np.arange(10, dtype=np.int32)
    sid = store.add_song("A", "B", 1.0, h, h)
    with pytest.raises(DuplicateSongError):
        store.add_song("A", "B", 1.0, h, h)
    store.delete_song(sid)
    assert store.list_songs() == [] and store.match_rows(h, h) == []


def test_lrc_parse_and_index():
    r = parse_lrc("[00:12.50] Hello\n[01:05.5][01:20.25] Chorus\n[00:03] intro\nnoise")
    assert [x[0] for x in r] == [3.0, 12.5, 65.5, 80.25]
    t = [x[0] for x in r]
    assert current_index(t, 0) == -1 and current_index(t, 3.5) == 0 and current_index(t, 70) == 2


def test_rank_hits_prefers_matching_version():
    from engine.lyrics import rank_hits

    hits = [
        {"trackName": "Song (Live)", "artistName": "Artist", "duration": 300, "syncedLyrics": "[00:01.0] a"},
        {"trackName": "Song", "artistName": "Artist", "duration": 215, "syncedLyrics": "[00:01.0] a"},
        {"trackName": "Song", "artistName": "Artist", "duration": 240, "syncedLyrics": None, "plainLyrics": "x"},
        {"trackName": "Song", "artistName": "Artist", "duration": 180, "syncedLyrics": "[00:01.0] a"},
    ]
    best = rank_hits(hits, "Song", "Artist", 214.0)[0]
    assert best["duration"] == 215
    # without a duration hint an exact title match with sync still beats the live cut
    assert rank_hits(hits, "Song", "Artist", None)[0]["trackName"] == "Song"
    # featured artist suffix in the title is ignored when comparing
    h2 = [{"trackName": "Lwetse", "artistName": "Xduppy", "duration": 200, "syncedLyrics": "[00:01.0] a"}]
    assert rank_hits(h2, "Lwetse (feat. DJ Maphorisa)", "Xduppy", 200)[0]["trackName"] == "Lwetse"


# --- history and Shazam response parsing ------------------------------------
def test_history_is_per_device_and_deletable():
    from engine.store import MemoryStore

    store = MemoryStore()
    store.add_history("dev-aaaaaaaa", "Song A", "Artist 1", None, None, "library")
    store.add_history("dev-aaaaaaaa", "Song B", "Artist 2", "https://x/c.jpg", "https://open.spotify.com/search/b", "shazam")
    store.add_history("dev-bbbbbbbb", "Other", "Someone", None, None, "shazam")
    rows = store.list_history("dev-aaaaaaaa")
    assert [r.title for r in rows] == ["Song B", "Song A"]          # newest first
    assert len(store.list_history("dev-bbbbbbbb")) == 1
    store.delete_history("dev-bbbbbbbb", rows[0].id)                 # wrong device: no effect
    assert len(store.list_history("dev-aaaaaaaa")) == 2
    store.delete_history("dev-aaaaaaaa", rows[0].id)
    assert [r.title for r in store.list_history("dev-aaaaaaaa")] == ["Song A"]


def test_parse_shazam_handles_dict_and_model_shapes():
    from types import SimpleNamespace as NS

    from engine.recognize import parse_shazam

    legacy = {"track": {"title": "T", "subtitle": "A", "images": {"coverarthq": "https://c"}},
              "matches": [{"offset": 5.5}]}
    m = parse_shazam(legacy, 8.0)
    assert (m.title, m.artist, m.cover_url) == ("T", "A", "https://c")
    assert abs(m.position_s - 13.5) < 1e-9

    model = NS(track=NS(title="T2", subtitle="A2", photo_url="https://p", shazam_url="https://www.shazam.com/track/1",
                        spotify_uri_query="a%20b", providers=[], apple_music_url=None),
               matches=[NS(offset=1.0)])
    m = parse_shazam(model, 8.0)
    assert m.cover_url == "https://p" and m.position_s == 9.0
    assert m.spotify_url.startswith("https://open.spotify.com/search/")
    assert parse_shazam(NS(track=None, matches=[]), 8.0) is None
