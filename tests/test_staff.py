"""Staff (recruitment): imports of the team's real sheet layouts, area matching of candidates to salon openings,
calls with WhatsApp, placements and fees, and the connections (WhatsApp flows, bulk, search, owner pages, forms)."""
import io
from datetime import datetime, timedelta

import pytest
from openpyxl import Workbook

from conftest import user

from teamos.domain import broadcast as BC
from teamos.domain import staff as S
from teamos.domain import staff_import as SI
from teamos.timeutil import IST, now_iso

CALLING = ["Duplicate Number Count", "Full_Name", "Mobile Number", "Calling POC", "Calling Date", "Call status",
           "Remarks", "Follow Up Date", "Role of the Candidate", "Home city", "Current location", "Required City",
           "Work_Radius", "Experience (years)", "Notice period", "Marital Status", "Gender", "Age",
           "Ready for Relocation", "Mother Toungue", "Language 2", "Language 3",
           "Current and Previous salon experience", "Current_Salon_Type", "Current /previous Salary",
           "Expected Salary", "Pedicure/ Manicure", "Okay to do services for Mens (For femails)",
           "Professional Skills (HAIR)", "Professional Skills (SKIN)", "Professional Skills (SOFT SKILLS)",
           "Food Required", "Accommodation Needed", "Interview Sceduled", "Trainer Name", "Interview Date", "",
           "Interview Status", "Trainer Call Status", "Candidate history\n(SalonName/Location/Duration)",
           "Knowledge\n(1-5)", "Skills Rating (1-5)", "Attitude (1-5)", "Skills Level", "Drive Link", "Instagram link",
           "Possible Salary Closure", "Reliability_Flag", "Intent_Flag", "Approved For Deployment", "Trainer Remarks"]


def _row(**kw):
    r = [""] * len(CALLING)
    for k, v in kw.items():
        r[CALLING.index(k)] = v
    return r


def _future(days=3):
    return (datetime.now(IST) + timedelta(days=days)).strftime("%d/%m/%Y")


