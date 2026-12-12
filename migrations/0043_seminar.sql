-- Seminars / masterclasses are Academy courses marked is_seminar; a batch is one session of it, with its start time
-- (UTC ISO), the live-class joining link and the payment / registration link sent on WhatsApp.
ALTER TABLE academy_courses ADD COLUMN is_seminar INTEGER NOT NULL DEFAULT 0;
ALTER TABLE academy_batches ADD COLUMN starts_at TEXT;
ALTER TABLE academy_batches ADD COLUMN join_link TEXT;
ALTER TABLE academy_batches ADD COLUMN pay_link TEXT;
