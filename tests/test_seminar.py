"""Seminars / masterclasses: the WhatsApp flow (details, questions, Register now with the payment link), the seminar
lead in the Academy, the confirmation on enrolment, reminders with the joining link and the thank-you; plus delivery
receipts that arrive before the sent message is saved."""
import json
from datetime import datetime, timedelta

from conftest import user
from test_wa_e2e import Phone, SECRET, wa  # noqa: F401 — the WhatsApp fixture and fake phone

from teamos.domain import academy as A
from teamos.domain import inbox as I
from teamos.domain import wa_flows as WF
from teamos.timeutil import IST, now_iso, now_utc, to_iso


def _seminar(app, db, days=3, hour="11:00", join=None, pay=None):
    """The masterclass course with one session `days` from now."""
    admin = user(db, "admin@t.test")
    cid = A.ensure_seminar(db)
    start = (datetime.now(IST) + timedelta(days=days)).date().isoformat()
    db.execute("UPDATE academy_batches SET status = 'cancelled' WHERE course_id = ?", (cid,))
    with app.test_request_context():
        bid = A.save_batch(db, admin, None, {"course_id": str(cid), "start_date": start, "start_time": hour or "",
                                             "join_link": join or "", "pay_link": pay or "", "name": "Test session"})
    return cid, bid


def _lead(db, number):
    return db.one("SELECT * FROM academy_leads WHERE phone_normalized = ?", ("+" + number,))


def test_the_masterclass_comes_with_its_cashfree_link(app, db):
    cid = A.ensure_seminar(db)
    rows = db.all("SELECT * FROM academy_batches WHERE course_id = ?", (cid,))
    assert len(rows) == 1 and rows[0]["start_date"] == "2026-12-15" and rows[0]["starts_at"] == "2026-12-15T08:30:00Z"
    assert rows[0]["join_link"].startswith("https://chat.whatsapp.com/Fcy91DfKUcdIknCIj3QddQ")
    db.execute("UPDATE academy_batches SET start_date = REPLACE(start_date, '2026', '2030'), "
               "starts_at = REPLACE(starts_at, '2026', '2030')")                        # always in the future
    assert A.next_seminar(db)["pay_link"] == "https://payments.cashfree.com/forms/zionseminar"
    assert A.seminar_dates(db) == "Sun 15 Dec, 02:00 PM"
    for d in ("2030-12-16", "2030-12-17"):                       # several sessions: they choose their day
        db.insert("academy_batches", {"course_id": cid, "name": d, "start_date": d, "status": "upcoming",
                                      "created_at": "2030-01-01T00:00:00Z", "updated_at": "2030-01-01T00:00:00Z"})
    assert A.seminar_dates(db) == "15, 16 or 17 Dec (choose your day)"


def test_seminar_questions_flow_answers_each_question(wa, db):
    _seminar(wa, db)
    p = Phone(wa, db, "919300660001", "Kavya")
    first = p.say("seminar")
    assert first["template_key"] == "flow:seminar_info" and "₹499" in first["body"]
    assert _lead(db, "919300660001")["course_id"] == A.ensure_seminar(db)
    assert p.tap("seminar_info", "Ask a question")["template_key"] == "flow:seminar_faq"
    fee = p.tap("seminar_faq", "Fee & payment")
    assert fee["template_key"] == "flow:seminar_fee" and "₹499" in fee["body"]
    p.tap("seminar_fee", "Another question")
    when = p.tap("seminar_faq", "Date & time")
    assert when["template_key"] == "flow:seminar_time" and "11:00 AM" in when["body"]
    assert p.tap("seminar_time", "Another question")["template_key"] == "flow:seminar_faq"
    assert p.tap("seminar_faq", "E-certificate")["template_key"] == "flow:seminar_cert"


