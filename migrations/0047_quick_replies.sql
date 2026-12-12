-- Saved replies for chats: type "/" and a shortcut (e.g. /seminar) to drop the text in.
CREATE TABLE IF NOT EXISTS quick_replies (
    id {{ID}},
    shortcut TEXT NOT NULL UNIQUE,
    body TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
