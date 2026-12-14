"""PRD v2 Phase 1 — the new inbox (chats · chat · lead card) and the 6-group menu, both behind switches that start off."""
from test_wa_leads import _payload

from teamos.domain import inbox as I
from teamos.web import navigation as N


def _chat(app, db, login, phone, text, name="Ravi Kiran"):
    login("admin@t.test").post("/records/wa-chats", {"on": "1"})          # ordinary new chats become leads
    with app.app_context():
        I.ingest_webhook(db, _payload("wamid." + phone + str(len(text)), phone, text, name=name))
    return db.one("SELECT * FROM conversations WHERE phone = ?", ("+" + phone,))


def _on(login, *names):
    a = login("admin@t.test")
    for n in names:
        r = a.post("/automations", {"key": "feature:" + n, "on": "1"})
        assert r.status_code == 302


def test_switched_off_todays_screens_are_unchanged(app, db, login):
    conv = _chat(app, db, login, "919300800001", "I want to sell my salon in Kukatpally")
    s = login("seller@t.test")
    page = s.get(f"/inbox/{conv['id']}").data.decode()
    assert "chat-info" in page and 'id="lead-card"' not in page and "<h1>Chats</h1>" in page
    assert s.post(f"/inbox/{conv['id']}/card", {"do": "temp", "etype": "opportunity", "rid": "1",
                                               "temp": "hot"}).status_code == 404
    menu = s.get("/sellers/").data.decode()
    assert "Salon Owners" in menu and ">Leads<" not in menu
    assert db.scalar("SELECT COUNT(*) FROM automation_settings WHERE key LIKE 'feature:%' AND enabled = 1") == 0


def test_only_an_admin_switches_them(app, db, login):
    assert login("seller@t.test").post("/automations", {"key": "feature:inbox_workspace_v2", "on": "1"}).status_code == 403
    page = login("admin@t.test").get("/automations").data.decode()
    assert "New screens" in page and "New inbox" in page
    _on(login, "inbox_workspace_v2")
    assert db.scalar("SELECT enabled FROM automation_settings WHERE key = 'feature:inbox_workspace_v2'") == 1
    assert db.scalar("SELECT COUNT(*) FROM audit_events WHERE action = 'feature.on'") == 1


def test_lead_card_logs_the_call_and_sets_hot_on_the_salon_owner(app, db, login):
    conv = _chat(app, db, login, "919300800002", "I want to sell my salon in Kukatpally")
    opp = db.one("SELECT o.* FROM opportunities o JOIN contacts c ON c.id = o.contact_id WHERE c.phone_normalized = ?",
                 ("+919300800002",))
    _on(login, "inbox_workspace_v2")
    s = login("seller@t.test")
    page = s.get(f"/inbox/{conv['id']}").data.decode()
    assert 'id="lead-card"' in page and opp["ref_code"] in page and "Log a call" in page and "Team note" in page
    assert 'data-ends="' in page                                                  # live 24-hour countdown
    r = s.post(f"/inbox/{conv['id']}/card", {"do": "call", "etype": "opportunity", "rid": str(opp["id"]),
                                             "outcome": "connected", "note": "Wants 25L, visit Saturday",
                                             "next_title": "Visit the salon", "next_due": "2030-01-05T10:00"})
    assert r.status_code == 302
    call = db.one("SELECT * FROM activities WHERE entity_type = 'opportunity' AND entity_id = ? AND kind = 'call'",
                  (opp["id"],))
    assert call and call["call_outcome"] == "connected" and "25L" in call["body"]
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'opportunity' AND entity_id = ? AND title = "
                     "'Visit the salon' AND status = 'open'", (opp["id"],)) == 1
    s.post(f"/inbox/{conv['id']}/card", {"do": "temp", "etype": "opportunity", "rid": str(opp["id"]), "temp": "hot"})
    assert db.scalar("SELECT lead_temperature FROM opportunities WHERE id = ?", (opp["id"],)) == "hot"
    page = s.get(f"/inbox/{conv['id']}").data.decode()
    assert "📞" in page and "Wants 25L" in page and "bubble sys event" in page.replace("  ", " ")   # shown in the chat


