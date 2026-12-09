-- Fingerprint store. Applied automatically at app start (idempotent).
-- RLS is enabled with no policies, so the Supabase REST API cannot read or write
-- these tables. The app connects directly with the database role, which bypasses RLS.

CREATE SCHEMA IF NOT EXISTS shazam;

CREATE TABLE IF NOT EXISTS shazam.songs (
    id          BIGSERIAL PRIMARY KEY,
    title       TEXT        NOT NULL,
    artist      TEXT        NOT NULL,
    duration_s  REAL        NOT NULL,
    fp_count    INTEGER     NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (title, artist)
);

CREATE TABLE IF NOT EXISTS shazam.fingerprints (
    hash     INTEGER NOT NULL,
    song_id  BIGINT  NOT NULL REFERENCES shazam.songs (id) ON DELETE CASCADE,
    t        INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS fingerprints_hash_idx ON shazam.fingerprints (hash);
CREATE INDEX IF NOT EXISTS fingerprints_song_idx ON shazam.fingerprints (song_id);

-- Per-device recognition history (the Library screen). device is a random id
-- generated in the browser, there are no accounts.
CREATE TABLE IF NOT EXISTS shazam.history (
    id           BIGSERIAL PRIMARY KEY,
    device       TEXT        NOT NULL,
    title        TEXT        NOT NULL,
    artist       TEXT        NOT NULL,
    cover_url    TEXT,
    spotify_url  TEXT,
    source       TEXT        NOT NULL,
    found_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS history_device_idx ON shazam.history (device, found_at DESC);

ALTER TABLE shazam.history      ENABLE ROW LEVEL SECURITY;
ALTER TABLE shazam.songs        ENABLE ROW LEVEL SECURITY;
ALTER TABLE shazam.fingerprints ENABLE ROW LEVEL SECURITY;
