-- Photos, voice notes, videos and documents customers send on WhatsApp: Meta's download links expire, so each file
-- is fetched at once and kept here (encrypted with FILES_KEY), linked to its chat message.
CREATE TABLE IF NOT EXISTS wa_inbound_media (
    id {{ID}},
    message_id INTEGER NOT NULL REFERENCES messages(id),
    provider_media_id TEXT NOT NULL,
    kind TEXT NOT NULL,                     -- image / audio / video / document / sticker
    mime TEXT,
    filename TEXT,
    size_bytes INTEGER,
    data TEXT,                              -- encrypted bytes (empty until fetched)
    status TEXT NOT NULL DEFAULT 'pending', -- pending / stored / failed / too_big
    error TEXT,
    created_at TEXT NOT NULL,
    fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_wa_inbound_media_msg ON wa_inbound_media (message_id);
