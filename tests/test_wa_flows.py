"""WhatsApp reply flows: an unknown number chooses a category (the lead is created in the right place), menus with
buttons and media per category, taps send the form / the investor deck / book a call-back with the advisor's number,
keywords, after-hours, and the admin panel with the media library. Test mode: nothing leaves the server."""
import base64
import io
import json

import pytest

from conftest import user

from teamos import messaging
from teamos.domain import buyers as B
from teamos.domain import inbox as I
from teamos.domain import wa_flows as WF

JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 200


@pytest.fixture
def flows(app, db, monkeypatch):
    app.config["AUTO_WHATSAPP"] = True
    db.execute("UPDATE users SET wa_number = '+919014817273' WHERE email = 'buyer@t.test'")
    db.execute("UPDATE users SET wa_number = '+919490053303' WHERE email = 'seller@t.test'")
    monkeypatch.setattr(WF, "after_hours", lambda at=None: False)
    return app


def _hook(app, db, payload):
    with app.test_request_context():
        return I.ingest_webhook(db, payload)


def _msg(phone, mid, text=None, reply=None, name="Ravi Kumar"):
    m = {"from": phone, "id": mid, "timestamp": "1767000000"}
    if reply:
        m.update({"type": "interactive", "interactive": {"type": "list_reply", "list_reply": reply}})
    else:
        m.update({"type": "text", "text": {"body": text}})
    return {"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": "PN1"},
                                              "contacts": [{"wa_id": phone, "profile": {"name": name}}],
                                              "messages": [m]}}]}]}


def _out(db, phone):
    return db.all("SELECT m.* FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE c.phone = ? AND "
                  "m.direction = 'out' ORDER BY m.id", ("+" + phone.lstrip("+"),))


def test_unknown_number_chooses_investor_and_gets_the_menu_with_advisor(flows, db):
    _hook(flows, db, _msg("919300440001", "w1", "Hi"))
    out = _out(db, "919300440001")
    assert out[0]["template_key"] == "flow:start" and "Which" not in out[0]["body"][:0]
    assert "I own a salon | I want to invest / own a salon | Academy courses | Job in a salon" in out[0]["body"]
    _hook(flows, db, _msg("919300440001", "w2", reply={"id": "f:start:1", "title": "I want to invest / own a salon"}))
    opp = db.one("SELECT o.* FROM opportunities o JOIN contacts c ON c.id = o.contact_id WHERE c.phone_normalized = ?",
                 ("+919300440001",))
    assert opp and opp["kind"] == "buyer" and opp["source"] == "whatsapp"
    menu = _out(db, "919300440001")[-1]
    assert menu["template_key"] == "flow:buyer_menu" and "Franchise models" in menu["body"]
    assert "Ravi" in menu["body"]
    owner = db.one("SELECT * FROM users WHERE id = ?", (opp["primary_owner_id"],))
    assert owner["full_name"].split()[0] in menu["body"]


def test_investor_taps_franchise_models_and_call_me(flows, db):
    admin = user(db, "admin@t.test")
    bid = B.create_lead(db, admin, {"full_name": "Sita Rao", "phone": "9300440002", "city": "Hyderabad",
                                    "source": "meta_lead", "consent_contact": "1",
                                    "owner_id": str(user(db, "buyer@t.test")["id"])})["opportunity_id"]
    _hook(flows, db, _msg("919300440002", "w3", "menu", name="Sita"))
    assert _out(db, "919300440002")[-1]["template_key"] == "flow:buyer_menu"
    _hook(flows, db, _msg("919300440002", "w4", reply={"id": "f:buyer_menu:0", "title": "Franchise models"}))
    deck = _out(db, "919300440002")[-1]
    assert "Franchise & Partnership Models" in deck["body"] and "/m/" in deck["body"]
    _hook(flows, db, _msg("919300440002", "w5", reply={"id": "f:buyer_menu:2", "title": "Talk to my advisor"}))
    booked = _out(db, "919300440002")[-1]
    assert booked["template_key"] == "flow:callback_booked" and "Harika" in booked["body"] and "+91 90148 17273" in booked["body"]
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_id = ? AND title LIKE 'Asked for a call on WhatsApp%'",
                     (bid,)) == 1
    assert db.scalar("SELECT COUNT(*) FROM activities WHERE entity_id = ? AND body LIKE 'Tapped %'", (bid,)) == 2


def test_not_interested_and_opted_out_and_unknown_text(flows, db):
    admin = user(db, "admin@t.test")
    bid = B.create_lead(db, admin, {"full_name": "Mohan", "phone": "9300440003", "city": "Hyderabad",
                                    "source": "meta_lead", "consent_contact": "1",
                                    "owner_id": str(user(db, "buyer@t.test")["id"])})["opportunity_id"]
    _hook(flows, db, _msg("919300440003", "w6", "Not interested"))
    assert _out(db, "919300440003")[-1]["template_key"] == "flow:not_interested"
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_id = ? AND title LIKE 'Said “not interested”%'", (bid,)) == 1
    n = len(_out(db, "919300440003"))
    _hook(flows, db, _msg("919300440003", "w7", "Thanks, will discuss with my wife and let you know"))
    assert len(_out(db, "919300440003")) == n                    # not understood: waits for the team
    _hook(flows, db, _msg("919300440003", "w7b", "What is the price for Kondapur?"))
    assert _out(db, "919300440003")[-1]["template_key"] == "flow:advisor"     # price: their advisor's number
    _hook(flows, db, _msg("919300440003", "w8", "STOP"))
    _hook(flows, db, _msg("919300440003", "w9", "menu"))
    assert all(not m["template_key"].startswith("flow:buyer_menu") for m in _out(db, "919300440003"))


