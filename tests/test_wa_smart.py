"""Free smart replies and ad-aware first messages: "I want to know more information about it" from a vertical's ad
shows that vertical's options; typed messages are understood from sample sentences (typos, Hindi / Telugu in English
letters); the team teaches it what it missed; and every answer lands in the record's real fields with its source."""
import hashlib
import hmac
import json

import pytest

from conftest import user

from teamos.domain import buyers as B
from teamos.domain import sellers as S
from teamos.domain import wa_flows as WF
from teamos.domain import wa_intents as WI

SECRET = b"smart-secret"


@pytest.fixture
def wa(app, db, monkeypatch):
    app.config.update(AUTO_WHATSAPP=True, WHATSAPP_APP_SECRET=SECRET.decode())
    db.execute("UPDATE users SET wa_number = '+919014817273' WHERE email = 'buyer@t.test'")
    monkeypatch.setattr(WF, "after_hours", lambda at=None: False)
    return app


N = [0]


def send(app, db, number, text=None, name="Ravi Kumar", referral=None, reply=None):
    N[0] += 1
    msg = {"from": number, "id": f"wamid.sm{N[0]}", "timestamp": "1767000000"}
    if reply:
        msg.update(type="interactive", interactive={"type": "button_reply", "button_reply": reply})
    else:
        msg.update(type="text", text={"body": text})
    if referral:
        msg["referral"] = referral
    body = {"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": "PN1"},
                                              "contacts": [{"wa_id": number, "profile": {"name": name}}],
                                              "messages": [msg]}}]}]}
    raw = json.dumps(body).encode()
    sig = "sha256=" + hmac.new(SECRET, raw, hashlib.sha256).hexdigest()
    assert app.test_client().post("/webhooks/whatsapp", data=raw, headers={"X-Hub-Signature-256": sig,
                                                                           "Content-Type": "application/json"}).status_code == 200
    out = db.all("SELECT m.* FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE c.phone = ? AND "
                 "m.direction = 'out' ORDER BY m.id", ("+" + number,))
    return out


def tap(app, db, number, step_key, label):
    st = WF.step(db, step_key)
    i = next(i for i, o in enumerate(st["opts"]) if o["label"] == label)
    return send(app, db, number, reply={"id": f"f:{step_key}:{i}", "title": label})


def opp_of(db, number):
    return db.one("SELECT o.*, c.city AS c_city, c.locality AS c_locality FROM opportunities o JOIN contacts c ON "
                  "c.id = o.contact_id WHERE c.phone_normalized = ?", ("+" + number,))


MORE = "I want to know more information about it"


def test_more_info_from_a_franchise_ad_shows_the_investor_options(wa, db):
    out = send(wa, db, "919300770001", MORE, referral={"source_type": "ad", "source_id": "120211",
                                                       "headline": "Own a profitable salon franchise",
                                                       "body": "Partner with Salon Shastra", "ctwa_clid": "x1"})
    assert out[-1]["template_key"] == "flow:buyer_menu"
    o = opp_of(db, "919300770001")
    assert o["kind"] == "buyer" and "Click-to-WhatsApp ad" in (o["source_detail"] or "")


def test_more_info_from_an_academy_ad_makes_an_academy_learner(wa, db):
    out = send(wa, db, "919300770002", MORE, name="Priya",
               referral={"source_type": "ad", "headline": "Makeup course with certificate", "ctwa_clid": "x2"})
    assert out[-1]["template_key"] == "flow:academy_menu"
    lead = db.one("SELECT * FROM academy_leads WHERE phone_normalized = '+919300770002'")
    assert lead and lead["source"] == "meta_ad" and "Makeup course" in lead["source_detail"]
    assert db.scalar("SELECT name FROM academy_courses WHERE id = ?", (lead["course_id"],)) == "Makeup Master Class (30 days)"
    assert not opp_of(db, "919300770002")                              # never a buyer lead by mistake


def test_admin_rule_routes_an_ad_by_its_id(wa, db, login):
    admin = login("admin@t.test")
    admin.post("/admin/wa-flows/smart", {"action": "ad_add", "pattern": "998877", "category": "job"})
    out = send(wa, db, "919300770003", MORE, name="Raj", referral={"source_type": "ad", "source_id": "998877",
                                                                    "headline": "We are hiring", "ctwa_clid": "x3"})
    assert out[-1]["template_key"] == "flow:job_menu"
    assert db.scalar("SELECT source FROM staff_candidates WHERE phone_normalized = '+919300770003'") == "meta_ad"
    assert "“998877”" in admin.get("/admin/wa-flows/smart").data.decode()


