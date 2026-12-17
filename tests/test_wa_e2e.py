"""End-to-end: the whole WhatsApp module through real, signed Meta webhook calls — a stranger becomes a lead and shares
their details inside WhatsApp, a salon owner and a job seeker do the same, delivery ticks and Meta's errors, STOP in
the middle of a flow, templates re-checked with Meta every hour, Meta's own category in the cost estimates, and the
automatic messages after a call. Test mode: nothing leaves the server (mock provider)."""
import hashlib
import hmac
import json
from datetime import timedelta

import pytest

from conftest import user

from teamos import jobs, messaging
from teamos import meta_templates as MT
from teamos.domain import buyers as B
from teamos.domain import inbox as I
from teamos.domain import wa_flows as WF
from teamos.timeutil import now_utc, to_iso

SECRET = b"e2e-secret"


@pytest.fixture
def wa(app, db, monkeypatch):
    app.config.update(AUTO_WHATSAPP=True, WHATSAPP_APP_SECRET=SECRET.decode())
    db.execute("UPDATE users SET wa_number = '+919014817273' WHERE email = 'buyer@t.test'")
    db.execute("UPDATE users SET wa_number = '+919490053303' WHERE email = 'seller@t.test'")
    monkeypatch.setattr(WF, "after_hours", lambda at=None: False)
    return app


class Phone:
    """One prospect's WhatsApp, talking to us through the real webhook endpoint."""
    n = 0

    def __init__(self, app, db, number, name):
        self.app, self.db, self.number, self.name = app, db, number, name
        self.c = app.test_client()

    def _post(self, msg):
        Phone.n += 1
        msg = {"from": self.number, "id": f"wamid.e2e{Phone.n}", "timestamp": "1767000000", **msg}
        body = {"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": "PN1"},
                                                  "contacts": [{"wa_id": self.number, "profile": {"name": self.name}}],
                                                  "messages": [msg]}}]}]}
        raw = json.dumps(body).encode()
        sig = "sha256=" + hmac.new(SECRET, raw, hashlib.sha256).hexdigest()
        r = self.c.post("/webhooks/whatsapp", data=raw, headers={"X-Hub-Signature-256": sig,
                                                                 "Content-Type": "application/json"})
        assert r.status_code == 200
        return self.last()

    def say(self, text):
        return self._post({"type": "text", "text": {"body": text}})

    def tap(self, step_key, label):
        st = WF.step(self.db, step_key)
        i = next(i for i, o in enumerate(st["opts"]) if o["label"] == label)
        kind = "button_reply" if st["style"] == "buttons" else "list_reply"
        return self._post({"type": "interactive", "interactive": {"type": kind, kind: {"id": f"f:{step_key}:{i}",
                                                                                         "title": label}}})

    def inbox(self):
        return self.db.all("SELECT m.* FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE "
                           "c.phone = ? AND m.direction = 'out' ORDER BY m.id", ("+" + self.number,))

    def last(self):
        out = self.inbox()
        return out[-1] if out else None

    def status(self, wamid, status, errors=None):
        st = {"id": wamid, "status": status, "recipient_id": self.number}
        if errors:
            st["errors"] = errors
        body = {"entry": [{"changes": [{"value": {"statuses": [st]}}]}]}
        raw = json.dumps(body).encode()
        sig = "sha256=" + hmac.new(SECRET, raw, hashlib.sha256).hexdigest()
        assert self.c.post("/webhooks/whatsapp", data=raw, headers={"X-Hub-Signature-256": sig,
                                                                    "Content-Type": "application/json"}).status_code == 200


def _opp_of(db, number):
    return db.one("SELECT o.*, c.city, c.locality, c.full_name FROM opportunities o JOIN contacts c ON c.id = "
                  "o.contact_id WHERE c.phone_normalized = ?", ("+" + number,))


def _notes(db, opp_id):
    return [r["body"] for r in db.all("SELECT body FROM activities WHERE entity_type = 'opportunity' AND entity_id = ? "
                                      "ORDER BY id", (opp_id,))]


