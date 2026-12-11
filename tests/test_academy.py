"""Academy module: imports of the team's real sheet formats, the counsellor's call queue and script, call logging
(with follow-ups and WhatsApp), payments, enrolment, and every page."""
import io
from datetime import datetime, timedelta

import pytest
from openpyxl import Workbook

from conftest import user

from teamos.domain import academy as A
from teamos.domain import academy_import as AI
from teamos.domain import broadcast as BC
from teamos.timeutil import IST, now_iso, now_utc, to_iso

COUNSELLING = ["NAME", "Number", "CALL STATUS ", "Date", "ROLE", "City", "Experience", "Age",
               "Education Qualification", "Interested in course", "Interested in Batch", "LEAD Type", "Intent",
               "Folow up Date", "Authority\nDecision Maker", "office visit status ", "payment done for slot booking   ",
               "payment Done Date", "Consultation Date", "Overall Status", "Admission fee (5000)", "REMARKS", "Reasons "]


def _future(days=2):
    return (datetime.now(IST) + timedelta(days=days)).strftime("%m/%d/%Y")


def workbook():
    wb = Workbook()
    ws = wb.active
    ws.title = "Harika"
    ws.append(COUNSELLING)
    ws.append(["Arjun", "919300772001", "connected", "9/30/2026", "Student", "himayathnagar", "0", "26", "degree",
               "male hairdressing", "", "warm", "intrested ", _future(), "parents", "pending", "no", "", "", "pending ",
               "", "30.09 - applied for their son / 02.10 - son out of station", ""])
    ws.append(["Varun", "919300772002", "not connected ", "9/30/2026", "", "", "", "", "", "", "", "warm", "", "10/2/2026",
               "", "pending", "no", "", "", "pending ", "", "30.09 - call declined", ""])
    ws.append(["Bala", "9300772003", "connected", "10/1/2026", "beginner", "vijayawada", "0", "36", "inter",
               "unisex", "not sure", "cold", "not intrested ", "10/1/2026", "self", "drop", "no", "", "", "lost ", "",
               "", "fees high"])
    ws.append(["hot one", "9300772004", "connected", "10/1/2026", "beginner", "hyderabad", "0", "22", "degree",
               "male hairdressing", "", "hot", "intrested ", "10/3/2026", "self", "pending", "yes", "10/3/2026", "",
               "high intent ", "5000", "slot booked", ""])
    ws.append(["no phone", "123", "connected", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "",
               "", ""])
    ws4 = wb.create_sheet("Shaheen")
    ws4.append(["Column 1", "Number", "CALL STATUS ", "DATE", "Column 5", "Intent", "REMARKS", "source "])
    ws4.append(["Kiran", "919300772008", "connected", "10/14/2026", "warm", "", "call after diwali", "Instagram ad"])
    ws2 = wb.create_sheet("Learners sheet")
    ws2.append(["Name", "Given Name", "Family Name", "Group Membership", "Phone 1 - Type", "Phone 1 - Value", "Notes"])
    ws2.append(["Bhavya", "Bhavya", "", "Salon Academy Leads", "Mobile", "9300772005",
                "Source: Vidal_moxie_academy_leads_Salon_all_rounder_program.csv"])
    ws2.append(["Arjun A", "Arjun A", "", "Salon Academy Leads", "Mobile", "9300772001",
                "Source: SALON_SHASTRA_ACADEMY_main_Harika.csv"])                  # same person as on Harika's tab
    ws3 = wb.create_sheet("Male Hairdressing Oct 26th")
    ws3.append(["name of the student", "Nick Name /Preferred name", "phone numbers ", "joining date",
                "registration amount paid ", "mode of payment  ", "date", "first payment ", "date", "mode of payment ",
                "payment status ", "second payment ", "date", "mode of payment ", "third payment", "date",
                "mode of payment ", "Total paid ", "REMARSK"])
    ws3.append(["Ravi Test", "Ravi", "9300772006", "10/26/2026", "5000", "upi", "10/20/2026", "10000", "10/26/2026",
                "cash", "partial", "", "", "", "", "", "", "15000", "good student"])
    ws3.append(["Manoj", "", "919300772007", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "",
                "saturday visiting"])                                               # on the sheet, not joined yet
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def imported(app, db):
    admin = user(db, "admin@t.test")
    db.execute("UPDATE users SET full_name = 'Harika' WHERE email = 'buyer@t.test'")
    uid = BC.upload(db, admin, "academy.xlsx", workbook())
    up = BC.load_upload(db, uid)
    with app.test_request_context():
        rep = AI.run(db, admin, up, [t["name"] for t in up["tabs"]], admin["id"])
    return rep


