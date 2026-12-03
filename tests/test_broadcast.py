"""Broadcasts: target any mix of prospect types / stages / statuses (academy and job seekers too), or a list from an
Excel / CSV file or a Google Sheets link with the tab and columns chosen — and a Meta pre-flight that stops anything
Meta would refuse before it is approved or sent. Test mode: nothing leaves the server."""
import io
import json

from conftest import user

from teamos import messaging
from teamos.domain import broadcast as BC
from teamos.domain import buyers as B
from teamos.domain import inbox as I
from teamos.domain import inquiries as IQ
from teamos.timeutil import now_iso


def _buyer(db, phone, name="Ravi Kumar", owner="buyer@t.test"):
    admin = user(db, "admin@t.test")
    return B.create_lead(db, admin, {"full_name": name, "phone": phone, "city": "Hyderabad", "source": "meta_lead",
                                     "consent_contact": "1", "owner_id": str(user(db, owner)["id"])})["opportunity_id"]


def _inquiry(db, kind, phone, name, status="new"):
    admin = user(db, "admin@t.test")
    iid = IQ.create(db, admin, kind, {"full_name": name, "phone": phone, "source": "walk_in", "city": "Hyderabad",
                                      "owner_id": str(admin["id"])})
    db.execute("UPDATE inquiries SET status = ? WHERE id = ?", (status, iid))
    return iid


def _draft(admin, **form):
    r = admin.post("/inbox/batches", {"action": "draft", "audience": "custom", "name": "x", **form})
    assert r.status_code == 302, r.data.decode()[:500]
    return int(r.headers["Location"].rstrip("/").split("/")[-1])


def test_target_salon_owners_investors_academy_and_job_seekers_by_status(app, db, login):
    _buyer(db, "9300660001", "Inv One")
    _inquiry(db, "academy", "9300660002", "Priya Academy")
    _inquiry(db, "academy", "9300660003", "Closed Student", status="closed")
    _inquiry(db, "job", "9300660004", "Raj Barber", status="screened")
    admin = login("admin@t.test")
    page = admin.post("/inbox/batches", {"action": "count", "audience": "custom", "f_kinds": ["academy", "job"]}).data.decode()
    assert "2 people" in page                                         # the closed student is left out
    page = admin.post("/inbox/batches", {"action": "count", "audience": "custom", "f_kinds": ["job"],
                                         "f_inq_statuses": ["screened"]}).data.decode()
    assert "1 people" in page or "1 person" in page or "<strong>1 people" in page
    bid = _draft(admin, f_kinds=["buyer", "academy"], template_key="enquiry_ack")
    names = {r["full_name"] for r in db.all("SELECT c.full_name FROM batch_recipients r JOIN contacts c ON c.id = "
                                            "r.contact_id WHERE r.batch_id = ?", (bid,))}
    assert names == {"Inv One", "Priya Academy"}
    s = I.batch_summary(db, bid)
    assert s["eligible_now"] == 2                     # the academy inquiry contacted us: contact consent recorded once
    nobody = admin.post("/inbox/batches", {"action": "draft", "audience": "custom", "name": "y",
                                           "f_kinds": ["seller"], "f_statuses": ["closed"],
                                           "template_key": "enquiry_ack"}, follow_redirects=True).data.decode()
    assert "Nobody matches these filters" in nobody