def test_everyone_who_asks_gets_the_group_link_to_join(wa, db):
    A.ensure_seminar(db)
    db.execute("UPDATE academy_batches SET start_date = REPLACE(start_date, '2026', '2030'), "
               "starts_at = REPLACE(starts_at, '2026', '2030')")                        # always in the future
    p = Phone(wa, db, "919300660008", "Usha")
    p.say("seminar")
    p.tap("seminar_info", "Ask a question")
    p.tap("seminar_faq", "Date & time")
    p.tap("seminar_time", "Register now")
    assert [m for m in p.inbox() if "chat.whatsapp.com" in (m["body"] or "")]        # the group is open to all


def test_register_now_sends_the_link_asks_if_paid_and_yes_sends_the_joining_link(wa, db):
    _seminar(wa, db, pay="https://payments.example.test/masterclass", join="https://meet.example.test/abc")
    p = Phone(wa, db, "919300660002", "Divya")
    first = p.say("I want to join the mummy mask seminar")
    assert "Register & pay:* https://payments.example.test/masterclass" in first["body"]
    assert [o["label"] for o in WF.step(db, "seminar_info")["opts"]] == ["Register now", "Ask a question"]   # no call
    asked = p.tap("seminar_info", "Register now")
    assert asked["template_key"] == "flow:seminar_paid_q"
    assert any("https://payments.example.test/masterclass" in (m["body"] or "") for m in p.inbox()
               if m["template_key"] == "flow:text")
    assert not [m for m in p.inbox() if "meet.example.test" in (m["body"] or "")]     # not before they pay
    later = p.tap("seminar_paid_q", "Not yet")
    assert "https://payments.example.test/masterclass" in later["body"]
    got = p.tap("seminar_pay_later", "Yes, I've paid")
    assert "https://meet.example.test/abc" in got["body"] and "WhatsApp group" in got["body"]
    lead = _lead(db, "919300660002")
    assert lead["stage"] == "enrolled"
    assert db.scalar("SELECT COUNT(*) FROM academy_enrolments WHERE lead_id = ? AND status = 'active'",
                     (lead["id"],)) == 1
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'academy_lead' AND entity_id = ? AND title LIKE "
                     "'Seminar: says they paid%'", (lead["id"],)) == 1


def test_typing_paid_works_like_the_button(wa, db):
    _seminar(wa, db, pay="https://payments.example.test/m", join="https://meet.example.test/xyz")
    p = Phone(wa, db, "919300660009", "Kavya")
    p.say("seminar")
    p.tap("seminar_info", "Register now")
    got = p.say("payment done")
    assert "https://meet.example.test/xyz" in got["body"]


def test_register_now_without_a_link_books_a_call_back(wa, db):
    _seminar(wa, db)
    db.execute("UPDATE academy_batches SET pay_link = NULL")
    p = Phone(wa, db, "919300660003", "Rekha")
    p.say("seminar details")
    assert p.tap("seminar_info", "Register now")["template_key"] == "flow:callback_booked"


def test_paying_for_the_seminar_confirms_the_seat_on_whatsapp(wa, db, login):
    cid, bid = _seminar(wa, db)
    p = Phone(wa, db, "919300660004", "Sneha")
    p.say("masterclass")
    lead = _lead(db, "919300660004")
    login("admin@t.test").post(f"/academy/leads/{lead['id']}", {"action": "enrol", "batch_id": str(bid),
                                                                 "amount": "499", "mode": "upi"})
    out = [m for m in p.inbox() if m["template_key"] == "seminar_registered_direct"]
    assert out and "11:00 AM" in out[0]["body"] and "confirmed" in out[0]["body"]


