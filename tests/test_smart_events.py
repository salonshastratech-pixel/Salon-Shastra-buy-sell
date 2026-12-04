"""Status changes and events send the right WhatsApp from the company API number, signed by the responsible team
member with their number (inquiries, visits, deals, closing a record) — and TeamOS suggests the next step on each
record, on My Day, and whom to send what in bulk."""
from datetime import timedelta

import pytest
from test_deals import full_deal

from conftest import user

from teamos.domain import buyers as B
from teamos.domain import inquiries as IQ
from teamos.domain import smart as SM
from teamos.domain import tasks as T
from teamos.timeutil import now_iso, now_utc, to_iso


@pytest.fixture
def auto(app, db):
    app.config["AUTO_WHATSAPP"] = True
    db.execute("UPDATE users SET wa_number = '+919014817273' WHERE email = 'buyer@t.test'")
    db.execute("UPDATE users SET wa_number = '+919490053303' WHERE email = 'seller@t.test'")
    return app


def out(db, phone):
    return db.all("SELECT m.* FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE c.phone = ? AND "
                  "m.direction = 'out' ORDER BY m.id", ("+91" + phone,))


def _inq(db, kind, phone, owner="seller@t.test"):
    admin = user(db, "admin@t.test")
    return IQ.create(db, admin, kind, {"full_name": "Raj Kumar", "phone": phone, "source": "walk_in",
                                       "owner_id": str(user(db, owner)["id"])})


def test_job_and_academy_statuses_send_their_messages_with_the_owners_number(auto, db, login):
    c = login("seller@t.test")
    jid = _inq(db, "job", "9300880001")
    with auto.test_request_context():
        IQ.log(db, user(db, "seller@t.test"), IQ.load(db, jid), {"status": "screened", "note": "good profile"})
    m = out(db, "9300880001")
    assert m[-1]["template_key"] == "shortlisted_job_direct" and "+91 94900 53303" in m[-1]["body"]
    with auto.test_request_context():
        IQ.log(db, user(db, "seller@t.test"), IQ.load(db, jid), {"status": "interview", "note": "set",
                                                                 "follow_up_due": "2030-01-06T15:00"})
    m = out(db, "9300880001")
    assert m[-1]["template_key"] == "interview_booked_direct" and "06 Jan" in m[-1]["body"]
    aid = _inq(db, "academy", "9300880002")
    with auto.test_request_context():
        IQ.log(db, user(db, "seller@t.test"), IQ.load(db, aid), {"status": "demo", "note": "x"})   # no time yet
    assert out(db, "9300880002") == []
    with auto.test_request_context():
        IQ.log(db, user(db, "seller@t.test"), IQ.load(db, aid), {"status": "enrolled", "note": "paid"})
    assert out(db, "9300880002")[-1]["template_key"] == "enrolled_welcome_direct"
    assert db.scalar("SELECT COUNT(*) FROM activities WHERE entity_type = 'inquiry' AND entity_id = ? AND body LIKE "
                     "'WhatsApp sent:%'", (aid,)) == 1
    assert c


def test_closing_a_record_sends_a_polite_close_but_never_for_unqualified(auto, db, login):
    admin = user(db, "admin@t.test")
    harika = user(db, "buyer@t.test")

    def lead(phone):
        return B.create_lead(db, admin, {"full_name": "Sita Rao", "phone": phone, "city": "Hyderabad",
                                         "source": "meta_lead", "consent_contact": "1",
                                         "owner_id": str(harika["id"])})["opportunity_id"]
    a, b = lead("9300880003"), lead("9300880004")
    with auto.test_request_context():
        B.change_stage(db, harika, B.load(db, a), "closed_lost", "Bought elsewhere")
        B.change_stage(db, harika, B.load(db, b), "unqualified", "Budget far too low")
    assert out(db, "9300880003")[-1]["template_key"] == "closed_thanks_direct"
    assert "+91 90148 17273" in out(db, "9300880003")[-1]["body"]
    assert out(db, "9300880004") == []


def test_a_visit_booked_on_a_record_is_confirmed_at_once(auto, db):
    admin = user(db, "admin@t.test")
    harika = user(db, "buyer@t.test")
    bid = B.create_lead(db, admin, {"full_name": "Kiran", "phone": "9300880005", "city": "Hyderabad",
                                    "source": "meta_lead", "consent_contact": "1",
                                    "owner_id": str(harika["id"])})["opportunity_id"]
    with auto.test_request_context():
        T.create_task(db, harika, title="Salon visit at Kondapur", assignee_id=harika["id"],
                      due_at="2030-01-07T05:30:00Z", task_type="visit", entity_type="opportunity", entity_id=bid)
    m = out(db, "9300880005")[-1]
    assert m["template_key"] == "visit_booked_direct" and "07 Jan" in m["body"] and "Harika" in m["body"]