def test_more_info_without_an_ad_asks_which_one_they_are(wa, db):
    out = send(wa, db, "919300770004", MORE)
    assert out[-1]["template_key"] == "flow:start"


def test_typed_messages_are_understood_and_acted_on(wa, db):
    out = send(wa, db, "919300770005", "naa parlour ammali, best price kavali", name="Lakshmi")
    assert out[-1]["template_key"] == "flow:seller_menu"
    assert opp_of(db, "919300770005")["kind"] == "seller"
    admin = user(db, "admin@t.test")
    bid = B.create_lead(db, admin, {"full_name": "Sita Rao", "phone": "9300770006", "city": "Hyderabad",
                                    "source": "meta_lead", "consent_contact": "1",
                                    "owner_id": str(user(db, "buyer@t.test")["id"])})["opportunity_id"]
    send(wa, db, "919300770006", "menu")
    deck = send(wa, db, "919300770006", "pls send franchis detials")[-1]                # typos
    assert "Franchise & Partnership Models" in deck["body"]
    assert send(wa, db, "919300770006", "what is the price?")[-1]["template_key"] == "flow:advisor"
    notes = [r["body"] for r in db.all("SELECT body FROM activities WHERE entity_id = ? AND entity_type = "
                                       "'opportunity'", (bid,))]
    assert any("understood as “Asks about franchise" in n for n in notes)


def test_the_team_teaches_it_what_it_missed(wa, db, login):
    admin = user(db, "admin@t.test")
    B.create_lead(db, admin, {"full_name": "Mohan", "phone": "9300770007", "city": "Hyderabad", "source": "meta_lead",
                              "consent_contact": "1", "owner_id": str(user(db, "buyer@t.test")["id"])})
    send(wa, db, "919300770007", "menu")
    n = len(send(wa, db, "919300770007", "brochure pampandi"))
    assert len(send(wa, db, "919300770007", "brochure pampandi")) == n          # not understood: waits for the team
    c = login("admin@t.test")
    page = c.get("/admin/wa-flows/smart").data.decode()
    assert "brochure pampandi" in page
    log_id = db.scalar("SELECT id FROM wa_intent_log WHERE text = 'brochure pampandi' LIMIT 1")
    fid = db.scalar("SELECT id FROM wa_intents WHERE key = 'franchise'")
    c.post("/admin/wa-flows/smart", {"action": "teach", "log_id": str(log_id), "intent_id": str(fid)})
    assert "Franchise & Partnership Models" in send(wa, db, "919300770007", "brochure pampandi")[-1]["body"]
    tried = c.post("/admin/wa-flows/smart", {"action": "try", "text": "salon kholna hai"}).data.decode()
    assert "Understood as <strong>Wants to invest" in tried


def test_answers_land_in_the_investor_fields(wa, db):
    num = "919300770008"
    send(wa, db, num, MORE, referral={"source_type": "ad", "headline": "Invest in a salon business", "ctwa_clid": "y"})
    tap(wa, db, num, "buyer_menu", "Share requirements")
    send(wa, db, num, "Hyderabad")
    send(wa, db, num, "Kondapur, Gachibowli")
    send(wa, db, num, "around 40 lakh")
    send(wa, db, num, "in 3 months")
    o = opp_of(db, num)
    o = B.load(db, o["id"]) | {"c_city": o["c_city"]}
    m = B.load_mandate(db, o["mandate_id"])
    assert m["all_in_max"] == 4000000 and m["purchase_window"] == "90d"
    assert o["c_city"] == "Hyderabad"
    locs = {r["locality"] for r in db.all("SELECT locality FROM buyer_localities WHERE mandate_id = ? AND kind = "
                                          "'preferred'", (o["mandate_id"],))}
    assert locs == {"Kondapur", "Gachibowli"}
    prov = db.one("SELECT * FROM field_provenance WHERE entity_id = ? AND field_key = 'all_in_max'", (o["mandate_id"],))
    assert prov["source"] == "whatsapp" and prov["evidence_status"] == "buyer_declared"
    notes = [r["body"] for r in db.all("SELECT body FROM activities WHERE entity_id = ? AND entity_type = "
                                       "'opportunity'", (o["id"],))]
    assert any("Budget: around 40 lakh → saved to Budget (all-in max)" in n for n in notes)


