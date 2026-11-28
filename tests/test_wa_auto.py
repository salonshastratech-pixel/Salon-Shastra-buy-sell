"""WhatsApp automation: after every call, at every stage, welcome / reminders / nudges, marketing opt-in, Meta
standing, and bulk sending to thousands of people within Meta's daily limit. All through the company API number,
signed by the record's person with their direct number. Test mode: nothing leaves the server."""
import json
from datetime import timedelta

import pytest

from conftest import user

from teamos import messaging
from teamos.domain import buyers as B
from teamos.domain import inbox as I
from teamos.domain import wa_auto as W
from teamos.timeutil import now_iso, now_utc, to_iso


@pytest.fixture
def auto(app, db):
    app.config["AUTO_WHATSAPP"] = True
    db.execute("UPDATE users SET wa_number = '+919014817273' WHERE email = 'buyer@t.test'")
    return app


def _lead(db, phone="9300330001", name="Ravi Kumar", owner="buyer@t.test"):
    admin = user(db, "admin@t.test")
    return B.create_lead(db, admin, {"full_name": name, "phone": phone, "city": "Hyderabad", "source": "meta_lead",
                                     "consent_contact": "1", "owner_id": str(user(db, owner)["id"])})["opportunity_id"]


def _out(db, opp_id):
    phone = db.scalar("SELECT c.phone_normalized FROM contacts c JOIN opportunities o ON o.contact_id = c.id "
                      "WHERE o.id = ?", (opp_id,))
    return db.all("SELECT m.* FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE c.phone = ? AND "
                  "m.direction = 'out' ORDER BY m.id", (phone,))


def test_missed_call_sends_the_callers_name_and_direct_number_once_a_day(auto, db, login):
    bid = _lead(db)
    c = login("buyer@t.test")
    page = c.post(f"/buyers/{bid}/call", {"outcome": "no_answer", "note": ""}, follow_redirects=True).data.decode()
    out = _out(db, bid)
    assert len(out) == 1 and out[0]["template_key"] == "missed_call_direct"
    assert "this is Harika" in out[0]["body"] and "+91 90148 17273" in out[0]["body"]
    assert "WhatsApp sent automatically" in page
    assert "Call-back request" not in page.split('id="quick"', 1)[-1][:3000]      # not offered again by hand
    c.post(f"/buyers/{bid}/call", {"outcome": "busy", "note": ""})
    assert len(_out(db, bid)) == 1                                                  # not repeated the same day


def test_connected_thanks_then_stage_message_and_nothing_for_do_not_contact(auto, db, login):
    bid = _lead(db, "9300330002")
    c = login("buyer@t.test")
    c.post(f"/buyers/{bid}/call", {"outcome": "connected", "note": "Good chat", "next_title": "Call back",
                                   "next_due": "2030-01-01T11:00"})
    out = _out(db, bid)
    assert [m["template_key"] for m in out] == ["thanks_direct_buyer", "form_link_direct"]   # thanks + their form
    assert "/f/i/" not in out[1]["body"] and "+91 90148 17273" in out[1]["body"]           # link never stored
    # a stage change sends that stage's message
    harika = user(db, "buyer@t.test")
    db.execute("UPDATE opportunities SET stage = 'qualified_shortlist' WHERE id = ?", (bid,))
    with auto.test_request_context():
        r = W.stage_changed(db, harika, bid, "qualified_shortlist")
        assert r["status"] == "sent" and _out(db, bid)[-1]["template_key"] == "shortlist_update_direct"
        assert W.stage_changed(db, harika, bid, "qualified_shortlist")["status"] == "skipped"   # once a month at most
    dnc = _lead(db, "9300330003", "Mohan")
    c.post(f"/buyers/{dnc}/call", {"outcome": "do_not_contact", "note": "asked"})
    assert _out(db, dnc) == []