def test_a_lead_to_sort_shows_the_sort_buttons_and_the_call_is_logged_there(app, db, login):
    conv = _chat(app, db, login, "919300800003", "hi, interested", name="Kusuma Beauty & Makeovers")
    ld = db.one("SELECT * FROM inquiries WHERE kind = 'lead' AND phone_normalized = ?", ("+919300800003",))
    _on(login, "inbox_workspace_v2")
    s = login("seller@t.test")
    page = s.get(f"/inbox/{conv['id']}").data.decode()
    assert "Sort this lead" in page and ld["ref_code"] in page
    s.post(f"/inbox/{conv['id']}/card", {"do": "call", "etype": "inquiry", "rid": str(ld["id"]),
                                         "outcome": "connected", "note": "Runs a parlour, wants to sell"})
    assert db.scalar("SELECT status FROM inquiries WHERE id = ?", (ld["id"],)) == "contacted"
    assert "parlour" in db.scalar("SELECT body FROM activities WHERE entity_type = 'inquiry' AND entity_id = ? AND "
                                  "kind = 'call'", (ld["id"],))


def test_a_record_of_another_number_cannot_be_changed_from_this_chat(app, db, login):
    conv = _chat(app, db, login, "919300800004", "I want to sell my salon in Kukatpally")
    _chat(app, db, login, "919300800005", "I want to sell my salon in Miyapur")
    other = db.one("SELECT o.* FROM opportunities o JOIN contacts c ON c.id = o.contact_id WHERE c.phone_normalized = ?",
                   ("+919300800005",))
    _on(login, "inbox_workspace_v2")
    s = login("seller@t.test")
    r = s.post(f"/inbox/{conv['id']}/card", {"do": "temp", "etype": "opportunity", "rid": str(other["id"]), "temp": "hot"},
               follow_redirects=True)
    assert "isn&#39;t this person" in r.data.decode() or "isn't this person" in r.data.decode()
    assert db.scalar("SELECT lead_temperature FROM opportunities WHERE id = ?", (other["id"],)) != "hot"


def test_team_note_is_never_sent_on_whatsapp(app, db, login):
    conv = _chat(app, db, login, "919300800006", "I want to sell my salon")
    _on(login, "inbox_workspace_v2")
    before = db.scalar("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND provider <> 'internal'")
    login("seller@t.test").post(f"/inbox/{conv['id']}/action", {"action": "note", "note": "@Harika please call her"})
    note = db.one("SELECT * FROM messages WHERE conversation_id = ? AND provider = 'internal' ORDER BY id DESC LIMIT 1",
                  (conv["id"],))
    assert note["status"] == "suppressed" and "@Harika" in note["body"]
    assert db.scalar("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND provider <> 'internal'") == before


def test_closed_window_locks_free_text_and_offers_templates(app, db, login):
    conv = _chat(app, db, login, "919300800007", "I want to sell my salon")
    with db:
        db.execute("UPDATE conversations SET last_inbound_at = '2020-01-01T00:00:00Z' WHERE id = ?", (conv["id"],))
    _on(login, "inbox_workspace_v2")
    page = login("seller@t.test").get(f"/inbox/{conv['id']}").data.decode()
    assert "🔒" in page and 'id="chat-form"' not in page and "Send an approved template" in page


def test_every_filter_opens(app, db, login):
    conv = _chat(app, db, login, "919300800008", "I want to sell my salon")
    _on(login, "inbox_workspace_v2")
    s = login("seller@t.test")
    for q in ("open", "mine", "unassigned", "unread", "waiting", "due", "closed"):
        r = s.get(f"/inbox/?q={q}")
        assert r.status_code == 200, q
    with db:
        db.execute("UPDATE conversations SET last_outbound_at = NULL, contact_id = contact_id WHERE id = ?", (conv["id"],))
    assert f'data-cid="{conv["id"]}"' in s.get("/inbox/?q=waiting").data.decode()
    assert s.get("/inbox/list?q=due").status_code == 200
    page = s.get("/inbox/?q=due").data.decode()
    assert "Due today" in page and "Resolved" in page


def test_six_groups_keep_every_page(app, db, login):
    placed = [(p[1], tuple(sorted(p[2].items()))) for pl in N.PILLARS for _l, pages in pl["areas"] for p in pages]
    for m in N.MODULES:
        for p in m["pages"]:
            assert (p[1], tuple(sorted(p[2].items()))) in placed, p
    assert len(N.PILLARS) == 6
    _on(login, "nav_six_pillars")
    a = login("admin@t.test")
    page = a.get("/sellers/").data.decode()
    for label in ("Inbox", "Leads", "Deals", "Broadcasts", "Automations", "Reports &amp; settings"):
        assert f"<span>{label}</span>" in page, label
    assert "To sort" in page and "Academy" in page                                 # areas of Leads
    for url in ("/inbox/", "/inbox/batches", "/automations", "/academy/", "/staff/", "/others/?kind=lead",
                "/reports/", "/admin/whatsapp"):
        r = a.get(url)
        assert r.status_code in (200, 302), url
