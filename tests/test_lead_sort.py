"""Others → "To sort": leads whose type is not clear (and seminar enquiries) wait here; WhatsApp replies fill their
fields; the team sorts each one after the call. Leads whose type IS clear go straight to their own module."""
from conftest import user
from test_seminar import _ad, _lead
from test_wa_e2e import Phone, wa  # noqa: F401 — the WhatsApp fixture and fake phone
from test_wa_leads import AD, _payload

from teamos.domain import inbox as I
from teamos.domain import inquiries as Q
from teamos.domain import lead_sort as LS


def _ld(db, phone):
    return LS.open_lead(db, phone) or db.one("SELECT * FROM inquiries WHERE kind = 'lead' AND phone_normalized = ?",
                                             (phone,))


def test_reading_whatsapp_messages():
    assert LS.read("Hello! Can I get more info on this?") == {}
    got = LS.read("Class tilugulo untumda, fee entha")
    assert got["language"] == "Telugu" and "Fee / cost" in got["asked_about"] and "Language" in got["asked_about"]
    assert LS.read("Thanks, your payment of ₹ 499.00 is successful!")["seminar_paid"].startswith("Says paid")
    assert LS.read("State -anantpur mam")["_city"] == "Anantapur"
    assert LS.read("Details regarding magic finger")["course_interest"] == "Magic finger"
    assert "Asked for a call" in LS.read("Please cl me")["asked_about"]
    assert "Recordings" in LS.read("Oka vela class miss aythe recorded video isthara")["asked_about"]
    assert LS.from_name("Renuka Beauty Parlour")["who"] == "Salon / parlour owner"
    assert LS.from_name("Sudha") == {}


def test_clear_leads_go_to_their_module_unclear_ones_to_others(app, db, login):
    login("admin@t.test").post("/records/wa-chats", {"on": "1"})          # ordinary new chats become leads
    with app.app_context():
        I.ingest_webhook(db, _payload("wamid.s1", "919300700001", "I want to sell my salon in Kukatpally"))
        I.ingest_webhook(db, _payload("wamid.s2", "919300700002", "I want to invest in a salon"))
        I.ingest_webhook(db, _payload("wamid.s3", "919300700003", "Hi, I want details", referral=AD))
        I.ingest_webhook(db, _payload("wamid.s4", "919300700004", "hi, interested", name="Kusuma Beauty & Makeovers"))
        I.ingest_webhook(db, _payload("wamid.s5", "919300700004", "Fee entha? Telugu lo untunda?"))
    kind = {r["p"]: r["kind"] for r in db.all("SELECT c.phone_normalized AS p, o.kind FROM opportunities o "
                                              "JOIN contacts c ON c.id = o.contact_id")}
    assert kind["+919300700001"] == "seller" and kind["+919300700002"] == "buyer" and kind["+919300700003"] == "buyer"
    assert "+919300700004" not in kind                                      # not clear: no guess
    ld = _ld(db, "+919300700004")
    assert ld["kind"] == "lead" and ld["ref_code"].startswith("LD-") and ld["status"] == "new"
    a = Q.answers_of(ld)
    assert a["who"] == "Salon / parlour owner" and a["business_name"].startswith("Kusuma")      # from the name
    assert a["language"] == "Telugu" and "Fee / cost" in a["asked_about"]                     # from the replies
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'inquiry' AND entity_id = ? AND status = 'open'",
                     (ld["id"],)) == 1
    page = login("seller@t.test").get("/others/?kind=lead").data.decode()
    assert "To sort" in page and "Kusuma" in page