def test_stranger_becomes_an_investor_lead_and_shares_requirements_in_whatsapp(wa, db):
    ravi = Phone(wa, db, "919300550001", "Ravi Kumar")
    assert ravi.say("Hi").get("template_key") == "flow:start"
    menu = ravi.tap("start", "Invest in / buy a salon")
    assert menu["template_key"] == "flow:buyer_menu" and "Share requirements" in menu["body"]
    opp = _opp_of(db, "919300550001")
    assert opp["kind"] == "buyer" and opp["source"] == "whatsapp" and opp["full_name"] == "Ravi Kumar"
    assert ravi.tap("buyer_menu", "Share requirements")["template_key"] == "flow:buyer_q_city"
    assert ravi.say("Hyderabad")["template_key"] == "flow:buyer_q_area"
    assert ravi.say("Kondapur, Gachibowli")["template_key"] == "flow:buyer_q_budget"
    assert ravi.say("40 lakh")["template_key"] == "flow:buyer_q_when"
    thanks = ravi.say("In 3 months")
    assert thanks["template_key"] == "flow:details_thanks" and "Ravi" in thanks["body"]
    opp = _opp_of(db, "919300550001")
    assert opp["city"] == "Hyderabad" and opp["locality"] == "Kondapur"       # empty fields filled, nothing overwritten
    notes = _notes(db, opp["id"])
    for n in ("City: Hyderabad", "Area / locality: Kondapur, Gachibowli", "Budget: 40 lakh", "Timeline: In 3 months"):
        assert any(n in x for x in notes), n
    owner = opp["primary_owner_id"]
    assert db.scalar("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND title LIKE '%shared their details on "
                     "WhatsApp%'", (owner,)) == 1
    # after the questions, a normal message is not taken as an answer
    n = len(ravi.inbox())
    ravi.say("Is there anything in Madhapur?")
    assert len(ravi.inbox()) == n
    # delivery ticks and Meta's errors in plain words
    sent = ravi.inbox()[-1]
    ravi.status(sent["provider_message_id"], "delivered")
    ravi.status(sent["provider_message_id"], "read")
    assert db.scalar("SELECT status FROM messages WHERE id = ?", (sent["id"],)) == "read"
    first = ravi.inbox()[0]
    ravi.status(first["provider_message_id"], "failed", [{"code": 131049, "title": "ecosystem"}])
    err = db.scalar("SELECT error FROM messages WHERE id = ?", (first["id"],))
    assert "many marketing messages" in err and "131049" in err


def test_salon_owner_shares_salon_details_and_placeholders_are_filled(wa, db):
    asha = Phone(wa, db, "919300550002", "Asha")
    asha.say("hello")
    asha.tap("start", "Sell my salon / partner")
    assert asha.tap("seller_menu", "Share salon details")["template_key"] == "flow:seller_q_salon"
    asha.say("Glow Unisex Salon")
    asha.say("Kondapur, Hyderabad")
    asha.say("skip")                                                                 # price: skipped
    assert asha.say("this month")["template_key"] == "flow:details_thanks"
    opp = _opp_of(db, "919300550002")
    biz = db.one("SELECT * FROM salon_businesses WHERE id = ?", (opp["business_id"],))
    assert biz["name"] == "Glow Unisex Salon" and biz["locality"] == "Kondapur" and biz["city"] == "Hyderabad"
    notes = _notes(db, opp["id"])
    assert any("Salon name: Glow Unisex Salon" in x for x in notes)
    assert not any("Expected price" in x for x in notes)
    assert any("Timeline: this month" in x for x in notes)


def test_existing_data_is_never_overwritten_by_an_answer(wa, db):
    admin = user(db, "admin@t.test")
    bid = B.create_lead(db, admin, {"full_name": "Sita Rao", "phone": "9300550003", "city": "Pune",
                                    "source": "meta_lead", "consent_contact": "1",
                                    "owner_id": str(user(db, "buyer@t.test")["id"])})["opportunity_id"]
    sita = Phone(wa, db, "919300550003", "Sita")
    sita.say("menu")
    sita.tap("buyer_menu", "Share requirements")
    sita.say("Hyderabad")
    assert db.scalar("SELECT c.city FROM contacts c JOIN opportunities o ON o.contact_id = c.id WHERE o.id = ?",
                     (bid,)) == "Pune"
    assert any("City: Hyderabad" in x for x in _notes(db, bid))                     # kept as a note for the team