def test_reminders_carry_the_joining_link_and_the_thank_you_follows(wa, db, login, monkeypatch):
    monkeypatch.setattr("teamos.domain.automations.quiet_now", lambda *a, **k: False)
    cid, bid = _seminar(wa, db, days=3, join="https://meet.example.test/abc")
    p = Phone(wa, db, "919300660005", "Meera")
    p.say("seminar")
    lead = _lead(db, "919300660005")
    login("admin@t.test").post(f"/academy/leads/{lead['id']}", {"action": "enrol", "batch_id": str(bid),
                                                                 "amount": "499", "mode": "upi"})
    start = now_utc() + timedelta(hours=25)            # tomorrow: no reminder yet (only the 2-hour one)
    db.execute("UPDATE academy_batches SET starts_at = ?, start_date = ? WHERE id = ?",
               (to_iso(start), start.astimezone(IST).date().isoformat(), bid))
    assert "seminar reminders 0" in A.seminar_nudges(db)
    db.execute("UPDATE messages SET created_at = ? WHERE direction = 'out'", (to_iso(now_utc() - timedelta(hours=25)),))
    start = now_utc() + timedelta(hours=1, minutes=30)   # 2 hours before: the reminder with the link
    db.execute("UPDATE academy_batches SET starts_at = ?, start_date = ? WHERE id = ?",
               (to_iso(start), start.astimezone(IST).date().isoformat(), bid))
    assert "seminar reminders 1" in A.seminar_nudges(db)
    assert "seminar reminders 0" in A.seminar_nudges(db)            # never twice
    rem = [m for m in p.inbox() if m["template_key"] == "seminar_reminder_direct"]
    assert rem and "https://meet.example.test/abc" in rem[0]["body"]
    db.execute("UPDATE messages SET created_at = ? WHERE direction = 'out'", (to_iso(now_utc() - timedelta(hours=25)),))
    start = now_utc() - timedelta(hours=4)               # after the class (next day): the thank-you
    db.execute("UPDATE academy_batches SET starts_at = ? WHERE id = ?", (to_iso(start), bid))
    assert "thank-yous 1" in A.seminar_nudges(db)
    assert [m for m in p.inbox() if m["template_key"] == "seminar_thanks_direct"]
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'academy_lead' AND entity_id = ? AND title LIKE "
                     "'%offer the devices%'", (lead["id"],)) == 1


def test_a_missing_joining_link_is_flagged_not_sent_without_it(wa, db, login, monkeypatch):
    monkeypatch.setattr("teamos.domain.automations.quiet_now", lambda *a, **k: False)
    cid, bid = _seminar(wa, db, days=3)
    p = Phone(wa, db, "919300660006", "Lata")
    p.say("seminar")
    lead = _lead(db, "919300660006")
    login("admin@t.test").post(f"/academy/leads/{lead['id']}", {"action": "enrol", "batch_id": str(bid),
                                                                 "amount": "499", "mode": "upi"})
    start = now_utc() + timedelta(hours=1, minutes=30)
    db.execute("UPDATE academy_batches SET starts_at = ?, start_date = ?, join_link = NULL WHERE id = ?",
               (to_iso(start), start.astimezone(IST).date().isoformat(), bid))
    assert "missing links flagged 1" in A.seminar_nudges(db)
    assert not [m for m in p.inbox() if m["template_key"] == "seminar_reminder_direct"]


def test_batch_page_saves_the_seminar_time_and_links(app, db, login):
    cid, bid = _seminar(app, db)
    c = login("admin@t.test")
    assert c.get(f"/academy/batches/{bid}").status_code == 200
    c.post("/academy/courses", {"action": "batch", "batch_id": str(bid), "course_id": str(cid),
                                "start_date": "2030-01-10", "start_time": "18:30", "name": "Jan session",
                                "join_link": "https://meet.example.test/x", "pay_link": "https://pay.example.test/y"})
    b = db.one("SELECT * FROM academy_batches WHERE id = ?", (bid,))
    assert b["starts_at"] == "2030-01-10T13:00:00Z" and b["join_link"].endswith("/x") and b["pay_link"].endswith("/y")
    assert c.get("/academy/courses").status_code == 200


