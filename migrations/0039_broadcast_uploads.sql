-- Broadcasts to a list from an Excel / CSV file or a Google Sheet: the sheet's rows wait here while the admin picks
-- the tab and columns (deleted after 2 days), and each recipient keeps its own values for the template's blanks.
CREATE TABLE broadcast_uploads (
    id {{ID}},
    filename TEXT NOT NULL,
    tabs TEXT NOT NULL,                  -- JSON [{"name": ..., "header": [...], "rows": [[...], ...]}]
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);
ALTER TABLE batch_recipients ADD COLUMN variables TEXT;

/*pg*/ ALTER TABLE broadcast_uploads ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON broadcast_uploads FROM anon, authenticated;