def test_upload_excel_choose_tab_and_columns(app, db, login):
    from openpyxl import Workbook
    existing = _buyer(db, "9300660010", "Already Here")
    cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (existing,))
    stop = _buyer(db, "9300660011", "Said Stop")
    stop_cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (stop,))
    with app.test_request_context():
        I.record_inbound(db, "919300660011", "STOP", "wamid.bc-stop")
    wb = Workbook()
    ws = wb.active
    ws.title = "Old list"
    ws.append(["x"])
    ws2 = wb.create_sheet("Investors Nov")
    ws2.append(["Full Name", "Mobile No", "Preferred Area", "Notes"])
    ws2.append(["Kiran Rao", "98490 12345", "Kondapur", ""])
    ws2.append(["Already Here", "+91 93006 60010", "", "existing"])            # matched, area from the default
    ws2.append(["Repeat Kiran", "9849012345", "Gachibowli", ""])               # same number again
    ws2.append(["Bad Number", "12345", "Madhapur", ""])
    ws2.append(["Said Stop", "9300660011", "Kukatpally", ""])
    buf = io.BytesIO()
    wb.save(buf)
    admin = login("admin@t.test")
    r = admin.post("/inbox/batches/upload", {"file": (io.BytesIO(buf.getvalue()), "investors.xlsx")},
                   content_type="multipart/form-data")
    assert r.status_code == 302 and "/batches/upload/" in r.headers["Location"]
    uid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    page = admin.get(f"/inbox/batches/upload/{uid}?tab=Investors%20Nov&template_key=franchise_invite").data.decode()
    assert "Preferred Area" in page and "Kiran Rao" in page and "{area} from column" in page
    before = db.scalar("SELECT COUNT(*) FROM contacts")
    r = admin.post(f"/inbox/batches/upload/{uid}", {"tab": "Investors Nov", "template_key": "franchise_invite",
                                                    "phone_col": "1", "name_col": "0", "var_col_area": "2",
                                                    "var_default_area": "Hyderabad", "consent_declared": "1",
                                                    "name": "Nov investors"})
    assert r.status_code == 302, r.data.decode()[:800]
    bid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    assert db.scalar("SELECT COUNT(*) FROM contacts") == before + 1                 # only Kiran is new
    rec = {x["contact_id"]: x for x in db.all("SELECT * FROM batch_recipients WHERE batch_id = ?", (bid,))}
    assert len(rec) == 3 and cid in rec and stop_cid in rec
    assert json.loads(rec[cid]["variables"]).get("area") in (None, "")              # empty cell -> the default later
    assert I.opted_out(db, stop_cid)                                                 # STOP is never overridden
    page = admin.get(f"/inbox/batches/{bid}").data.decode()
    assert "Meta pre-flight" in page and "List: investors.xlsx · Investors Nov" in page
    admin.post(f"/inbox/batches/{bid}", {"action": "approve"})
    admin.post(f"/inbox/batches/{bid}", {"action": "send"})
    bodies = {m["body"] for m in db.all("SELECT body FROM messages WHERE batch_id = ?", (bid,))}
    assert any(b.startswith("Hello Kiran") and "in Kondapur" in b for b in bodies)
    assert any(b.startswith("Hello Already") and "in Hyderabad" in b for b in bodies)
    assert db.scalar("SELECT COUNT(*) FROM messages WHERE batch_id = ?", (bid,)) == 2            # not the STOP person
    assert login("buyer@t.test").post("/inbox/batches/upload", {"link": "x"}).status_code in (302, 403)


def test_google_sheet_link_and_columns_with_empty_cells(app, db, login, monkeypatch):
    from teamos.domain import connected_sheets as CS
    csv = "Name,WhatsApp,City\nAsha,9300660020,Pune\nMeena,9300660021,\n".encode()
    monkeypatch.setattr(CS, "fetch", lambda url: ("google-sheet-abc.csv", csv))
    admin = login("admin@t.test")
    r = admin.post("/inbox/batches/upload", {"link": "https://docs.google.com/spreadsheets/d/abc123/edit"})
    uid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    r = admin.post(f"/inbox/batches/upload/{uid}", {"tab": BC.load_upload(db, uid)["tabs"][0]["name"],
                                                    "template_key": "market_update", "phone_col": "1",
                                                    "name_col": "0", "var_col_area": "2", "consent_declared": "1"})
    bid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    rows = {x["full_name"]: x for x in db.all("SELECT r.*, c.full_name FROM batch_recipients r JOIN contacts c ON "
                                              "c.id = r.contact_id WHERE batch_id = ?", (bid,))}
    assert rows["Asha"]["status"] == "pending"
    assert rows["Meena"]["status"] == "suppressed" and "no value for {area}" in rows["Meena"]["reason"]
    checks = {c["label"]: c for c in BC.preflight(db, bid)}
    assert "Rows without a value" in checks
    missing = admin.post(f"/inbox/batches/upload/{uid}", {"tab": BC.load_upload(db, uid)["tabs"][0]["name"],
                                                          "template_key": "market_update", "phone_col": "1"},
                         follow_redirects=True).data.decode()
    assert "Choose a column for {area} or type one value for everyone" in missing


