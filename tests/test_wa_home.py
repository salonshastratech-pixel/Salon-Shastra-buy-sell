"""WhatsApp Home: one simple screen — what needs me, today's numbers, the big jobs — and the plain menu."""
from conftest import user

from teamos.timeutil import now_iso


def test_home_shows_what_needs_you(app, db, login):
    me = user(db, "seller@t.test")
    now = now_iso()
    cid = db.insert("conversations", {"phone": "+919300660001", "status": "open", "assigned_to": me["id"], "unread": 2,
                                      "last_message_at": now, "last_inbound_at": now, "created_at": now,
                                      "updated_at": now})
    db.insert("messages", {"conversation_id": cid, "direction": "in", "kind": "text", "body": "hi", "status": "read",
                           "provider": "mock", "created_at": now})
    page = login("seller@t.test").get("/whatsapp/").data.decode()
    assert "Needs you now" in page and "chats waiting for your reply" in page and "Send to many" in page
    assert "Auto-replies" not in page                                       # admin-only tools hidden from the team
    admin = login("admin@t.test").get("/whatsapp/").data.decode()
    assert "Auto-replies" in admin and "Message wording" in admin and "WhatsApp is in test mode" in admin


def test_every_whatsapp_page_has_the_simple_tabs(app, db, login):
    c = login("admin@t.test")
    for url in ("/whatsapp/", "/inbox/", "/inbox/batches", "/admin/wa-flows/", "/admin/wa-flows/smart",
                "/admin/wa-flows/media", "/admin/templates", "/admin/whatsapp"):
        page = c.get(url).data.decode()
        assert 'href="/whatsapp/"' in page and "Send to many" in page and "Message wording" in page, url
    assert "Menus & questions" in c.get("/admin/wa-flows/smart").data.decode()
    menu = c.get("/").data.decode()
    assert ">WhatsApp<" in menu or "WhatsApp</span>" in menu