def test_a_receipt_that_comes_before_the_message_is_matched_later(app, db):
    I.ingest_webhook(db, {"entry": [{"changes": [{"value": {"statuses": [
        {"id": "wamid.early1", "status": "delivered", "recipient_id": "919300660007"}]}}]}]})
    assert db.scalar("SELECT status FROM webhook_events WHERE event_id = 'wamid.early1:delivered'") == "received"
    conv = db.insert("conversations", {"phone": "+919300660007", "status": "open",
                                       "created_at": now_iso(), "updated_at": now_iso()})
    mid = db.insert("messages", {"conversation_id": conv, "direction": "out", "kind": "text", "body": "hi",
                                 "status": "provider_accepted", "provider": "meta-cloud",
                                 "provider_message_id": "wamid.early1", "created_at": now_iso()})
    assert "matched 1" in I.retry_failed_events(db)
    assert db.scalar("SELECT status FROM messages WHERE id = ?", (mid,)) == "delivered"


# -- the seminar ad campaign: "more info", Telugu questions, register + group -------------------------------------
GROUP = "https://chat.whatsapp.com/Fcy91DfKUcdIknCIj3QddQ"


def _ad(wa, db):
    _seminar(wa, db, pay="https://payments.cashfree.com/forms/zionseminar", join=GROUP + "?s=cl")


def test_ad_more_info_gets_the_seminar_with_payment_and_group_links(wa, db, campaign):
    _ad(wa, db)
    p = Phone(wa, db, "919300990001", "Suma")
    got = p.say("Hello! Can I get more info on this?")
    assert got["template_key"] == "flow:seminar_info"
    assert "payments.cashfree.com/forms/zionseminar" in got["body"] and GROUP in got["body"]
    p2 = Phone(wa, db, "919300990002", "Bru")
    assert p2.say("Link:\n\n\nHello! Can I get more info on this?")["template_key"] == "flow:seminar_info"
    p3 = Phone(wa, db, "919300990003", "Maria")
    assert p3.say("Details regarding magic finger")["template_key"] == "flow:seminar_info"


def test_any_question_in_telugu_gets_register_and_group(wa, db, campaign):
    _ad(wa, db)
    p = Phone(wa, db, "919300990004", "Bunny")
    p.say("Hello! Can I get more info on this?")
    got = p.say("Class tilugulo untumda")
    assert got["template_key"] == "flow:seminar_reply"
    assert "zionseminar" in got["body"] and GROUP in got["body"] and "రిజిస్టర్" in got["body"]
    again = p.say("Join avta")                       # within minutes: no repeat burst
    assert again["template_key"] == "flow:seminar_reply" and again["id"] == got["id"]
    lead = _lead(db, "919300990004")
    assert lead and db.scalar("SELECT COUNT(*) FROM activities WHERE entity_type = 'academy_lead' AND entity_id = ? "
                              "AND body LIKE 'Seminar question%'", (lead["id"],)) >= 1


def test_register_now_carries_the_group_link_too(wa, db, campaign):
    _ad(wa, db)
    p = Phone(wa, db, "919300990005", "Anusha")
    p.say("Hello! Can I get more info on this?")
    p.tap("seminar_info", "Register now")
    texts = [m["body"] for m in p.inbox() if m["template_key"] == "flow:text"]
    assert any("zionseminar" in b and GROUP in b for b in texts)


def test_hi_from_a_seminar_person_shows_the_seminar_and_other_topics_still_work(wa, db, campaign):
    _ad(wa, db)
    p = Phone(wa, db, "919300990006", "Siri")
    p.say("Hello! Can I get more info on this?")
    assert p.say("hi")["template_key"] == "flow:seminar_info"
    assert p.say("restart")["template_key"] == "flow:start"
    q = Phone(wa, db, "919300990007", "Owner")
    q.say("Hello! Can I get more info on this?")
    assert q.say("i need staff for my salon")["template_key"] == "flow:hire_menu"


