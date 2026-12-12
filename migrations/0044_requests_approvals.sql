-- WhatsApp enquiries that are not sellers, investors, learners or job seekers: salons that need staff, salons that
-- want help, ChairPe, and anything else. Each goes to the person set for its topic (WhatsApp → Auto-replies).
CREATE TABLE service_requests (
    id {{ID}},
    ref_code TEXT,
    kind TEXT NOT NULL,                   -- hire / salon_help / chairpe / other
    full_name TEXT NOT NULL,
    phone_normalized TEXT,
    salon_name TEXT,
    area TEXT,
    city TEXT,
    need TEXT,                            -- what they asked for, in their words
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'contacted', 'in_progress', 'won', 'closed')),
    owner_id INTEGER REFERENCES users(id),
    source TEXT,
    source_detail TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX ix_service_requests_phone ON service_requests (phone_normalized, kind);
CREATE INDEX ix_service_requests_status ON service_requests (status, kind, owner_id);
/*pg*/ ALTER TABLE service_requests ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON service_requests FROM anon, authenticated;

-- Marketing messages (Meta charges for them) wait here until an admin approves them; utility messages go at once.
CREATE TABLE message_approvals (
    id {{ID}},
    contact_id INTEGER NOT NULL REFERENCES contacts(id),
    opportunity_id INTEGER REFERENCES opportunities(id),
    template_key TEXT NOT NULL,
    variables TEXT,                       -- JSON
    preview TEXT,
    requested_by INTEGER REFERENCES users(id),
    sender_id INTEGER REFERENCES users(id),
    why TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'rejected', 'expired', 'failed')),
    decided_by INTEGER REFERENCES users(id),
    decided_at TEXT,
    message_id INTEGER,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX ix_message_approvals_status ON message_approvals (status, created_at);
/*pg*/ ALTER TABLE message_approvals ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON message_approvals FROM anon, authenticated;