def test_academy_choice_creates_an_academy_learner_and_a_call(flows, db):
    _hook(flows, db, _msg("919300440004", "a1", "hello", name="Priya"))
    _hook(flows, db, _msg("919300440004", "a2", reply={"id": "f:start:2", "title": "Academy courses"}, name="Priya"))
    lead = db.one("SELECT * FROM academy_leads WHERE phone_normalized = ?", ("+919300440004",))
    assert lead and lead["full_name"] == "Priya" and lead["source"] == "whatsapp" and lead["counsellor_id"]
    assert not db.scalar("SELECT COUNT(*) FROM inquiries WHERE phone_normalized = ?", ("+919300440004",))
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'academy_lead' AND entity_id = ? AND "
                     "status = 'open'", (lead["id"],)) == 1
    _hook(flows, db, _msg("919300440004", "a3", reply={"id": "f:academy_courses:0", "title": "Apply now"}))
    assert _out(db, "919300440004")[-1]["template_key"] == "flow:callback_booked"   # the counsellor calls them
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'academy_lead' AND entity_id = ? AND title LIKE "
                     "'Asked for a call%'", (lead["id"],)) == 1
    # their answers land on the learner
    _hook(flows, db, _msg("919300440004", "a4", reply={"id": "f:academy_menu:1", "title": "Quick details"}))
    _hook(flows, db, _msg("919300440004", "a5", "makeup course"))
    lead = db.one("SELECT l.*, c.name AS course FROM academy_leads l LEFT JOIN academy_courses c ON c.id = l.course_id "
                  "WHERE l.id = ?", (lead["id"],))
    assert lead["course"] == "Makeup Master Class (30 days)"
    assert db.scalar("SELECT COUNT(*) FROM activities WHERE entity_type = 'academy_lead' AND entity_id = ? AND body "
                     "LIKE 'WhatsApp answer — %'", (lead["id"],)) == 1


def test_after_hours_answers_once(flows, db, monkeypatch):
    admin = user(db, "admin@t.test")
    B.create_lead(db, admin, {"full_name": "Late Larry", "phone": "9300440005", "city": "Hyderabad",
                              "source": "meta_lead", "consent_contact": "1",
                              "owner_id": str(user(db, "buyer@t.test")["id"])})
    monkeypatch.setattr(WF, "after_hours", lambda at=None: True)
    _hook(flows, db, _msg("919300440005", "h1", "Is the salon still available?"))
    _hook(flows, db, _msg("919300440005", "h2", "Hello?? anyone"))
    _hook(flows, db, _msg("919300440005", "h3", "??"))
    keys = [m["template_key"] for m in _out(db, "919300440005")]
    assert keys == ["flow:buyer_menu", "flow:after_hours"]     # first chat: their menu; then the night note, once


def test_admin_builds_a_step_with_an_image_and_buttons(flows, db, login):
    admin = login("admin@t.test")
    assert "/admin/whatsapp" in admin.get("/tools").data.decode()
    r = admin.post("/admin/wa-flows/media", {"title": "Salon makeover", "file": (io.BytesIO(JPG), "makeover.jpg")},
                   content_type="multipart/form-data")
    assert r.status_code == 302
    m = db.one("SELECT * FROM wa_media")
    assert m["kind"] == "image" and base64.b64decode(m["data"]) == JPG
    pub = flows.test_client().get(f"/wa/m/{m['token']}.jpg")               # what Meta downloads — no login
    assert pub.status_code == 200 and pub.data == JPG and pub.mimetype == "image/jpeg"
    bad = admin.post("/admin/wa-flows/media", {"file": (io.BytesIO(b"hello world"), "x.txt")},
                     content_type="multipart/form-data", follow_redirects=True).data.decode()
    assert "WhatsApp accepts" in bad
    WF.ensure_steps(db)
    sid = db.scalar("SELECT id FROM wa_flow_steps WHERE key = 'buyer_menu'")
    r = admin.post(f"/admin/wa-flows/step/{sid}", {"title": "Investor menu", "body": "Hi {name}! See our salons.",
                                                   "style": "buttons", "media_id": str(m["id"]), "is_active": "1",
                                                   "opt_label_0": "Franchise models", "opt_action_0": "deck",
                                                   "opt_label_1": "Talk to my advisor", "opt_action_1": "callback"})
    assert r.status_code == 302
    page = admin.get("/admin/wa-flows/").data.decode()
    assert "See our salons." in page and f"/wa/m/{m['token']}" in page
    st = WF.step(db, "buyer_menu")
    (payload, _s), = WF.payloads(st, {"name": "Ravi", "advisor": "Harika", "phone": "x"})
    inter = payload["interactive"]
    assert inter["type"] == "button" and inter["header"]["type"] == "image"
    assert inter["header"]["image"]["link"].endswith(f"/wa/m/{m['token']}.jpg")
    assert [b["reply"]["title"] for b in inter["action"]["buttons"]] == ["Franchise models", "Talk to my advisor"]
    too_many = {"title": "x", "body": "x", "style": "buttons", "is_active": "1",
                **{f"opt_label_{i}": f"B{i}" for i in range(4)}, **{f"opt_action_{i}": "advisor" for i in range(4)}}
    page = admin.post(f"/admin/wa-flows/step/{sid}", too_many, follow_redirects=True).data.decode()
    assert "at most 3" in page
    assert login("buyer@t.test").get("/admin/wa-flows/").status_code in (302, 403)        # admins only


