-- WhatsApp reply flows can ask questions: the prospect's next message is saved on their record (save_to) and the
-- flow continues with the next step (next_key).
ALTER TABLE wa_flow_steps ADD COLUMN save_to TEXT;
ALTER TABLE wa_flow_steps ADD COLUMN next_key TEXT;