def test_every_stage_has_a_message():
    m = W._stage_messages()
    for side, stages in (("seller", ["form_received", "verification_pending", "listing_approved", "active_matching",
                                     "negotiation", "handover", "nurture"]),
                         ("buyer", ["form_received", "funding_review", "qualified_shortlist", "shortlist_shared",
                                    "viewing_offer", "transaction", "nurture"])):
        for st in stages:
            assert m[side].get(st), (side, st)


def test_waits_for_go_live_outside_tests(auto, db):
    auto.config["TESTING"] = False
    try:
        with auto.test_request_context():
            assert not W.enabled(db, W.AFTER_CALL)                 # test-only WhatsApp: nothing automatic
            auto.config["AUTO_WHATSAPP_REHEARSAL"] = True
            assert W.enabled(db, W.AFTER_CALL)                     # the local QA copy rehearses
    finally:
        auto.config["TESTING"] = True


def test_paused_automation_sends_nothing(auto, db, login):
    db.execute("INSERT INTO automation_settings (key, enabled) VALUES ('wa_after_call', 0)")
    bid = _lead(db, "9300330004")
    login("buyer@t.test").post(f"/buyers/{bid}/call", {"outcome": "no_answer", "note": ""})
    assert _out(db, bid) == []


def test_new_leads_welcomed_visits_reminded(auto, db):
    bid = _lead(db, "9300330005")
    with auto.test_request_context():
        W.nudges(db, auto.config)
    out = _out(db, bid)
    assert [m["template_key"] for m in out] == ["welcome_direct"] and "+91 90148 17273" in out[0]["body"]
    old = _lead(db, "9300330006", "Old Lead")
    db.execute("UPDATE opportunities SET created_at = ? WHERE id = ?", (to_iso(now_utc() - timedelta(days=30)), old))
    harika = user(db, "buyer@t.test")
    db.insert("tasks", {"title": "Salon visit", "task_type": "visit", "status": "open", "priority": "normal",
                        "assignee_id": harika["id"], "entity_type": "opportunity", "entity_id": old,
                        "due_at": to_iso(now_utc() + timedelta(hours=20)), "created_at": now_iso(),
                        "updated_at": now_iso()})
    with auto.test_request_context():
        W.nudges(db, auto.config)
        W.nudges(db, auto.config)
    keys = [m["template_key"] for m in _out(db, old)]
    assert keys == ["visit_reminder_direct"]                # old lead not welcomed; reminder sent once
    assert len(_out(db, bid)) == 1


def test_updates_reply_and_call_tick_grant_marketing_consent(auto, db, login):
    bid = _lead(db, "9300330007")
    cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (bid,))
    with auto.test_request_context():
        I.record_inbound(db, "919300330007", "UPDATES", "wamid.up1")
    assert I._latest(db, cid, "marketing")["granted"] == 1
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_id = ? AND title LIKE 'Replied on WhatsApp%'", (bid,)) == 1
    b2 = _lead(db, "9300330008", "Sita")
    login("buyer@t.test").post(f"/buyers/{b2}/call", {"outcome": "connected", "note": "ok", "marketing_ok": "1",
                                                      "next_title": "Call", "next_due": "2030-01-01T11:00"})
    assert I._latest(db, db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (b2,)), "marketing")["granted"] == 1


def _many(db, n, start=9400000000):
    owner = user(db, "buyer@t.test")["id"]
    now = now_iso()
    for i in range(n):
        cid = db.insert("contacts", {"full_name": f"Investor {i}", "phone_normalized": f"+91{start + i}",
                                     "city": "Hyderabad", "created_at": now, "updated_at": now})
        db.insert("opportunities", {"ref_code": f"B-T{i}", "kind": "buyer", "contact_id": cid, "stage": "nurture",
                                    "status": "holding", "primary_owner_id": owner, "source": "import",
                                    "created_at": now, "updated_at": now})
        db.insert("contact_consents", {"contact_id": cid, "purpose": "marketing", "channel": "any", "granted": 1,
                                       "source": "test", "captured_at": now})