def test_preflight_blocks_what_meta_would_refuse(app, db, login, monkeypatch):
    _buyer(db, "9300660030", "Live Person")
    admin = login("admin@t.test")
    bid = _draft(admin, f_kinds=["buyer"], template_key="enquiry_ack")
    # live mode, but the template is not approved by Meta
    live = {"live": True, "label": "Live", "note": "", "missing": []}
    monkeypatch.setattr(messaging, "whatsapp_status", lambda cfg=None: live)
    db.execute("UPDATE message_templates SET status = 'approved_local', meta_status = 'PENDING', meta_issue = "
               "'Meta status is pending.' WHERE key = 'enquiry_ack'")
    page = admin.post(f"/inbox/batches/{bid}", {"action": "approve"}, follow_redirects=True).data.decode()
    assert "Not approved" in page and "Approved by Meta" in page
    assert db.scalar("SELECT status FROM batches WHERE id = ?", (bid,)) == "draft"
    # approved by Meta, but the number's quality is red
    db.execute("UPDATE message_templates SET status = 'provider_approved', meta_status = 'APPROVED', meta_issue = NULL "
               "WHERE key = 'enquiry_ack'")
    messaging.save_standing(db, {"quality": "RED", "tier": "TIER_1K", "checked_at": now_iso()})
    assert any("LOW (red)" in b for b in BC.blockers(db, bid))
    messaging.save_standing(db, {"quality": "GREEN", "tier": "TIER_1K", "checked_at": now_iso()})
    assert BC.blockers(db, bid) == []


def test_a_template_meta_calls_marketing_reaches_only_people_who_agreed_to_updates(app, db, login):
    a = _buyer(db, "9300660040", "Updates Yes")
    _buyer(db, "9300660041", "Updates No")
    db.insert("contact_consents", {"contact_id": db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (a,)),
                                   "purpose": "marketing", "channel": "whatsapp", "granted": 1, "source": "test",
                                   "captured_at": now_iso()})
    I.ensure_templates(db)
    db.execute("UPDATE message_templates SET meta_category = 'MARKETING' WHERE key = 'enquiry_ack'")
    admin = login("admin@t.test")
    bid = _draft(admin, f_kinds=["buyer"], template_key="enquiry_ack")
    s = I.batch_summary(db, bid)
    assert s["eligible_now"] == 1 and s["purpose"] == "marketing"
    assert any(c["label"] == "Meta treats it as marketing" for c in BC.preflight(db, bid))
    admin.post(f"/inbox/batches/{bid}", {"action": "approve"})
    admin.post(f"/inbox/batches/{bid}", {"action": "send"})
    assert [m["body"].split(",")[0] for m in db.all("SELECT body FROM messages WHERE batch_id = ?", (bid,))] == \
        ["Hello Updates"]


def test_google_sheet_link_from_a_second_google_account_works(app, db, login, monkeypatch):
    from teamos.domain import connected_sheets as CS
    seen = []
    monkeypatch.setattr(CS, "_download", lambda u: (seen.append(u) or (b"Name,Mobile\nAsha,9300660090\n", "text/csv")))
    admin = login("admin@t.test")
    r = admin.post("/inbox/batches/upload", {"link": "https://docs.google.com/spreadsheets/u/1/d/"
                                                     "1BiGuDa3Vm3LQmc4S3_qsXYZabcdefgh12345/edit#gid=0"})
    assert "/batches/upload/" in r.headers["Location"] and "1BiGuDa3Vm3LQmc4S3_qsXYZabcdefgh12345" in seen[0]
    bad = admin.post("/inbox/batches/upload", {"link": "https://example.com/not-a-sheet"}, follow_redirects=True)
    page = bad.data.decode()
    assert "Paste a Google Sheets link" in page.split('id="upload"', 1)[1]           # the error is inside the card


def _sent_batch(app, db, login, n=3):
    for i in range(n):
        _buyer(db, f"93006601{i:02d}", f"Person {i}")
    admin = login("admin@t.test")
    bid = _draft(admin, f_kinds=["buyer"], template_key="enquiry_ack")
    return admin, bid