def test_job_seeker_answers_go_on_the_staff_candidate(wa, db):
    raj = Phone(wa, db, "919300550004", "Raj")
    raj.say("hi")
    raj.tap("start", "Looking for a job")
    assert raj.tap("job_menu", "Quick details")["template_key"] == "flow:job_q_role"
    raj.say("Men's barber")
    assert raj.say("5 years, Ameerpet")["template_key"] == "flow:details_thanks"
    c = db.one("SELECT * FROM staff_candidates WHERE phone_normalized = '+919300550004'")
    assert c["role"] == "male_hair" and c["experience_years"] == 5 and c["area"] == "Ameerpet"
    assert c["city"] == "Hyderabad" and c["source"] == "whatsapp"


def test_stop_in_the_middle_of_a_flow_stops_everything(wa, db):
    p = Phone(wa, db, "919300550005", "Kiran")
    p.say("hi")
    p.tap("start", "Invest in / buy a salon")
    p.tap("buyer_menu", "Share requirements")
    p.say("STOP")
    n = len(p.inbox())
    p.say("Hyderabad")
    p.say("menu")
    assert len(p.inbox()) == n                                     # nothing more after the opt-out confirmation
    assert p.last()["template_key"] == "optout_confirm"


def test_an_old_question_is_not_answered_a_day_later(wa, db):
    p = Phone(wa, db, "919300550006", "Meena")
    p.say("hi")
    p.tap("start", "Invest in / buy a salon")
    p.tap("buyer_menu", "Share requirements")
    db.execute("UPDATE conversations SET flow_at = ? WHERE phone = '+919300550006'",
               (to_iso(now_utc() - timedelta(hours=30)),))
    opp = _opp_of(db, "919300550006")
    p.say("Bangalore")
    assert not any("City: Bangalore" in x for x in _notes(db, opp["id"]))


def test_templates_are_rechecked_with_meta_every_hour_and_rejections_reported(wa, db, monkeypatch):
    wa.config.update(WHATSAPP_BUSINESS_ACCOUNT_ID="WABA", WHATSAPP_ACCESS_TOKEN="tok")
    I.ensure_templates(db)
    meta = [{"name": "callback_request", "status": "APPROVED", "language": "en", "category": "MARKETING",
             "components": [{"type": "BODY", "text": MT.to_meta(messaging.TEMPLATES["callback_request"][2])[0]}]},
            {"name": "next_steps", "status": "REJECTED", "language": "en", "category": "UTILITY",
             "components": [{"type": "BODY", "text": "x"}]}]
    monkeypatch.setattr(MT, "fetch_meta_templates", lambda cfg: meta)
    with wa.test_request_context():
        out = jobs.wa_templates_check(db, {})
    assert "1 approved" in out and "1 rejected" in out
    assert db.scalar("SELECT status FROM message_templates WHERE key = 'callback_request'") == "provider_approved"
    admin = user(db, "admin@t.test")["id"]
    assert db.scalar("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND title LIKE '%rejected the WhatsApp "
                     "template%'", (admin,)) == 1
    with wa.test_request_context():
        jobs.wa_templates_check(db, {})                            # told once, not every hour
    assert db.scalar("SELECT COUNT(*) FROM notifications WHERE title LIKE '%rejected the WhatsApp template%'") == 1


def test_cost_estimate_follows_metas_own_category(wa, db, login):
    I.ensure_templates(db)
    db.execute("UPDATE message_templates SET meta_category = 'MARKETING' WHERE key = 'enquiry_ack'")
    admin_u = user(db, "admin@t.test")
    oid = B.create_lead(db, admin_u, {"full_name": "Cost Check", "phone": "9300550007", "city": "Hyderabad",
                                      "source": "meta_lead", "consent_contact": "1",
                                      "owner_id": str(user(db, "buyer@t.test")["id"])})["opportunity_id"]
    from teamos.timeutil import now_iso
    db.insert("contact_consents", {"contact_id": db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (oid,)),
                                   "purpose": "marketing", "channel": "whatsapp", "granted": 1, "source": "test",
                                   "captured_at": now_iso()})       # Meta calls it marketing: needs updates opt-in
    admin = login("admin@t.test")
    r = admin.post("/inbox/batches", {"action": "draft", "name": "x", "template_key": "enquiry_ack",
                                      "audience": "custom", "f_kind": "buyer"})
    bid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    s = I.batch_summary(db, bid)
    assert s["eligible_now"] == 1 and s["cost"] == 1            # ₹0.88 (marketing), not ₹0.13
    assert "Meta bills it as marketing" in admin.get("/admin/templates").data.decode()