def lead_by(db, phone):
    return A.load(db, db.scalar("SELECT id FROM academy_leads WHERE phone_normalized = ?", (phone,)))


def test_import_reads_the_real_sheet_formats(app, db, imported):
    assert imported["created"] == 8 and imported["merged"] == 1 and imported["skipped"] == 1
    assert imported["enrolled"] == 1 and imported["payments"] == 2
    a = lead_by(db, "+919300772001")
    assert a["stage"] == "counselling" and a["course_name"] == "Male Hairdressing" and a["decision_maker"] == "parents"
    assert a["counsellor_name"] == "Harika" and a["age"] == "26" and a["profile"] == "Student"
    notes = [r["body"] for r in db.all("SELECT body FROM activities WHERE entity_type = 'academy_lead' AND entity_id = ?",
                                       (a["id"],))]
    assert any("applied for their son" in n for n in notes)
    assert a["next_follow_up_at"] and a["next_follow_up_at"] > now_iso()
    assert lead_by(db, "+919300772002")["stage"] == "attempting"
    lost = lead_by(db, "+919300772003")
    assert lost["stage"] == "lost" and lost["lost_reason"] == "fees high" and lost["course_name"] == "Unisex Hairdressing"
    assert lead_by(db, "+919300772004")["stage"] == "slot_booked"
    bhanu = lead_by(db, "+919300772005")
    assert bhanu["source"] == "Vidal moxie academy leads Salon all rounder program" and bhanu["stage"] == "new"
    ravi = lead_by(db, "+919300772006")
    m = A.money_summary(db, ravi["id"])
    assert ravi["stage"] == "enrolled" and m["paid"] == 15000 and m["enrolment"]["joined_on"] == "2026-10-26"
    assert db.scalar("SELECT name FROM academy_batches") == "Male Hairdressing Oct 26th"
    Kiran = lead_by(db, "+919300772008")
    assert Kiran["full_name"] == "Kiran" and Kiran["temperature"] == "warm" and Kiran["source"] == "Instagram ad"
    assert Kiran["stage"] == "counselling" and Kiran["next_follow_up_at"]           # no date on the sheet → call today
    mahesh = lead_by(db, "+919300772007")
    assert mahesh["stage"] == "counselling" and mahesh["next_follow_up_at"]       # not enrolled: still to convince
    assert bhanu["course_name"] == "Salon All-Rounder Program"                     # course read from the ad's name
    assert lead_by(db, "+919300772002")["source"] == "Sheet · Harika"


def test_importing_twice_never_duplicates(app, db, imported):
    admin = user(db, "admin@t.test")
    uid = BC.upload(db, admin, "academy.xlsx", workbook())
    up = BC.load_upload(db, uid)
    with app.test_request_context():
        rep = AI.run(db, admin, up, [t["name"] for t in up["tabs"]], admin["id"])
    assert rep["created"] == 0 and db.scalar("SELECT COUNT(*) FROM academy_leads") == 8
    assert db.scalar("SELECT COUNT(*) FROM academy_payments") == 2