def test_audio_and_video_steps_are_sent_as_media(flows, db):
    admin = user(db, "admin@t.test")
    vid = WF.upload(db, admin, MP4, "tour.mp4", "Salon tour")
    WF.ensure_steps(db)
    db.execute("UPDATE wa_flow_steps SET media_id = ? WHERE key = 'seller_how'", (vid,))
    st = WF.step(db, "seller_how")
    (p, _s), = WF.payloads(st, {"name": "R", "advisor": "S", "phone": "x"})
    assert p["interactive"]["header"]["type"] == "video"
    db.execute("UPDATE wa_flow_steps SET media_id = ? WHERE key = 'after_hours'", (vid,))
    (p2, s2), = WF.payloads(WF.step(db, "after_hours"), {"name": "R", "advisor": "S", "phone": "x"})
    assert p2["type"] == "video" and p2["video"]["caption"].startswith("Thank you") and s2.startswith("[video]")


def test_whatsapp_has_its_own_section_in_tools_and_admin(flows, db, login):
    admin = login("admin@t.test")
    tools = admin.get("/tools").data.decode()
    assert '/admin/whatsapp' in tools and "E-mail, AI assistant" in tools
    hub = admin.get("/admin/whatsapp").data.decode()
    for part in ("All connection settings", "Set-up steps", "Team WhatsApp numbers", "WhatsApp standing with Meta", "Message log from Meta",
                 "/admin/wa-flows/", "/admin/templates", "/inbox/batches", "/whatsapp/", "GO LIVE"):
        assert part in hub, part
    integ = admin.get("/admin/integrations").data.decode()
    assert "Open WhatsApp" in integ and "Team WhatsApp numbers" not in integ
    r = admin.post("/admin/whatsapp", {"action": "wa_limit", "tier": "TIER_10K"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/admin/whatsapp#standing")
    assert messaging.daily_cap(db) == 10000
    for url in ("/admin/templates", "/admin/wa-flows/", "/admin/wa-flows/media", "/inbox/batches"):
        assert "Message wording" in admin.get(url).data.decode(), url               # one WhatsApp menu
    assert "Message wording" not in login("buyer@t.test").get("/inbox/batches").data.decode()   # admin-only parts


def test_salon_shastra_pictures_go_on_the_auto_replies(app, db, login):
    from teamos.domain import wa_flows as WF
    keys = WF.brand_images()
    assert {"start", "seller_menu", "buyer_menu", "after_hours"} <= set(keys)
    admin = login("admin@t.test")
    page = admin.get(url_media(app)).data.decode()
    assert "Salon Shastra picture set" in page
    with app.test_request_context():
        WF.ensure_steps(db)
    own = db.scalar("SELECT id FROM wa_flow_steps WHERE key = 'after_hours'")
    png = open(keys["start"], "rb").read()
    with app.test_request_context():
        mine = WF.upload(db, db.one("SELECT * FROM users WHERE email = 'admin@t.test'"), png, "mine.png", "Mine")
    db.execute("UPDATE wa_flow_steps SET media_id = ? WHERE id = ?", (mine, own))
    r = admin.post(url_media(app), {"action": "brand"}, follow_redirects=True).data.decode()
    assert "Salon Shastra pictures added to" in r and "kept their own picture" in r
    assert db.scalar("SELECT media_id FROM wa_flow_steps WHERE id = ?", (own,)) == mine        # own picture kept
    with_pic = db.scalar("SELECT COUNT(*) FROM wa_flow_steps WHERE media_id IS NOT NULL")
    assert with_pic == len(keys)
    n = db.scalar("SELECT COUNT(*) FROM wa_media")
    admin.post(url_media(app), {"action": "brand"})                                         # again: no duplicates
    assert db.scalar("SELECT COUNT(*) FROM wa_media") == n
    st = WF.step(db, "seller_menu")
    payload = WF.payloads(st, {"name": "A", "advisor": "B", "phone": "1"})[0][0]
    assert payload["type"] == "interactive" and payload["interactive"]["header"]["type"] == "image"


def url_media(app):
    with app.test_request_context():
        from flask import url_for
        return url_for("wa_flows.media")