def workbook():
    wb = Workbook()
    ws = wb.active
    ws.title = "old data"
    ws.append(CALLING)
    ws.append(_row(**{"Full_Name": "Sai", "Mobile Number": "9300771001", "Calling POC": "Shaheen",
                      "Calling Date": "13/04/2026", "Call status": "Connected", "Remarks": "Need job near Tarnaka",
                      "Follow Up Date": _future(), "Role of the Candidate": "Male Hairdresser ",
                      "Current location": "Tarnaka ", "Required City": "HYD", "Experience (years)": "7",
                      "Gender": "Male ", "Age": "25", "Current /previous Salary": "25,000",
                      "Expected Salary": "26,000", "Ready for Relocation": "YES"}))
    ws.append(_row(**{"Full_Name": "Neela", "Mobile Number": "9300771002", "Call status": "Connected",
                      "Remarks": "Interested But Hight Salary", "Role of the Candidate": "Salon Allrounder",
                      "Current location": "Patna", "Expected Salary": "40,000", "Gender": "Female"}))
    ws.append(_row(**{"Full_Name": "Ravi", "Mobile Number": "9300771003", "Call status": "Connected",
                      "Role of the Candidate": "Unisex Hair Stylist", "Current location": "Kondapur",
                      "Expected Salary": "22000", "Experience (years)": "4", "Gender": "Male",
                      "Knowledge\n(1-5)": "4", "Skills Rating (1-5)": "4", "Attitude (1-5)": "5", "Skills Level": "L4",
                      "Approved For Deployment": "Yes"}))
    ws.append(_row(**{"Full_Name": "", "Mobile Number": "9300771004", "Call status": "not connected",
                      "Remarks": "not answering"}))
    ws.append(_row(**{"Full_Name": "bad", "Mobile Number": "12345"}))
    ws2 = wb.create_sheet("pipline candidates")
    ws2.append(["remark by shaheen", "Remark", "Date", "Duplicate Number ", "Name", "Number", "Required Location",
                "Role", "", "Vikas Sir Remark"])
    ws2.append(["will trvel on 6th", "", "03/06/2026", "1", "Asha Test", "9300771005", "Chennai", "Beauticion", "",
                "Selected Test Salon Chennai"])
    ws2.append(["", "", "05/06/2026", "1", "Sai again", "9300771001", "", "MH"])               # same person
    ws3 = wb.create_sheet("Onborded Candidate Sheet")
    ws3.append(["na ", "Number", "Current location ", "Salon Name (Location)", "Salon numer", "Salon location",
                "Busness Head", "Executive name", "Registraion amount", "Registration date", "Status",
                "Date of joining", "Salary", "Success fee recived", "Sucess fee about to recieved", "Remarks"])
    ws3.append(["Karan", "9300771006", "", "Test Salon (Shadnagar)", "", "", "Anuroopa", "Sravani", "1000", "",
                "Joined✅", "16.04.2026", "23k", "6900+1000", "", ""])
    ws4 = wb.create_sheet("Sheet6")
    ws4.append(["Name", "Phone Number", "Real name", "Source", "Reached call", "Experience", "Specialization ",
                "current location", "Feedback", "Preferred language "])
    ws4.append(["Suresh", "+919300771007", "--", "Whatsapp", "switch off"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def imported(app, db):
    admin = user(db, "admin@t.test")
    uid = BC.upload(db, admin, "staff.xlsx", workbook())
    up = BC.load_upload(db, uid)
    with app.test_request_context():
        return SI.run(db, admin, up, [t["name"] for t in up["tabs"]], admin["id"])


def cand(db, phone):
    return S.load(db, db.scalar("SELECT id FROM staff_candidates WHERE phone_normalized = ?", (phone,)))


def test_import_reads_every_sheet_layout(app, db, imported):
    assert imported["created"] == 7 and imported["merged"] == 1 and imported["placed"] == 1
    sai = cand(db, "+919300771001")
    assert sai["role"] == "male_hair" and sai["area"] == "Tarnaka" and sai["city"] == "Hyderabad"
    assert sai["expected_salary"] == 26000 and sai["experience_years"] == 7 and sai["gender"] == "male"
    assert sai["stage"] == "screening" and sai["next_follow_up_at"] > now_iso() and sai["relocate"] == 1
    assert sai["recruiter_name"].startswith("Shaheen")                       # from the Calling POC column
    assert cand(db, "+919300771002")["stage"] == "not_fit"                   # "hight salary"
    assert cand(db, "+919300771002")["lost_reason"] == "Salary expectation too high"
    ravi = cand(db, "+919300771003")
    assert ravi["stage"] == "approved" and ravi["approved"] == 1 and ravi["level"] == "L4" and ravi["attitude"] == 5
    assert cand(db, "+919300771004")["stage"] == "attempting"
    afrin = cand(db, "+919300771005")
    assert afrin["role"] == "beautician" and afrin["city"] == "Chennai"
    notes = " ".join(r["body"] for r in db.all("SELECT body FROM activities WHERE entity_type = 'staff_candidate' AND "
                                               "entity_id = ?", (afrin["id"],)))
    assert "Selected Test Salon Chennai" in notes and "will trvel" in notes
    kasif = cand(db, "+919300771006")
    pl = S.placements(db, candidate_id=kasif["id"])[0]
    assert kasif["stage"] == "placed" and pl["salon_name"] == "Test Salon (Shadnagar)" and pl["salary"] == 23000
    assert pl["success_fee"] == 7900 and pl["fee_received"] == 7900 and pl["joined_on"] == "2026-04-16"
    assert cand(db, "+919300771007")["source"] == "Whatsapp"


def test_importing_again_never_duplicates(app, db, imported):
    admin = user(db, "admin@t.test")
    up = BC.load_upload(db, BC.upload(db, admin, "staff.xlsx", workbook()))
    with app.test_request_context():
        rep = SI.run(db, admin, up, [t["name"] for t in up["tabs"]], admin["id"])
    assert rep["created"] == 0 and db.scalar("SELECT COUNT(*) FROM staff_candidates") == 7
    assert db.scalar("SELECT COUNT(*) FROM staff_placements") == 1


def test_openings_find_the_nearest_suitable_people(app, db, imported):
    admin = user(db, "admin@t.test")
    with app.test_request_context():
        oid = S.save_opening(db, admin, None, {"salon_name": "Glow Kondapur", "role": "male_hair", "headcount": "2",
                                               "area": "Gachibowli", "salary_min": "18000", "salary_max": "25000"})
    op = S.opening(db, oid)
    assert op["city"] == "Hyderabad" and op["area"] == "Gachibowli"
    m = S.matches_for_opening(db, op)
    assert m[0]["full_name"] == "Ravi" and m[0]["km"] < 5                   # unisex, approved, 2 km away
    assert any(x["full_name"] == "Sai" for x in m)                          # male hair, Tarnaka, further
    assert not any(x["full_name"] == "Asha Test" for x in m)              # beautician in Chennai
    near = S.search(db, {"near": "Kondapur", "km": "5"})
    assert [r["full_name"] for r in near] == ["Ravi"]


def test_propose_join_and_fees(app, db, imported, login):
    admin = user(db, "admin@t.test")
    c = login("admin@t.test")
    with app.test_request_context():
        oid = S.save_opening(db, admin, None, {"salon_name": "Glow", "role": "male_hair", "area": "Kondapur"})
    ravi = cand(db, "+919300771003")
    c.post(f"/staff/openings/{oid}", {"action": "propose", "cand_id": [str(ravi["id"])]})
    assert cand(db, "+919300771003")["stage"] == "proposed"
    pid = db.scalar("SELECT id FROM staff_placements WHERE candidate_id = ?", (ravi["id"],))
    c.post(f"/staff/candidates/{ravi['id']}", {"action": "placement", "placement_id": str(pid), "status": "joined",
                                               "salary": "22000", "success_fee": "6600", "fee_received": "3000"})
    assert cand(db, "+919300771003")["stage"] == "placed"
    assert S.opening(db, oid)["status"] == "filled"
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'staff_candidate' AND entity_id = ? AND title "
                     "LIKE 'After-joining%'", (ravi["id"],)) == 1
    assert S.dashboard(db)["money"]["received"] == 3000 + 7900


def test_calls_plan_the_next_step_and_send_whatsapp(app, db, imported, login):
    app.config["AUTO_WHATSAPP"] = True
    db.execute("UPDATE users SET wa_number = '+919014817273' WHERE email = 'admin@t.test'")
    c = login("admin@t.test")
    x = cand(db, "+919300771004")
    c.post(f"/staff/candidates/{x['id']}", {"action": "call", "outcome": "no_answer"})
    x2 = cand(db, "+919300771004")
    assert x2["attempts"] == 1 and x2["next_follow_up_at"] > now_iso()
    m = db.one("SELECT m.* FROM messages m JOIN conversations cv ON cv.id = m.conversation_id WHERE cv.phone = ? AND "
               "m.direction = 'out'", ("+919300771004",))
    assert m and m["template_key"] == "missed_call_direct" and "+91 90148 17273" in m["body"]
    page = c.post(f"/staff/candidates/{x['id']}", {"action": "call", "outcome": "connected", "stage": "interview"},
                  follow_redirects=True).data.decode()
    assert "Choose the trainer interview date and time" in page
    c.post(f"/staff/candidates/{x['id']}", {"action": "call", "outcome": "connected", "stage": "interview",
                                            "interview_at": "2030-01-05T11:00", "role": "female_hair",
                                            "expected_salary": "20k", "current_location": "Ameerpet"})
    x3 = cand(db, "+919300771004")
    assert x3["stage"] == "interview" and x3["role"] == "female_hair" and x3["expected_salary"] == 20000
    assert x3["area"] == "Ameerpet"
    c.post(f"/staff/candidates/{x['id']}", {"action": "profile", "approved": "1", "knowledge": "4", "level": "L3"})
    assert cand(db, "+919300771004")["stage"] == "approved"
    q = S.queue(db, None)
    assert q and all(r["stage"] != "placed" for r in q)


def test_every_staff_page_renders(app, db, imported, login):
    admin = user(db, "admin@t.test")
    with app.test_request_context():
        oid = S.save_opening(db, admin, None, {"salon_name": "Glow", "role": "male_hair", "area": "Kondapur"})
    c = login("admin@t.test")
    sai = cand(db, "+919300771001")
    for url in ("/staff/", "/staff/?who=all", "/staff/candidates", "/staff/candidates?near=Kondapur&km=10",
                "/staff/candidates?stage=all&role=male_hair", f"/staff/candidates/{sai['id']}", "/staff/candidates/new",
                "/staff/openings", "/staff/openings?status=all", f"/staff/openings/{oid}", "/staff/placements",
                "/staff/areas", "/staff/import"):
        assert c.get(url).status_code == 200, url
    page = c.get(f"/staff/candidates/{sai['id']}").data.decode()
    assert "What to say" in page and "Best-matching openings" in page and "Glow" in page
    areas = c.get("/staff/areas").data.decode()
    assert "Tarnaka" in areas and "Kondapur" in areas
    r = c.post("/staff/import", {"action": "upload", "file": (io.BytesIO(workbook()), "s.xlsx")},
               content_type="multipart/form-data")
    plan = c.get(r.headers["Location"]).data.decode()
    assert "Onboarded (placements)" in plan and "Calling POC" in plan
    assert "Staff" in c.get("/").data.decode()
    assert "Staff candidate" in c.get("/search?q=Sai").data.decode()


def test_salon_owner_page_shows_staff_needed(app, db, login):
    from teamos.domain import sellers as SE
    admin = user(db, "admin@t.test")
    with app.test_request_context():
        oid = SE.create_lead(db, admin, {"full_name": "Owner", "phone": "9300990001", "salon_name": "Bliss",
                                         "city": "Hyderabad", "locality": "Kondapur", "source": "referral"}
                             )["opportunity_id"]
    c = login("admin@t.test")
    page = c.get(f"/sellers/{oid}").data.decode()
    assert "Staff needed" in page
    c.post("/staff/openings", {"opportunity_id": str(oid), "salon_name": "Bliss", "role": "beautician",
                               "area": "Kondapur"})
    page = c.get(f"/sellers/{oid}").data.decode()
    assert "1 × Beautician" in page


def test_whatsapp_job_choice_and_bulk_audience(app, db, imported):
    from teamos.domain import wa_flows as WF
    with app.test_request_context():
        WF.create_for_category(db, {"id": None, "phone": "+919300990002"}, "job", "Imran", "We are hiring barbers")
    c = cand(db, "+919300990002")
    assert c and c["source"] == "meta_ad" and c["role"] == "male_hair" and c["recruiter_id"]
    assert BC.inquiry_count(db, {"kinds": ["job"], "inq_statuses": ["job:approved"]}) == 1
    assert BC.inquiry_count(db, {"kinds": ["job"]}) == 7                     # not the not-fit one


def test_online_job_form_makes_a_candidate(app, db):
    from teamos.web import public as P
    with app.test_request_context():
        P._to_module(db, "job", {"full_name": "Meena", "phone": "9300990003", "roles": ["Beautician"],
                                 "experience": "3", "expected_salary": "18000", "locality": "Ameerpet"})
    m = cand(db, "+919300990003")
    assert m["role"] == "beautician" and m["area"] == "Ameerpet" and m["source"] == "online_form"


def test_caller_tabs_with_salon_columns_are_not_placements():
    calling = ["Full_Name", "Mobile Number", "Call status", "Exicutive Remarks", "Deployment Status", "Assigned Salon",
               "Candidate Reached date", "Onboarding interview date"]
    onboarded = ["na ", "Number", "Salon Name (Location)", "Registraion amount", "Status", "Date of joining", "Salary"]
    assert SI.kind_of(SI.columns(calling)) == "candidates"
    assert SI.kind_of(SI.columns(onboarded)) == "onboarded"
    cols = SI.columns(calling)
    row = ["Uday", "9300771008", "connected", "ready to join near balaguda", "", "", "4/2/2026", ""]
    assert SI.stage_of(row, cols)[0] == "screening"
    row[4], row[5] = "Joined", "Test Salon (Sainikpuri)"
    assert SI.stage_of(row, cols)[0] == "placed"


def test_unknown_towns_keep_their_name():
    assert S.place_of("Patna") == (None, "Patna")
    assert S.place_of("Kukatpally, Hyd")[1] == "Hyderabad"
    assert S.place_of("any") == (None, None)