def test_call_queue_puts_the_right_people_first(app, db, imported):
    harika = db.scalar("SELECT id FROM users WHERE full_name = 'Harika'")
    a = lead_by(db, "+919300772001")
    # the most overdue follow-up (other imported leads may also be overdue depending on the hour the test runs)
    db.execute("UPDATE academy_leads SET next_follow_up_at = ? WHERE id = ?", (to_iso(now_utc() - timedelta(days=30)),
                                                                               a["id"]))
    q = A.queue(db, harika)
    assert q[0]["id"] == a["id"] and "overdue" in q[0]["why"]
    assert all(x["stage"] not in ("lost", "enrolled") for x in q)


def test_script_says_what_to_ask_and_pitch(app, db, imported):
    admin = user(db, "admin@t.test")
    with app.test_request_context():
        A.save_batch(db, admin, None, {"course_id": str(A.course_for_text(db, "male hairdressing")),
                                       "start_date": (datetime.now(IST) + timedelta(days=9)).date().isoformat(),
                                       "seats": "15", "timing": "Mon-Sat 10-4"})
    v = lead_by(db, "+919300772002")
    sc = A.script(db, v, admin)
    assert "Which course" in " ".join(sc["ask"]) and "Who will decide" in " ".join(sc["ask"])
    a = lead_by(db, "+919300772001")
    sc = A.script(db, a, admin)
    assert any("Next batch starts" in x and "15 seats left" in x for x in sc["pitch"])
    assert "Who will decide" not in " ".join(sc["ask"])                                # parents — already known


def test_logging_calls_moves_the_lead_and_plans_the_next_step(app, db, imported, login):
    c = login("admin@t.test")
    v = lead_by(db, "+919300772002")
    r = c.post(f"/academy/leads/{v['id']}", {"action": "call", "outcome": "no_answer", "stage": "attempting"})
    assert r.status_code == 302
    v2 = lead_by(db, "+919300772002")
    assert v2["attempts"] == 1 and v2["next_follow_up_at"] > now_iso()                 # retry planned by itself
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'academy_lead' AND entity_id = ? AND "
                     "status = 'open'", (v["id"],)) == 1
    page = c.post(f"/academy/leads/{v['id']}", {"action": "call", "outcome": "connected", "stage": "counselling"},
                  follow_redirects=True).data.decode()
    assert "Set the next follow-up" in page
    page = c.post(f"/academy/leads/{v['id']}", {"action": "call", "outcome": "connected", "stage": "visit_booked",
                                                "next_follow_up_at": "2030-01-04T11:00"}, follow_redirects=True).data.decode()
    assert "Choose the visit date and time" in page
    c.post(f"/academy/leads/{v['id']}", {"action": "call", "outcome": "connected", "stage": "visit_booked",
                                         "visit_at": "2030-01-05T11:00", "course_id": "1", "decision_maker": "self",
                                         "note": "visiting with brother"})
    v3 = lead_by(db, "+919300772002")
    assert v3["stage"] == "visit_booked" and v3["connected_calls"] == 1 and v3["visit_at"]
    page = c.post(f"/academy/leads/{v['id']}", {"action": "call", "outcome": "connected", "stage": "lost"},
                  follow_redirects=True).data.decode()
    assert "Choose why the lead is lost" in page


def test_registration_payment_books_the_slot_then_enrol(app, db, imported, login):
    admin = user(db, "admin@t.test")
    c = login("admin@t.test")
    a = lead_by(db, "+919300772001")
    c.post(f"/academy/leads/{a['id']}", {"action": "payment", "amount": "5000", "kind": "registration", "mode": "upi"})
    assert lead_by(db, "+919300772001")["stage"] == "slot_booked"
    with app.test_request_context():
        bid = A.save_batch(db, admin, None, {"course_id": str(a["course_id"]), "start_date": "2030-01-10", "seats": "10"})
    c.post(f"/academy/leads/{a['id']}", {"action": "enrol", "batch_id": str(bid), "fee_total": "45000",
                                         "discount": "5000", "amount": "10000", "mode": "cash"})
    m = A.money_summary(db, a["id"])
    assert lead_by(db, "+919300772001")["stage"] == "enrolled" and m["paid"] == 15000 and m["due"] == 25000
    roster = A.batch_roster(db, bid)
    assert roster[0]["due"] == 25000


