-- PRD v2 Phase 2: tags on any lead (salon owner, buyer, academy, job seeker, Others). Additive only.
CREATE TABLE IF NOT EXISTS tags (
    id {{ID}},
    name TEXT NOT NULL UNIQUE,
    color TEXT,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS record_tags (
    id {{ID}},
    tag_id INTEGER NOT NULL REFERENCES tags(id),
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    UNIQUE (tag_id, entity_type, entity_id)
);
CREATE INDEX IF NOT EXISTS ix_record_tags_entity ON record_tags (entity_type, entity_id);
