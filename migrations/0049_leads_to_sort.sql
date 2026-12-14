-- Others → "To sort": new leads (WhatsApp, seminar) whose type is not known yet. The team calls, then sorts each one
-- into Salon owners / Buyers / Job / Academy. Same table as job and academy inquiries; only the kind list grows.
/*pg*/ ALTER TABLE inquiries DROP CONSTRAINT IF EXISTS inquiries_kind_check;
/*pg*/ ALTER TABLE inquiries ADD CONSTRAINT inquiries_kind_check CHECK (kind IN ('job', 'academy', 'lead'));
/*sqlite*/ CREATE TABLE inquiries_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref_code TEXT UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('job', 'academy', 'lead')),
    full_name TEXT NOT NULL,
    phone_normalized TEXT,
    alt_phone TEXT,
    email TEXT,
    city TEXT,
    locality TEXT,
    hometown TEXT,
    source TEXT NOT NULL DEFAULT 'incoming_call',
    interest TEXT,
    experience TEXT,
    budget_or_salary TEXT,
    join_when TEXT,
    answers TEXT,
    notes TEXT,
    temperature TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    owner_id INTEGER REFERENCES users(id),
    last_contact_at TEXT,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
/*sqlite*/ INSERT INTO inquiries_new SELECT id, ref_code, kind, full_name, phone_normalized, alt_phone, email, city, locality, hometown, source, interest, experience, budget_or_salary, join_when, answers, notes, temperature, status, owner_id, last_contact_at, created_by, created_at, updated_at FROM inquiries;
/*sqlite*/ DROP TABLE inquiries;
/*sqlite*/ ALTER TABLE inquiries_new RENAME TO inquiries;
/*sqlite*/ CREATE INDEX ix_inquiries_kind ON inquiries (kind, status, created_at);
/*sqlite*/ CREATE INDEX ix_inquiries_phone ON inquiries (phone_normalized);