def test_catchup_sends_the_links_once_to_everyone_who_asked_through_the_ad(wa, db):
    _ad(wa, db)
    a = Phone(wa, db, "919300990011", "Janu")
    a.say("Hello! Can I get more info on this?")
    b = Phone(wa, db, "919300990012", "Kusuma")
    b.say("Hello! Can I get more info on this?")
    b.say("STOP")
    from teamos.timeutil import now_iso
    db.execute("UPDATE conversations SET last_inbound_at = ?", (now_iso(),))   # the fake phone dates messages 2025
    from teamos.domain import wa_flows as WF2
    out = WF2.seminar_catchup(db, "2000-01-01T00:00:00Z")
    assert "sent 1" in out
    got = [m for m in a.inbox() if m["template_key"] == "flow:seminar_reply"]
    assert got and GROUP in got[0]["body"] and "zionseminar" in got[0]["body"]
    assert not [m for m in b.inbox() if m["template_key"] == "flow:seminar_reply"]      # opted out
    assert "sent 0" in WF2.seminar_catchup(db, "2000-01-01T00:00:00Z")                    # never twice


# -- Cashfree auto-confirm -----------------------------------------------------------------------------------------
def _signed(app, payload, secret="cf_test_secret"):
    import base64
    import hashlib
    import hmac
    import json as _j
    raw = _j.dumps(payload).encode()
    ts = "1767000000"
    sig = base64.b64encode(hmac.new(secret.encode(), ts.encode() + raw, hashlib.sha256).digest()).decode()
    return app.test_client().post("/webhooks/cashfree", data=raw, headers={"x-webhook-timestamp": ts,
                                                                          "x-webhook-signature": sig,
                                                                          "Content-Type": "application/json"})


def _paid(order, phone, amount=499, status="PAID"):
    return {"type": "PAYMENT_FORM_ORDER_WEBHOOK", "data": {"form": {"form_id": "zionseminar"}, "order": {
        "order_id": order, "order_amount": amount, "order_status": status,
        "customer_details": {"customer_phone": phone, "customer_name": "Keerthi R"}}}}


def test_cashfree_payment_confirms_the_seat_and_sends_the_group_link(wa, db, campaign):
    from teamos.timeutil import now_iso
    _ad(wa, db)
    assert _signed(wa, _paid("o1", "9300990021")).status_code == 503        # off until the secret is set
    wa.config["CASHFREE_SECRET_KEY"] = "cf_test_secret"
    p = Phone(wa, db, "919300990021", "Keerthi")
    p.say("Hello! Can I get more info on this?")
    p.tap("seminar_info", "Register now")
    db.execute("UPDATE conversations SET last_inbound_at = ?", (now_iso(),))
    assert _signed(wa, _paid("o1", "9300990021"), secret="wrong").status_code == 401
    r = _signed(wa, _paid("o1", "+91 93009 90021"))
    assert r.status_code == 200 and "seat confirmed" in r.data.decode()
    lead = _lead(db, "919300990021")
    assert lead["stage"] == "enrolled"
    assert db.scalar("SELECT amount FROM academy_payments WHERE lead_id = ? AND reference = 'cashfree:o1'",
                     (lead["id"],)) == 499
    assert any("Payment received" in m["body"] and GROUP in m["body"] for m in p.inbox())
    assert "already recorded" in _signed(wa, _paid("o1", "9300990021")).data.decode()        # Cashfree retries
    assert "ignored" in _signed(wa, _paid("o2", "9300990021", status="ACTIVE")).data.decode()


def test_cashfree_payer_we_never_chatted_with_becomes_a_learner_with_a_seat(wa, db):
    _ad(wa, db)
    wa.config["CASHFREE_SECRET_KEY"] = "cf_test_secret"
    r = _signed(wa, _paid("o9", "9300990022", amount=499))
    assert r.status_code == 200
    lead = _lead(db, "919300990022")
    assert lead and lead["stage"] == "enrolled" and lead["full_name"] == "Keerthi R"
