-- Academy: its own module. Learner leads move through counselling (who to call, what to say), into a batch of a
-- course, with registration and instalment payments. (Attendance, syllabus progress and certificates come next.)
CREATE TABLE academy_courses (
    id {{ID}},
    name TEXT NOT NULL,
    short_name TEXT,
    duration_days INTEGER,
    fee_total INTEGER,                    -- rupees
    registration_fee INTEGER NOT NULL DEFAULT 5000,
    pitch TEXT,                           -- talking points for counsellors, one per line
    is_active INTEGER NOT NULL DEFAULT 1,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE academy_batches (
    id {{ID}},
    course_id INTEGER NOT NULL REFERENCES academy_courses(id),
    name TEXT NOT NULL,
    start_date TEXT,                      -- YYYY-MM-DD
    end_date TEXT,
    timing TEXT,                          -- e.g. "Mon-Sat 10 am - 4 pm"
    seats INTEGER,
    trainer TEXT,
    status TEXT NOT NULL DEFAULT 'upcoming' CHECK (status IN ('upcoming', 'running', 'completed', 'cancelled')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE academy_leads (
    id {{ID}},
    ref_code TEXT,
    full_name TEXT NOT NULL,
    phone_normalized TEXT,
    alt_phone TEXT,
    city TEXT,
    age TEXT,
    education TEXT,
    profile TEXT,                         -- student, beginner, basic male hairdresser, beautician, salon owner…
    experience TEXT,
    course_id INTEGER REFERENCES academy_courses(id),
    course_text TEXT,                     -- what they said, when it is not one of our courses yet
    batch_id INTEGER REFERENCES academy_batches(id),
    batch_text TEXT,
    temperature TEXT CHECK (temperature IN ('hot', 'warm', 'cold')),
    intent TEXT,
    decision_maker TEXT,                  -- self, parents, spouse, others
    stage TEXT NOT NULL DEFAULT 'new',
    counsellor_id INTEGER REFERENCES users(id),
    source TEXT,
    source_detail TEXT,
    next_follow_up_at TEXT,
    last_contact_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    connected_calls INTEGER NOT NULL DEFAULT 0,
    visit_at TEXT,
    slot_paid_at TEXT,
    lost_reason TEXT,
    contact_id INTEGER REFERENCES contacts(id),
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX ix_academy_leads_phone ON academy_leads (phone_normalized);
CREATE INDEX ix_academy_leads_queue ON academy_leads (counsellor_id, stage, next_follow_up_at);

CREATE TABLE academy_enrolments (
    id {{ID}},
    lead_id INTEGER NOT NULL REFERENCES academy_leads(id),
    batch_id INTEGER REFERENCES academy_batches(id),
    student_name TEXT NOT NULL,
    nick_name TEXT,
    joined_on TEXT,
    fee_total INTEGER,
    discount INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'dropped', 'on_hold')),
    certificate_no TEXT,
    completed_on TEXT,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX ix_academy_enrolments_batch ON academy_enrolments (batch_id, status);

CREATE TABLE academy_payments (
    id {{ID}},
    lead_id INTEGER NOT NULL REFERENCES academy_leads(id),
    enrolment_id INTEGER REFERENCES academy_enrolments(id),
    kind TEXT NOT NULL CHECK (kind IN ('registration', 'instalment', 'other')),
    amount INTEGER NOT NULL,
    paid_on TEXT NOT NULL,
    mode TEXT,                            -- cash, upi, card, bank, razorpay, other
    reference TEXT,
    note TEXT,
    received_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);
CREATE INDEX ix_academy_payments_lead ON academy_payments (lead_id);

/*pg*/ ALTER TABLE academy_courses ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON academy_courses FROM anon, authenticated;
/*pg*/ ALTER TABLE academy_batches ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON academy_batches FROM anon, authenticated;
/*pg*/ ALTER TABLE academy_leads ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON academy_leads FROM anon, authenticated;
/*pg*/ ALTER TABLE academy_enrolments ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON academy_enrolments FROM anon, authenticated;
/*pg*/ ALTER TABLE academy_payments ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON academy_payments FROM anon, authenticated;
