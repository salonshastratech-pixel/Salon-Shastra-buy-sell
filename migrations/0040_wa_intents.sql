-- Free "smart replies": what a prospect means, recognised from sample sentences (utterances) an admin keeps, and
-- what TeamOS then does. Every incoming free-text message is logged with the intent it matched (or none), so the
-- team can teach it the messages it did not understand.
CREATE TABLE wa_intents (
    id {{ID}},
    key TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    utterances TEXT NOT NULL,            -- one sample sentence per line
    action TEXT NOT NULL,                -- same actions as a flow button (step, category, form, deck, callback, advisor, url)
    target TEXT,
    category TEXT,                       -- seller | buyer | academy | job: a new number is made a lead of this kind
    is_active INTEGER NOT NULL DEFAULT 1,
    position INTEGER NOT NULL DEFAULT 0,
    updated_by INTEGER REFERENCES users(id),
    updated_at TEXT NOT NULL
);

CREATE TABLE wa_intent_log (
    id {{ID}},
    conversation_id INTEGER REFERENCES conversations(id),
    text TEXT NOT NULL,
    intent_key TEXT,                     -- NULL = not understood
    score REAL,
    created_at TEXT NOT NULL
);
CREATE INDEX ix_wa_intent_log ON wa_intent_log (intent_key, created_at);

-- Which vertical a click-to-WhatsApp ad is for: an ad id, or words in the ad's headline / text / link.
CREATE TABLE wa_ad_routes (
    id {{ID}},
    pattern TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('seller', 'buyer', 'academy', 'job')),
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);

/*pg*/ ALTER TABLE wa_ad_routes ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON wa_ad_routes FROM anon, authenticated;
/*pg*/ ALTER TABLE wa_intents ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON wa_intents FROM anon, authenticated;
/*pg*/ ALTER TABLE wa_intent_log ENABLE ROW LEVEL SECURITY;
/*pg*/ REVOKE ALL ON wa_intent_log FROM anon, authenticated;
