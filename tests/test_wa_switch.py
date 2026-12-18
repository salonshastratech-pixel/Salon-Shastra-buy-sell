"""One-click Stop / Start of all outgoing WhatsApp (admin)."""
from test_inbox_workspace import _chat

from teamos import messaging
from teamos.domain import automations as A
from teamos.domain import wa_switch as WS


def test_only_admins_switch_and_it_is_audited(app, db, login):
    assert login("seller@t.test").post("/whatsapp/switch", {"stop": "1"}).status_code == 403
    a = login("admin@t.test")
    page = a.get("/whatsapp/").get_data(as_text=True)
    assert "Stop sending" in page and "WhatsApp sending is STOPPED" not in page
    r = a.post("/whatsapp/switch", {"stop": "1", "note": "testing the switch"})
    assert r.status_code == 302 and WS.is_stopped(db)
    page = a.get("/whatsapp/").get_data(as_text=True)
    assert "WhatsApp sending is STOPPED" in page and "Start sending" in page and "testing the switch" in page
    # the banner is on every page, for everyone; only admins get the Start button
    s = login("seller@t.test").get("/sellers/").get_data(as_text=True)
    assert "WhatsApp sending is STOPPED" in s and "Start sending" not in s
    a = login("admin@t.test")
    a.post("/whatsapp/switch", {"stop": "0", "back": "/sellers/"})
    assert not WS.is_stopped(db)
    assert db.scalar("SELECT COUNT(*) FROM audit_events WHERE action IN ('whatsapp.stopped', 'whatsapp.started')") == 2


def test_stopped_means_nothing_goes_out_but_messages_still_arrive(app, db, login):
    conv = _chat(app, db, login, "919300700001", "Hi, I want to sell my salon")
    a = login("admin@t.test")
    a.post("/whatsapp/switch", {"stop": "1"})
    before = db.scalar("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND status <> 'suppressed'")
    r = a.post(f"/inbox/{conv['id']}/send", {"text": "Hello from the team"}, follow_redirects=True)
    assert "stopped" in r.get_data(as_text=True)
    assert db.scalar("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND status <> 'suppressed'") == before
    with app.test_request_context():
        p = messaging.provider()
        assert p.name == "stopped" and p.send("+919300700001", "x")["status"] == "suppressed"
        assert p.send_payload("+919300700001", {"type": "text"})["status"] == "suppressed"
        assert any("stopped" in b for b in A.bulk_send_blockers(db))
    # incoming still recorded
    _chat(app, db, login, "919300700001", "Are you there?")
    assert db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND direction = 'in'", (conv["id"],)) == 2
    # start again: sending works
    login("admin@t.test").post("/whatsapp/switch", {"stop": "0"})
    with app.test_request_context():
        assert messaging.provider().name != "stopped"
        assert not any("stopped" in b for b in A.bulk_send_blockers(db))


def test_chats_header_has_the_button_for_admins(app, db, login):
    a = login("admin@t.test")
    assert "Stop WhatsApp" in a.get("/inbox/").get_data(as_text=True)
    assert "Stop WhatsApp" not in login("seller@t.test").get("/inbox/").get_data(as_text=True)