def test_answers_land_in_the_salon_listing_and_never_overwrite(wa, db):
    num = "919300770009"
    send(wa, db, num, "i want to sell my salon", name="Asha")
    tap(wa, db, num, "seller_menu", "Share salon details")
    send(wa, db, num, "Glow Studio")
    send(wa, db, num, "Kondapur, Hyderabad")
    send(wa, db, num, "25 L")
    send(wa, db, num, "this month")
    o = S.load(db, opp_of(db, num)["id"])
    listing = S.load_listing(db, o["listing_id"])
    assert listing["asking_price"] == 2500000 and listing["sale_timeline"] == "immediate"
    biz = db.one("SELECT * FROM salon_businesses WHERE id = ?", (o["business_id"],))
    assert biz["name"] == "Glow Studio" and biz["locality"] == "Kondapur"
    # a second round never overwrites what is already there
    tap(wa, db, num, "seller_how", "Share salon details")
    send(wa, db, num, "Other Name")
    send(wa, db, num, "Madhapur")
    send(wa, db, num, "50 lakh")
    assert S.load_listing(db, o["listing_id"])["asking_price"] == 2500000
    assert db.scalar("SELECT name FROM salon_businesses WHERE id = ?", (o["business_id"],)) == "Glow Studio"
    notes = [r["body"] for r in db.all("SELECT body FROM activities WHERE entity_id = ? AND entity_type = "
                                       "'opportunity'", (o["id"],))]
    assert any("Expected price: 50 lakh (kept as a note)" in n for n in notes)


def test_academy_answers_fill_the_learner(wa, db):
    num = "919300770010"
    send(wa, db, num, "makeup course fees", name="Neha")
    tap(wa, db, num, "academy_menu", "Quick details")
    send(wa, db, num, "Makeup artistry")
    send(wa, db, num, "next month")
    lead = db.one("SELECT l.*, c.name AS course FROM academy_leads l LEFT JOIN academy_courses c ON c.id = l.course_id "
                  "WHERE l.phone_normalized = ?", ("+" + num,))
    assert lead["course"] == "Makeup Master Class (30 days)" and lead["batch_text"] == "next month"


def test_matcher_handles_how_people_really_write():
    cases = {"Hi I want to sel my parlour in kondapur": "sell_salon", "salon kholna hai budget 30 lakh": "invest_salon",
             "beautician cours fees?": "academy", "any job for barber": "job", "call me plz": "call_me",
             "where is ur office": "location", MORE: "more_info", "ok thanks": None}

    class FakeDB:                                  # the built-in sentences, without a database
        def scalar(self, *a):
            return 1

        def all(self, *a):
            return [{"key": k, "name": n, "utterances": "\n".join(u), "action": a_, "target": t, "category": c,
                     "is_active": 1} for k, n, c, a_, t, u in WI.DEFAULT_INTENTS]
    for text, want in cases.items():
        it, _score, _s = WI.match(FakeDB(), text)
        assert (it["key"] if it else None) == want, text


def _age(db, number, hours):
    from datetime import timedelta

    from teamos.timeutil import now_utc, to_iso
    t = to_iso(now_utc() - timedelta(hours=hours))
    db.execute("UPDATE conversations SET last_inbound_at = ? WHERE phone = ?", (t, "+" + number))
    db.execute("UPDATE messages SET created_at = ? WHERE conversation_id = (SELECT id FROM conversations WHERE "
               "phone = ?)", (t, "+" + number))


def test_people_who_stop_halfway_get_one_nudge_then_one_template_next_day(wa, db):
    num = "919300770011"
    send(wa, db, num, MORE, referral={"source_type": "ad", "headline": "Invest in a salon business", "ctwa_clid": "z"})
    tap(wa, db, num, "buyer_menu", "Share requirements")
    send(wa, db, num, "Hyderabad")                                  # then silence, at the "areas" question
    _age(db, num, 3)
    with wa.test_request_context():
        WF.followups(db, wa.config)
        WF.followups(db, wa.config)                                 # once only
    msgs = db.all("SELECT m.* FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE c.phone = ? AND "
                  "m.direction = 'out' ORDER BY m.id", ("+" + num,))
    assert [m["template_key"] for m in msgs].count("flow:nudge") == 1 and msgs[-1]["template_key"] == "flow:buyer_q_area"
    _age(db, num, 30)                                               # a day later, still nothing
    with wa.test_request_context():
        WF.followups(db, wa.config)
        WF.followups(db, wa.config)
    msgs = db.all("SELECT m.* FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE c.phone = ? AND "
                  "m.direction = 'out' ORDER BY m.id", ("+" + num,))
    keys = [m["template_key"] for m in msgs]
    assert keys.count("details_pending_direct") == 1                # they had shared a detail
    assert "owning a salon with us" in msgs[-1]["body"] and "+91 90148 17273" in msgs[-1]["body"]


