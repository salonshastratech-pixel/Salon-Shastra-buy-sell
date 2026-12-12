"""WhatsApp inbox panel: chat list + whole conversation on one page, replying in place, live refresh;
and the manual 'Sync all sheets now' button. Fake numbers only; WhatsApp stays in test mode."""
from teamos.domain import connected_sheets as CS
from teamos.domain import inbox as I


def _chat(db, phone="919300770001", text="Is the Kondapur salon still available?"):
    m = I.record_inbound(db, phone, text, "sim-" + phone + text[:3], provider="mock-whatsapp")
    return m["conversation_id"]


def test_the_inbox_shows_the_list_and_the_whole_chat_side_by_side(app, db, login):
    cid = _chat(db)
    _chat(db, text="And what is the rent?")
    admin = login("admin@t.test")
    page = admin.get("/inbox/?q=open").data.decode()
    assert 'id="chat-list"' in page and "Pick a chat" in page and "919300770001" in page
    page = admin.get(f"/inbox/?q=open&c={cid}").data.decode()
    assert "Is the Kondapur salon still available?" in page and "And what is the rent?" in page   # the whole chat
    assert 'id="chat-form"' in page and 'class="chat-item unread on"' not in page                   # opened = read
    assert admin.get(f"/inbox/{cid}").status_code == 200          # old links still open the same panel
    assert db.scalar("SELECT unread FROM conversations WHERE id = ?", (cid,)) == 0


def test_replying_in_place_and_new_messages_arrive_by_themselves(app, db, login):
    cid = _chat(db)
    admin = login("admin@t.test")
    first = admin.get(f"/inbox/{cid}/poll?after=0").get_json()
    last = first["last"]
    assert "Kondapur" in first["html"] and first["window_open"]
    r = admin.post(f"/inbox/{cid}/send", data={"mode": "text", "text": "Yes, it is! May I know your name?"},
                   headers={"X-Requested-With": "fetch"})
    assert r.is_json and r.get_json()["ok"], r.get_json()
    _chat(db, text="I am Ravi")
    new = admin.get(f"/inbox/{cid}/poll?after={last}&day=x").get_json()
    assert "May I know your name?" in new["html"] and "I am Ravi" in new["html"] and new["last"] > last
    assert admin.get(f"/inbox/{cid}/poll?after={new['last']}").get_json()["html"] == ""
    lst = admin.get("/inbox/list?q=open").get_json()
    assert "I am Ravi" in lst["html"]
    # an empty reply is refused with a reason, still on the same page
    bad = admin.post(f"/inbox/{cid}/send", data={"mode": "text", "text": " "}, headers={"X-Requested-With": "fetch"})
    assert bad.get_json()["ok"] is False and bad.get_json()["message"]


def test_sync_all_sheets_now_checks_every_connected_sheet(app, db, login, monkeypatch):
    from test_smart_import import workbook
    monkeypatch.setattr(CS, "fetch", lambda u: ("sheet.xlsx", workbook()))
    lead = login("lead@t.test")
    page = lead.get("/imports/").data.decode()
    assert "Sync all sheets now" not in page                         # nothing connected yet
    for n, k in (("Ads", "1AbCdEfGhIjKlMnOpQrStUvWxYz0000001"), ("Pilot", "1AbCdEfGhIjKlMnOpQrStUvWxYz0000002")):
        lead.post("/imports/sheets", {"name": n, "link": f"https://docs.google.com/spreadsheets/d/{k}/edit"})
    db.execute("UPDATE connected_sheets SET last_checked_at = NULL")
    r = lead.post("/imports/sheets/sync", follow_redirects=True).data.decode()
    assert "Synced:" in r and "Ads:" in r and "Pilot:" in r
    assert db.scalar("SELECT COUNT(*) FROM connected_sheets WHERE last_checked_at IS NOT NULL") == 2
    assert "Sync all sheets now" in lead.get("/imports/").data.decode()
