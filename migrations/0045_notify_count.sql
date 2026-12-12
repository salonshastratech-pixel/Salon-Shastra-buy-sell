-- Alerts of the same kind are grouped into one ("12 tasks are overdue") instead of a long list in the bell.
ALTER TABLE notifications ADD COLUMN count INTEGER NOT NULL DEFAULT 1;