def test_admin_makes_a_question_step_in_the_panel(wa, db, login):
    admin = login("admin@t.test")
    WF.ensure_steps(db)
    sid = db.scalar("SELECT id FROM wa_flow_steps WHERE key = 'buyer_q_budget'")
    r = admin.post(f"/admin/wa-flows/step/{sid}", {"title": "Q: budget", "body": "Your budget, {name}?",
                                                   "style": "question", "save_to": "budget",
                                                   "next_key": "details_thanks", "is_active": "1"})
    assert r.status_code == 302
    st = WF.step(db, "buyer_q_budget")
    assert st["save_to"] == "budget" and st["next_key"] == "details_thanks" and st["style"] == "none"
    assert st["updated_by"]                                          # an admin's edit is never reset by an update
    WF.ensure_steps(db)
    assert WF.step(db, "buyer_q_budget")["body"] == "Your budget, {name}?"
    page = admin.get("/admin/wa-flows/").data.decode()
    assert "Saves their reply as <strong>Budget</strong>" in page
    bad = admin.post(f"/admin/wa-flows/step/{sid}", {"title": "x", "body": "x", "style": "question", "save_to": "",
                                                     "is_active": "1"}, follow_redirects=True).data.decode()
    assert "Choose what their answer is saved as" in bad


def test_a_lead_from_a_click_to_whatsapp_ad_gets_their_menu_on_the_first_message(wa, db):
    admin = user(db, "admin@t.test")
    bid = B.create_lead(db, admin, {"full_name": "Ad Lead", "phone": "9300550008", "city": "Hyderabad",
                                    "source": "meta_lead", "consent_contact": "1",
                                    "owner_id": str(user(db, "buyer@t.test")["id"])})["opportunity_id"]
    p = Phone(wa, db, "919300550008", "Ad Lead")
    assert p.say("Hello! Can I get more info on this?")["template_key"] == "flow:buyer_menu"
    n = len(p.inbox())
    p.say("When can we talk about Kondapur?")                       # later questions wait for the team
    assert len(p.inbox()) == n
    p.say("yes")                                                     # one call task, not two
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_id = ? AND status = 'open' AND (title LIKE 'Replied on "
                     "WhatsApp%' OR title LIKE 'Asked for a call%')", (bid,)) == 1


def test_seminar_ad_lead_gets_the_seminar_details_and_lands_in_the_academy(wa, db):
    from teamos.domain import academy as A
    A.ensure_seminar(db)                       # the 15 Dec 2026 masterclass, moved into the future (date-proof)
    db.execute("UPDATE academy_batches SET start_date = REPLACE(start_date, '2026', '2030'), "
               "starts_at = REPLACE(starts_at, '2026', '2030')")
    meena = Phone(wa, db, "919300550091", "Meena")
    got = meena.say("Hi mam I want to join an online seminar")
    assert got["template_key"] == "flow:seminar_info"
    assert "Mummy Mask Facial" in got["body"] and "₹499" in got["body"] and "Dec" in got["body"]
    assert "Online" in got["body"] and "e-certificate" in got["body"]
    assert "78939 30002" in got["body"] and "Register now" in got["body"]
    lead = db.one("SELECT * FROM academy_leads WHERE phone_normalized = '+919300550091'")
    assert lead, "the seminar enquiry becomes an Academy lead"
    asked = meena.tap("seminar_info", "Register now")              # the Cashfree payment link, then "paid?"
    assert asked["template_key"] == "flow:seminar_paid_q"
    assert any("payments.cashfree.com/forms/zionseminar" in (m["body"] or "") for m in meena.inbox())


def test_more_info_strangers_can_pick_the_seminar_from_the_first_menu(wa, db):
    ravi = Phone(wa, db, "919300550092", "Ravi")
    assert ravi.say("Can I get more info on this?")["template_key"] == "flow:start"
    assert WF.step(db, "start")["opts"][4]["label"] == "Seminar & workshops"
    assert ravi.tap("start", "Seminar & workshops")["template_key"] == "flow:seminar_info"
    assert db.scalar("SELECT COUNT(*) FROM academy_leads WHERE phone_normalized = '+919300550092'") == 1


def test_a_seminar_ad_opens_the_seminar_step():
    from teamos.domain import wa_intents as WI
    assert WI.ad_step({"headline": "Mummy Mask Facial seminar — ₹499"}) == "seminar_info"
    assert WI.ad_step({"headline": "Own a profitable salon"}) is None