def test_seminar_enquiry_lands_in_to_sort_and_fills_from_the_chat(wa, db, campaign, login):
    _ad(wa, db)
    p = Phone(wa, db, "919300990101", "Renuka Beauty Parlour")
    p.say("Hello! Can I get more info on this?")
    p.say("Class tilugulo untumda")
    p.say("State -anantpur mam")
    ld = _ld(db, "+919300990101")
    assert ld, "a seminar enquiry is a lead to sort"
    a = Q.answers_of(ld)
    assert a["_academy_lead_id"] == _lead(db, "919300990101")["id"]           # the seat stays in the Academy
    assert "Seminar / workshop" in a["wants"] and a["language"] == "Telugu" and ld["city"] == "Anantapur"
    assert not _lead(db, "919300990101")["next_follow_up_at"]                 # one first call, on the lead
    page = login("seller@t.test").get(f"/others/{ld['id']}").data.decode()
    assert "Sort this lead" in page and "Telugu" in page and "Anantapur" in page


def test_team_member_testing_the_seminar_is_not_a_lead(wa, db, campaign):
    _ad(wa, db)
    Phone(wa, db, "919490053303", "Seller Staff").say("Hello! Can I get more info on this?")
    assert not _ld(db, "+919490053303")


def test_sorting_makes_the_record_with_what_we_know(app, db, login):
    with app.app_context():
        login("admin@t.test").post("/records/wa-chats", {"on": "1"})
        I.ingest_webhook(db, _payload("wamid.t1", "919300700011", "hello", name="Glow Salon Kurnool"))
        I.ingest_webhook(db, _payload("wamid.t2", "919300700011", "please call me, I am from Kurnool"))
    ld = _ld(db, "+919300700011")
    c = login("seller@t.test")
    r = c.post(f"/others/{ld['id']}/sort", {"to": "seller", "note": "Wants to sell in 3 months"})
    assert r.status_code == 302 and "/sellers/" in r.headers["Location"]
    opp = db.one("SELECT o.*, b.name AS salon, b.city FROM opportunities o JOIN salon_businesses b ON "
                 "b.id = o.business_id WHERE o.kind = 'seller'")
    assert opp["salon"].startswith("Glow Salon") and opp["city"] == "Kurnool"
    note = db.scalar("SELECT body FROM activities WHERE entity_type = 'opportunity' AND entity_id = ? AND body LIKE "
                     "'Sorted from%'", (opp["id"],))
    assert "Asked for a call" in note and ld["ref_code"] in note
    done = Q.load(db, ld["id"])
    assert done["status"] == "sorted" and done["a"]["_moved_to"] == f"/sellers/{opp['id']}"
    assert not db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'inquiry' AND entity_id = ? AND "
                         "status = 'open'", (ld["id"],))
    assert "Open their record" in c.get(f"/others/{ld['id']}").data.decode()
    assert "already sorted" in c.post(f"/others/{ld['id']}/sort", {"to": "buyer"},
                                      follow_redirects=True).data.decode()


def test_sorting_into_academy_and_job(app, db, login):
    with app.app_context():
        login("admin@t.test").post("/records/wa-chats", {"on": "1"})
        I.ingest_webhook(db, _payload("wamid.u1", "919300700021", "hello", name="Anu"))
        I.ingest_webhook(db, _payload("wamid.u2", "919300700022", "hello", name="Ravi"))
    c = login("admin@t.test")
    r = c.post(f"/others/{_ld(db, '+919300700021')['id']}/sort", {"to": "academy"})
    assert "/academy/leads/" in r.headers["Location"]
    r = c.post(f"/others/{_ld(db, '+919300700022')['id']}/sort", {"to": "job"})
    assert "/staff/candidates/" in r.headers["Location"]


def test_seminar_backfill_once(app, db):
    from teamos.domain import academy as A
    from teamos.timeutil import now_iso
    cid = A.ensure_seminar(db)
    lid = db.insert("academy_leads", {"full_name": "Suma", "phone_normalized": "+919300700031", "course_id": cid,
                                      "stage": "new", "source": "whatsapp", "source_detail": "Asked about the seminar",
                                      "counsellor_id": user(db, "seller@t.test")["id"], "created_at": now_iso(),
                                      "updated_at": now_iso()})
    assert LS.seminar_backfill(db, "2000-01-01") == 1
    assert LS.seminar_backfill(db, "2000-01-01") == 0
    assert Q.answers_of(_ld(db, "+919300700031"))["_academy_lead_id"] == lid