def test_no_follow_up_after_stop_or_when_finished(wa, db):
    a = "919300770012"
    send(wa, db, a, MORE, referral={"source_type": "ad", "headline": "Invest in a salon business", "ctwa_clid": "s"})
    tap(wa, db, a, "buyer_menu", "Share requirements")
    send(wa, db, a, "STOP")
    b = "919300770013"
    send(wa, db, b, MORE, referral={"source_type": "ad", "headline": "Invest in a salon business", "ctwa_clid": "t"})
    tap(wa, db, b, "buyer_menu", "Talk to my advisor")             # finished: call-back booked
    c = "919300770014"
    send(wa, db, c, "beautician course fees", name="Neha")         # academy inquiry, saw the menu, went quiet
    for n in (a, b, c):
        _age(db, n, 30)
    with wa.test_request_context():
        WF.followups(db, wa.config)
    def keys(n):
        return [m["template_key"] for m in db.all("SELECT m.template_key FROM messages m JOIN conversations c ON "
                                                  "c.id = m.conversation_id WHERE c.phone = ? AND m.direction = 'out'",
                                                  ("+" + n,))]
    assert "enquiry_followup_direct" not in keys(a) and "enquiry_followup_direct" not in keys(b)
    assert keys(c).count("enquiry_followup_direct") == 1           # inquiry: contact made, template from the advisor


def test_another_business_auto_reply_is_never_answered(wa, db):
    num = "919300770020"
    out = send(wa, db, num, "Hi, thanks for contacting us. We've received your message please wait for some time . "
                            "our team will be contact you.")
    assert out == []                                                   # no reply, no call-back booked, no loop
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE title LIKE 'Asked for a call on WhatsApp%'") == 0


def test_runaway_conversation_is_paused_and_flagged(wa, db):
    num = "919300770021"
    send(wa, db, num, "i want to sell my salon", name="Loop")
    for i in range(14):
        send(wa, db, num, "menu")
    n = db.scalar("SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE c.phone = ? "
                  "AND m.direction = 'out' AND m.template_key LIKE 'flow:%'", ("+" + num,))
    assert n <= WF.MAX_AUTO_PER_HOUR
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE title LIKE 'Check this WhatsApp chat%'") == 1


def test_short_answers_like_salon_owner_are_understood(wa, db):
    assert send(wa, db, "919300770022", "🏢 Salon Owner", name="Owner")[-1]["template_key"] == "flow:seller_menu"
    assert send(wa, db, "919300770023", "Investor", name="Inv")[-1]["template_key"] == "flow:buyer_menu"


def test_an_answer_that_differs_from_the_record_becomes_a_review_task(wa, db):
    admin = user(db, "admin@t.test")
    bid = B.create_lead(db, admin, {"full_name": "Kiran", "phone": "9300770024", "city": "Hyderabad",
                                    "source": "meta_lead", "consent_contact": "1", "all_in_max": "25L",
                                    "owner_id": str(user(db, "buyer@t.test")["id"])})["opportunity_id"]
    send(wa, db, "919300770024", "menu")
    tap(wa, db, "919300770024", "buyer_menu", "Share requirements")
    send(wa, db, "919300770024", "Hyderabad")
    send(wa, db, "919300770024", "Madhapur")
    send(wa, db, "919300770024", "50 lakhs")
    assert B.load_mandate(db, B.load(db, bid)["mandate_id"])["all_in_max"] == 2500000      # not overwritten
    t = db.one("SELECT * FROM tasks WHERE entity_id = ? AND title LIKE 'Review a WhatsApp answer — Budget%'", (bid,))
    assert t and t["assignee_id"] == user(db, "buyer@t.test")["id"] and "50 lakhs" in t["title"]


def test_new_sample_sentences_reach_intents_already_saved(wa, db):
    WI.ensure(db)
    db.execute("UPDATE wa_intents SET utterances = 'sell my salon' WHERE key = 'sell_salon'")
    db.execute("DELETE FROM automation_settings WHERE key = 'intents_topup_v3'")
    db.execute("DELETE FROM wa_intents WHERE key = 'is_investor'")
    WI.ensure(db)
    u = db.scalar("SELECT utterances FROM wa_intents WHERE key = 'sell_salon'").splitlines()
    assert u[0] == "sell my salon" and "salon owner" in u and len(u) == len(set(x.lower() for x in u))
    assert db.scalar("SELECT category FROM wa_intents WHERE key = 'is_investor'") == "buyer"        # new intent added
