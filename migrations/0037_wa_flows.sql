-- WhatsApp reply flows: what TeamOS answers when a prospect writes or taps a button, per category, with images,
-- videos, audio and documents uploaded by an admin. Media are marketing material (not customer data); they are kept
-- in the database (base64) so they survive deploys, and served to Meta from an unguessable link.
CREATE TABLE wa_media (
    id {{ID}},
    token TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('image', 'video', 'audio', 'document')),
    mime TEXT NOT NULL,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    data TEXT NOT NULL,
    title TEXT,
    uploaded_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE wa_flow_steps (
    id {{ID}},
    key TEXT NOT NULL UNIQUE,            -- e.g. start, seller_menu, buyer_menu, after_hours
    flow TEXT NOT NULL,                  -- start | seller | buyer | academy | job | general
    title TEXT NOT NULL,
    body TEXT NOT NULL,                  -- may use {name}, {advisor}, {phone}
    media_id INTEGER REFERENCES wa_media(id),
    style TEXT NOT NULL DEFAULT 'buttons' CHECK (style IN ('buttons', 'list', 'none')),
    options TEXT,                        -- JSON [{"label": ..., "action": ..., "target": ...}]
    list_button TEXT,                    -- the button text that opens a list ("Choose")
    is_active INTEGER NOT NULL DEFAULT 1,
    position INTEGER NOT NULL DEFAULT 0,
    updated_by INTEGER REFERENCES users(id),
    updated_at TEXT NOT NULL
);

ALTER TABLE conversations ADD COLUMN flow_step TEXT;
ALTER TABLE conversations ADD COLUMN flow_at TEXT;

/*pg*/ ALTER TABLE wa_media ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON wa_media FROM anon, authenticated;
/*pg*/ ALTER TABLE wa_flow_steps ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON wa_flow_steps FROM anon, authenticated;