def test_bulk_thousands_within_metas_daily_limit_and_resumes(app, db, login):
    _many(db, 300)
    admin = login("admin@t.test")
    r = admin.post("/inbox/batches", {"action": "count", "audience": "custom", "f_kind": "buyer", "f_status": "holding",
                                      "f_city": "hyderabad"})
    assert "300 people" in r.data.decode()
    r = admin.post("/inbox/batches", {"action": "draft", "name": "Franchise invite", "template_key": "franchise_invite",
                                      "audience": "custom", "f_kind": "buyer", "f_status": "holding",
                                      "var_area": "Hyderabad"})
    bid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    page = admin.get(f"/inbox/batches/{bid}").data.decode()
    assert "300" in page and "₹264" in page and "250 people a day" in page
    admin.post(f"/inbox/batches/{bid}", {"action": "approve"})
    admin.post(f"/inbox/batches/{bid}", {"action": "send"})
    c = json.loads(db.scalar("SELECT counts FROM batches WHERE id = ?", (bid,)))
    assert c["sent"] == 250 and c["state"] == "waiting" and "daily limit" in c["why"]
    assert db.scalar("SELECT status FROM batches WHERE id = ?", (bid,)) == "approved"
    body = db.scalar("SELECT body FROM messages WHERE batch_id = ? LIMIT 1", (bid,))
    assert body.startswith("Hello Investor") and "Hyderabad" in body
    # next day the 10-minute job carries on by itself
    db.execute("UPDATE messages SET created_at = ? WHERE batch_id = ?", (to_iso(now_utc() - timedelta(hours=25)), bid))
    with app.test_request_context():
        I.resume_batches(db)
    c = json.loads(db.scalar("SELECT counts FROM batches WHERE id = ?", (bid,)))
    assert c["sent"] == 300 and c["state"] == "done" and db.scalar("SELECT status FROM batches WHERE id = ?", (bid,)) == "sent"


def test_bulk_follows_the_tier_meta_reports(app, db, login):
    messaging.save_standing(db, {"tier": "TIER_10K", "quality": "GREEN", "verification": "verified",
                                 "checked_at": now_iso()})
    assert messaging.daily_cap(db) == 10000
    page = login("admin@t.test").get("/inbox/batches").data.decode()
    assert "10,000 people a day" in page and "High" in page


def test_marketing_batch_skips_people_without_marketing_consent(app, db, login):
    bid0 = _lead(db, "9300330009")            # contact consent only
    admin = login("admin@t.test")
    r = admin.post("/inbox/batches", {"action": "draft", "name": "x", "template_key": "seller_valuation_invite",
                                      "audience": "custom", "f_kind": "buyer"})
    bid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    s = I.batch_summary(db, bid)
    assert s["total"] == 1 and s["eligible_now"] == 0 and s["no_consent"] == 1 and bid0


def test_admin_enters_the_daily_limit_when_meta_does_not_report_it(app, db, login):
    messaging.save_standing(db, {"tier": None, "quality": "GREEN", "verification": "verified", "checked_at": now_iso()})
    assert messaging.daily_cap(db) == 250
    admin = login("admin@t.test")
    page = admin.get("/admin/whatsapp").data.decode()
    assert "Messaging limit" in page and 'value="wa_limit"' in page
    admin.post("/admin/integrations", {"action": "wa_limit", "tier": "TIER_2K"})
    assert messaging.daily_cap(db) == 2000
    assert "2,000 people a day (entered from WhatsApp Manager)" in admin.get("/inbox/batches").data.decode()
    assert 'value="wa_limit"' not in admin.get("/inbox/batches").data.decode()          # only on Integrations
    admin.post("/admin/integrations", {"action": "wa_limit", "tier": "TIER_BOGUS"})
    assert messaging.daily_cap(db) == 2000
    messaging.save_standing(db, {"tier": "TIER_10K", "checked_at": now_iso()})       # Meta's own figure wins
    assert messaging.daily_cap(db) == 10000