def test_deal_visit_booked_missed_and_buyer_interest(auto, db, login):
    with auto.test_request_context():
        s, b, cid, deal = full_deal(db, login)
    seller_phone = db.scalar("SELECT c.phone_normalized FROM opportunities o JOIN contacts c ON c.id = o.contact_id "
                             "WHERE o.id = ?", (s,))[3:]
    assert any(x["template_key"] == "buyer_interest_direct" for x in out(db, seller_phone))
    m = login("seller@t.test")
    m.post(f"/deals/{deal}/visit", {"when": "2030-01-05T11:00", "attendees": "Buyer + Shaheen"})
    buyer_phone = db.scalar("SELECT c.phone_normalized FROM opportunities o JOIN contacts c ON c.id = o.contact_id "
                            "WHERE o.id = ?", (b,))[3:]
    assert out(db, buyer_phone)[-1]["template_key"] == "visit_booked_direct"
    assert out(db, seller_phone)[-1]["template_key"] == "visit_booked_direct"
    vid = db.scalar("SELECT id FROM deal_visits")
    m.post(f"/deals/visits/{vid}", {"status": "no_show"})
    assert out(db, buyer_phone)[-1]["template_key"] == "visit_missed_direct"


def test_next_steps_on_a_record(app, db):
    admin = user(db, "admin@t.test")
    harika = user(db, "buyer@t.test")
    bid = B.create_lead(db, admin, {"full_name": "Meena", "phone": "9300880006", "city": "Hyderabad",
                                    "source": "meta_lead", "consent_contact": "1",
                                    "owner_id": str(harika["id"])})["opportunity_id"]
    o = B.load(db, bid)
    db.execute("UPDATE opportunities SET stage = 'connected', last_contact_at = ? WHERE id = ?",
               (to_iso(now_utc() - timedelta(days=9)), bid))
    T.add_activity(db, None, "opportunity", bid, "note", "Opened the Franchise & Partnership Models")
    for _ in range(3):
        T.add_activity(db, harika["id"], "opportunity", bid, "call", None, "no_answer")
    db.execute("UPDATE activities SET at = ? WHERE kind = 'call' AND entity_id = ?",
               (to_iso(now_utc() - timedelta(days=3)), bid))
    with app.test_request_context():
        steps = SM.next_steps(db, bid, limit=10)
    text = " | ".join(x["text"] for x in steps)
    assert "call now while it's fresh" in text and "3 missed calls in a row" in text
    assert "No contact for 9 days" in text and "budget" in text and "preferred areas" in text
    assert steps[0]["level"] == 1 and o


def test_suggestions_on_my_day_and_record_pages(app, db, login):
    admin = user(db, "admin@t.test")
    harika = user(db, "buyer@t.test")
    bid = B.create_lead(db, admin, {"full_name": "Hot Lead", "phone": "9300880007", "city": "Hyderabad",
                                    "source": "meta_lead", "consent_contact": "1",
                                    "owner_id": str(harika["id"])})["opportunity_id"]
    T.add_activity(db, None, "opportunity", bid, "note", "Opened the Franchise & Partnership Models")
    c = login("buyer@t.test")
    assert "Hot Lead opened the Franchise models" in c.get("/").data.decode()
    assert "Suggested next steps" in c.get(f"/buyers/{bid}").data.decode()


def test_bulk_panel_suggests_whom_to_send_what(app, db, login):
    admin = user(db, "admin@t.test")
    for i in range(3):
        oid = B.create_lead(db, admin, {"full_name": f"Old {i}", "phone": f"930088010{i}", "city": "Hyderabad",
                                        "source": "meta_lead", "consent_contact": "1",
                                        "owner_id": str(user(db, "buyer@t.test")["id"])})["opportunity_id"]
        db.execute("UPDATE opportunities SET status = 'holding', stage = 'nurture', last_contact_at = ? WHERE id = ?",
                   (to_iso(now_utc() - timedelta(days=40)), oid))
    _inq(db, "job", "9300880110")
    db.execute("UPDATE inquiries SET last_contact_at = ?", (to_iso(now_utc() - timedelta(days=10)),))
    with app.test_request_context():
        ideas = {i["title"]: i for i in SM.broadcast_ideas(db)}
    assert ideas["Investors on hold for a month"]["count"] == 3 and ideas["Staff candidates waiting"]["count"] == 1
    page = login("admin@t.test").get("/inbox/batches").data.decode()
    assert "Suggested broadcasts" in page and "Prepare this batch" in page
    pre = login("admin@t.test").get("/inbox/batches?prefill=1&template_key=inactive_followup&f_kinds=buyer&"
                                    "f_statuses=holding&f_idle_days=30&name=x").data.decode()
    assert "3 people" in pre and 'value="buyer" checked' in pre
    assert now_iso()
