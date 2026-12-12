-- Chats: the bot steps aside while a team member is talking to the person, and chats waiting for a reply are flagged.
ALTER TABLE conversations ADD COLUMN bot_paused_until TEXT;
ALTER TABLE conversations ADD COLUMN bot_paused_by INTEGER REFERENCES users(id);
ALTER TABLE conversations ADD COLUMN waiting_alerted_at TEXT;