def test_unfilled_form_is_reminded_with_a_fresh_link_at_most_three_times(auto, db, login):
    bid = _lead(db, "9300330010")
    c = login("buyer@t.test")
    c.post(f"/buyers/{bid}/call", {"outcome": "connected", "note": "ok", "next_title": "Call", "next_due": "2030-01-01T11:00"})
    assert db.scalar("SELECT COUNT(*) FROM form_invitations WHERE opportunity_id = ? AND status = 'sent'", (bid,)) == 1
    for n in range(1, 5):          # four rounds, two days apart: three reminders, then it stops
        db.execute("UPDATE form_invitations SET created_at = ? WHERE opportunity_id = ?",
                   (to_iso(now_utc() - timedelta(days=3)), bid))
        db.execute("UPDATE messages SET created_at = ? WHERE created_at > ?",
                   (to_iso(now_utc() - timedelta(days=2, hours=n)), to_iso(now_utc() - timedelta(days=1))))
        with auto.test_request_context():
            W.nudges(db, auto.config)
    keys = [m["template_key"] for m in _out(db, bid)]
    assert keys.count("form_reminder_direct") == 3
    rem = next(m for m in _out(db, bid) if m["template_key"] == "form_reminder_direct")
    assert "answers so far are saved" in rem["body"] and "+91 90148 17273" in rem["body"]
    assert db.scalar("SELECT COUNT(*) FROM form_invitations WHERE opportunity_id = ? AND status IN "
                     "('sent','opened','started')", (bid,)) == 1                         # only the newest link works


def test_spoken_to_but_never_sent_the_form_gets_it(auto, db):
    bid = _lead(db, "9300330011")
    db.execute("UPDATE opportunities SET stage = 'connected', last_contact_at = ? WHERE id = ?",
               (to_iso(now_utc() - timedelta(hours=5)), bid))
    db.execute("UPDATE opportunities SET created_at = ? WHERE id = ?", (to_iso(now_utc() - timedelta(days=3)), bid))
    with auto.test_request_context():
        W.nudges(db, auto.config)
    assert [m["template_key"] for m in _out(db, bid)] == ["form_link_direct"]
    db.execute("UPDATE form_invitations SET status = 'submitted' WHERE opportunity_id = ?", (bid,))
    db.execute("UPDATE form_invitations SET created_at = ? WHERE opportunity_id = ?",
               (to_iso(now_utc() - timedelta(days=4)), bid))
    with auto.test_request_context():
        W.nudges(db, auto.config)
    assert len(_out(db, bid)) == 1                                                       # filled: no reminders


def test_the_person_responsible_for_the_call_back_gives_their_number(auto, db, login):
    db.execute("UPDATE users SET wa_number = '+919490053303' WHERE email = 'seller@t.test'")
    bid = _lead(db, "9300330012")
    shaheen = user(db, "seller@t.test")
    c = login("buyer@t.test")
    c.post(f"/buyers/{bid}/call", {"outcome": "callback_requested", "note": "after 5", "next_title": "Call back",
                                   "next_due": "2030-01-01T17:00"})
    db.execute("UPDATE tasks SET assignee_id = ? WHERE entity_id = ? AND status = 'open'", (shaheen["id"], bid))
    db.execute("DELETE FROM messages")
    c.post(f"/buyers/{bid}/call", {"outcome": "callback_requested", "note": "after 6"})
    m = _out(db, bid)[-1]
    assert m["template_key"] == "callback_confirm_direct"
    assert "this is Shaheen" in m["body"] and "+91 94900 53303" in m["body"]


def test_every_automated_message_has_a_version_with_the_direct_number():
    for base, direct in W.DIRECT.items():
        body = messaging.TEMPLATES[direct][2]
        assert "{phone}" in body and "STOP" in body, direct
