# Shazam

A Shazam style music recognizer built on its own audio fingerprinting engine, with a Shazam fallback and live synced lyrics. Streamlit UI, Postgres (Supabase) storage.

## How it works

1. Clip is resampled to 11.025 kHz mono, then an FFT spectrogram is computed.
2. Local spectrogram maxima form a sparse constellation of peaks.
3. Peak pairs become 26 bit hashes: frequency 1, frequency 2, time gap.
4. Hashes are looked up in Postgres. Each hit votes for `song_time - clip_time`. A real match produces one sharp offset spike, which also gives the playback position for lyric sync.
5. No confident match in your library: the clip goes to ShazamIO (unofficial) for the global catalog.
6. Lyrics come from LRCLIB, preferring the recording version whose duration is closest to the matched song. The lyric clock runs in the browser, anchored to the instant recording stopped, so server and network delay never shift the lines. The sync buttons on the lyrics screen nudge by half a second.

```
app.py               Streamlit shell (listener, per-device history, admin uploader in the sidebar)
components/listener/    custom component: mic capture, ripple UI, result card, live lyrics
engine/fingerprint.py   spectrogram, peaks, pair hashing
engine/store.py         MemoryStore, PostgresStore, vote ranking
engine/recognize.py     library match then Shazam fallback
engine/lyrics.py        LRCLIB lookup and LRC parsing
schema.sql              tables and indexes, applied automatically
tests/                  synthetic audio tests (noise, offsets, false positives)
```

## Run locally

```
pip install -r requirements.txt     # ffmpeg must be on PATH
streamlit run app.py
pytest -q
```

Without `DATABASE_URL` the app runs in in-memory demo mode.

## Configuration (Streamlit secrets)

```toml
DATABASE_URL   = "postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:6543/postgres"
ADMIN_PASSWORD = "choose-something"   # optional, protects adding and deleting songs
```

Use the Supabase pooler string (Project Settings, Database, Connection string, Transaction pooler). Streamlit Cloud has no IPv6, so the direct `db.<ref>.supabase.co` host will not connect. The schema is created automatically in a `shazam` schema on first start, with row level security on.

## Deploy on Streamlit Community Cloud

1. share.streamlit.io, New app, repository `GIOVESS/shazam`, branch `main`, main file `app.py`.
2. Advanced settings: Python 3.12, paste the secrets above.
3. Deploy. `packages.txt` installs ffmpeg.

## Notes

- Fingerprinting finds songs in your own library. Add them from the sidebar's Library admin as `Artist - Title.mp3`. Only fingerprints are stored, not audio. Use music you have the rights to.
- Storage is roughly 50 to 150 hashes per second of audio, so about 10 to 30 MB per 3 minute song including indexes.
- ShazamIO is unofficial and can break without notice. The fallback is optional (sidebar toggle).
- Browser microphone access needs HTTPS, which Streamlit Cloud provides.
- The in-app Library screen is your recognition history (songs, artists, recent cards with cover art and Spotify links). It is stored per browser in `shazam.history`, keyed by a random device id, with no accounts. Covers come from Shazam or the iTunes search API.

## Android app

`android/` is a small WebView shell that loads the deployed Streamlit app full screen, asks for microphone access and shows a retry screen when offline. The URL is `appUrl` in `android/gradle.properties`.

Build: install the Android SDK (platform 34, build-tools 34.0.0), set `sdk.dir` in `android/local.properties`, then run `gradle assembleDebug` in `android/`. The APK lands in `android/app/build/outputs/apk/debug/`. For the Play Store, replace the debug signing config with your own keystore.