def test_missed_call_sends_the_counsellors_whatsapp(app, db, imported, login):
    app.config["AUTO_WHATSAPP"] = True
    db.execute("UPDATE users SET wa_number = '+919014817273' WHERE full_name = 'Harika'")
    v = lead_by(db, "+919300772002")
    db.execute("UPDATE academy_leads SET counsellor_id = (SELECT id FROM users WHERE full_name = 'Harika') WHERE id = ?",
               (v["id"],))
    login("admin@t.test").post(f"/academy/leads/{v['id']}", {"action": "call", "outcome": "no_answer"})
    m = db.one("SELECT m.* FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE c.phone = ? AND "
               "m.direction = 'out'", ("+919300772002",))
    assert m and m["template_key"] == "missed_call_direct" and "+91 90148 17273" in m["body"]


def test_every_academy_page_renders(app, db, imported, login):
    c = login("admin@t.test")
    a = lead_by(db, "+919300772001")
    for url in ("/academy/", "/academy/?who=all", "/academy/leads", "/academy/leads?stage=lost", f"/academy/leads/{a['id']}",
                "/academy/courses", "/academy/new", "/academy/import",
                f"/academy/batches/{db.scalar('SELECT id FROM academy_batches')}"):
        r = c.get(url)
        assert r.status_code == 200, url
    page = c.get(f"/academy/leads/{a['id']}").data.decode()
    assert "What to say" in page and "Log the call" in page and "Enrol in a batch" in page
    home = c.get("/academy/?who=all").data.decode()
    assert "Admissions funnel" in home and "Which lead source converts" in home
    r = c.post("/academy/import", {"action": "upload", "file": (io.BytesIO(workbook()), "a.xlsx")},
               content_type="multipart/form-data")
    uid = r.headers["Location"].split("uid=")[1]
    plan = c.get(f"/academy/import?uid={uid}").data.decode()
    assert "Counselling sheet" in plan and "Lead list" in plan and "Batch &amp; fees" in plan and "(from the tab name)" in plan
    assert "Academy" in c.get("/").data.decode()                                     # in the menu


def test_new_learner_and_bulk_assign(app, db, login):
    c = login("admin@t.test")
    r = c.post("/academy/new", {"full_name": "Sita", "phone": "9876500001", "course_id": "", "temperature": "hot",
                                "counsellor_id": str(user(db, "admin@t.test")["id"])})
    lid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    dup = c.post("/academy/new", {"full_name": "Sita again", "phone": "98765 00001"}, follow_redirects=True).data.decode()
    assert "already in the Academy" in dup
    shaheen = user(db, "seller@t.test")["id"]
    c.post("/academy/leads", {"lead_id": [str(lid)], "counsellor_id": str(shaheen)})
    assert db.scalar("SELECT counsellor_id FROM academy_leads WHERE id = ?", (lid,)) == shaheen
    assert db.scalar("SELECT assignee_id FROM tasks WHERE entity_type = 'academy_lead' AND entity_id = ? AND "
                     "status = 'open'", (lid,)) == shaheen


def test_bulk_whatsapp_targets_academy_learners_by_stage(app, db, imported):
    every = BC.inquiry_count(db, {"kinds": ["academy"]})
    assert every == 7                                                       # all but the lost one
    assert BC.inquiry_count(db, {"kinds": ["academy"], "inq_statuses": ["academy:attempting"]}) == 1
    assert BC.inquiry_count(db, {"kinds": ["academy"], "inq_statuses": ["academy:lost"]}) == 1
