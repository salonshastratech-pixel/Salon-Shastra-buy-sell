-- Staff (recruitment): the internal team finds salon staff, screens them on the phone, has a trainer interview and
-- rate them, and places them in salons that need people — salon owners we work with, investors opening salons and
-- partner salons. Candidates are mapped by area so the nearest suitable person is offered first.
CREATE TABLE staff_candidates (
    id {{ID}},
    ref_code TEXT,
    full_name TEXT NOT NULL,
    phone_normalized TEXT,
    alt_phone TEXT,
    gender TEXT,                          -- male / female / other
    age TEXT,
    marital TEXT,
    role TEXT,                            -- our role key (male_hair, female_hair, unisex_hair, beautician, …)
    role_text TEXT,                       -- as written in the sheet / form
    experience_years REAL,
    home_city TEXT,
    current_location TEXT,                -- as written: "Tarnaka", "Delhi Kajori"
    area TEXT,                            -- matched area name we know the position of (geo.PLACES), if any
    city TEXT,                            -- Hyderabad, Bangalore, Chennai …
    preferred_city TEXT,                  -- "HYD", "ANY", "Chennai"
    work_radius TEXT,                     -- "10 KM", "Anywhere in city", "Can relocate"
    relocate INTEGER,                     -- 1 yes / 0 no / NULL unknown
    notice TEXT,
    languages TEXT,
    salon_history TEXT,
    salon_type TEXT,
    current_salary INTEGER,               -- rupees a month
    expected_salary INTEGER,
    skills_hair TEXT,
    skills_skin TEXT,
    skills_soft TEXT,
    mani_pedi INTEGER,
    men_services_ok INTEGER,
    food_needed INTEGER,
    stay_needed INTEGER,
    knowledge INTEGER,                    -- trainer's ratings 1-5
    skills INTEGER,
    attitude INTEGER,
    level TEXT,                           -- L1 … L5
    trainer TEXT,
    interview_at TEXT,
    reliability TEXT,
    intent TEXT,
    approved INTEGER NOT NULL DEFAULT 0,  -- approved for deployment by the trainer
    trainer_remarks TEXT,
    drive_link TEXT,
    instagram TEXT,
    kyc_status TEXT,
    stage TEXT NOT NULL DEFAULT 'new' CHECK (stage IN ('new', 'attempting', 'screening', 'interview', 'approved',
        'proposed', 'placed', 'on_hold', 'not_fit')),
    temperature TEXT CHECK (temperature IS NULL OR temperature IN ('hot', 'warm', 'cold')),
    lost_reason TEXT,
    recruiter_id INTEGER REFERENCES users(id),
    source TEXT,
    source_detail TEXT,
    next_follow_up_at TEXT,
    last_contact_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    connected_calls INTEGER NOT NULL DEFAULT 0,
    contact_id INTEGER REFERENCES contacts(id),
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX ix_staff_cand_phone ON staff_candidates (phone_normalized);
CREATE INDEX ix_staff_cand_queue ON staff_candidates (recruiter_id, stage, next_follow_up_at);
CREATE INDEX ix_staff_cand_role_area ON staff_candidates (role, area);

-- A salon's need: "2 male hairdressers in Kondapur, 20-25k, stay provided". Linked to the salon owner / investor
-- record when it comes from one.
CREATE TABLE staff_openings (
    id {{ID}},
    ref_code TEXT,
    salon_name TEXT NOT NULL,
    opportunity_id INTEGER REFERENCES opportunities(id),
    client_kind TEXT,                     -- seller (salon owner) / buyer (investor) / partner (other salon)
    poc_name TEXT,
    poc_phone TEXT,
    city TEXT,
    area TEXT,
    address TEXT,
    role TEXT NOT NULL,
    headcount INTEGER NOT NULL DEFAULT 1,
    salary_min INTEGER,
    salary_max INTEGER,
    gender TEXT,                          -- any / male / female
    food_provided INTEGER,
    stay_provided INTEGER,
    min_experience REAL,
    notes TEXT,
    fee_terms TEXT,                       -- e.g. "30% of first month's salary"
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'on_hold', 'filled', 'cancelled')),
    owner_id INTEGER REFERENCES users(id),
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX ix_staff_open_status ON staff_openings (status, role);

-- A candidate offered to / placed in a salon, with the money that comes from it.
CREATE TABLE staff_placements (
    id {{ID}},
    candidate_id INTEGER NOT NULL REFERENCES staff_candidates(id),
    opening_id INTEGER REFERENCES staff_openings(id),
    salon_name TEXT,
    status TEXT NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'interview', 'selected', 'joined', 'left',
        'rejected', 'withdrawn')),
    selected_on TEXT,
    joined_on TEXT,
    left_on TEXT,
    salary INTEGER,
    registration_fee INTEGER,             -- paid by the candidate
    success_fee INTEGER,                  -- from the salon
    fee_received INTEGER NOT NULL DEFAULT 0,
    replacement_of INTEGER REFERENCES staff_placements(id),
    notes TEXT,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX ix_staff_place_cand ON staff_placements (candidate_id);
CREATE INDEX ix_staff_place_open ON staff_placements (opening_id);

/*pg*/ ALTER TABLE staff_candidates ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON staff_candidates FROM anon, authenticated;
/*pg*/ ALTER TABLE staff_openings ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON staff_openings FROM anon, authenticated;
/*pg*/ ALTER TABLE staff_placements ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON staff_placements FROM anon, authenticated;