def test_preview_test_send_and_schedule(app, db, login):
    admin, bid = _sent_batch(app, db, login)
    page = admin.get(f"/inbox/batches/{bid}").data.decode()
    assert "Exactly as <strong>Person" in page and "Hello Person" in page
    r = admin.post(f"/inbox/batches/{bid}", {"action": "test"}, follow_redirects=True).data.decode()
    assert "Add your own WhatsApp number" in r                                        # admin has no number yet
    db.execute("UPDATE users SET wa_number = '+919000000001' WHERE email = 'admin@t.test'")
    r = admin.post(f"/inbox/batches/{bid}", {"action": "test"}, follow_redirects=True).data.decode()
    assert "Test sent to your WhatsApp" in r
    assert db.scalar("SELECT COUNT(*) FROM messages WHERE batch_id = ?", (bid,)) == 0  # a test is not a send
    admin.post(f"/inbox/batches/{bid}", {"action": "approve"})
    admin.post(f"/inbox/batches/{bid}", {"action": "schedule", "at": "2030-01-05T10:30"})
    assert "Scheduled for" in admin.get(f"/inbox/batches/{bid}").data.decode()
    from teamos.domain import broadcast as BCm
    with app.test_request_context():
        assert BCm.start_due(db) == ""                                                # not yet
        db.execute("UPDATE batches SET counts = ? WHERE id = ?",
                   (json.dumps({"state": "scheduled", "at": "2020-01-01T00:00:00Z",
                                "by": user(db, "admin@t.test")["id"]}), bid))
        assert "#" in BCm.start_due(db)
    assert db.scalar("SELECT COUNT(*) FROM messages WHERE batch_id = ?", (bid,)) == 3


def test_results_filters_csv_and_retarget(app, db, login):
    admin, bid = _sent_batch(app, db, login)
    admin.post(f"/inbox/batches/{bid}", {"action": "approve"})
    admin.post(f"/inbox/batches/{bid}", {"action": "send"})
    msgs = db.all("SELECT * FROM messages WHERE batch_id = ? ORDER BY id", (bid,))
    with app.test_request_context():
        I.apply_status(db, msgs[0]["provider_message_id"], "read")
        I.apply_status(db, msgs[1]["provider_message_id"], "delivered")
        I.record_inbound(db, db.scalar("SELECT phone FROM conversations WHERE id = ?",
                                       (msgs[0]["conversation_id"],)).lstrip("+"), "Yes interested", "wamid.rt1")
    seg = BC.segment_counts(db, bid)
    assert seg["read"] == 1 and seg["delivered"] == 2 and seg["replied"] == 1 and seg["not_read"] == 2
    page = admin.get(f"/inbox/batches/{bid}?show=not_read").data.decode()
    assert "Sent but not read" in page and page.count("✓✓ delivered") + page.count("✓ sent") == 2
    csv = admin.get(f"/inbox/batches/{bid}/results.csv")
    assert csv.mimetype == "text/csv" and "replied" in csv.data.decode() and csv.data.decode().count("\n") == 4
    r = admin.post(f"/inbox/batches/{bid}", {"action": "retarget", "segment": "not_read", "template_key": "enquiry_ack"})
    nid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    assert nid != bid and db.scalar("SELECT COUNT(*) FROM batch_recipients WHERE batch_id = ?", (nid,)) == 2
    assert db.scalar("SELECT status FROM batches WHERE id = ?", (nid,)) == "draft"
    lst = admin.get("/inbox/batches").data.decode()
    assert "Replied" in lst and "33%" in lst                                          # 1 of 3 read / replied


def test_stages_are_picked_per_vertical_and_the_count_is_live(app, db, login):
    from test_matching import seller
    b1 = _buyer(db, "9300660120", "Inv Connected")
    db.execute("UPDATE opportunities SET stage = 'connected' WHERE id = ?", (b1,))
    s1 = seller(db, phone="9300660121", salon="Owner Connected")
    db.execute("UPDATE opportunities SET stage = 'connected', status = 'active' WHERE id = ?", (s1,))
    admin = login("admin@t.test")
    r = admin.get("/inbox/batches/count?f_kinds=buyer&f_kinds=seller&f_stages=buyer:connected")
    assert r.get_json() == {"n": 1}                                   # the salon owner at "connected" is not included
    assert admin.get("/inbox/batches/count?f_kinds=buyer&f_kinds=seller&f_stages=buyer:connected"
                     "&f_stages=seller:connected").get_json() == {"n": 2}
    page = admin.get("/inbox/batches").data.decode()
    assert 'value="seller:connected"' in page and 'value="academy:new"' in page and "data-live-count" in page
