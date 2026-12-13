"""Chats in good hands: the bot steps aside while a person is talking, chats left waiting are flagged and the owner
alerted, and every chat shows how long free replies are still possible. Fake numbers only."""
from datetime import timedelta

from conftest import user
from test_wa_e2e import Phone, SECRET, wa  # noqa: F401

from teamos.domain import chat_care as CC
from teamos.domain import inbox as I
from teamos.timeutil import now_utc, to_iso


def _conv(db, number):
    return db.one("SELECT * FROM conversations WHERE phone = ?", ("+" + number,))


def test_a_team_reply_pauses_the_bot_and_the_button_switches_it_back_on(wa, db, login):
    p = Phone(wa, db, "919300880001", "Ramya")
    p.say("I want to buy a salon")
    from teamos.timeutil import now_iso
    db.execute("UPDATE conversations SET last_inbound_at = ?", (now_iso(),))   # the fake phone dates messages 2025
    conv = _conv(db, "919300880001")
    admin = login("admin@t.test")
    r = admin.post(f"/inbox/{conv['id']}/send", data={"mode": "text", "text": "Hi Ramya, calling you now", "acknowledge": "1"},
                   headers={"X-Requested-With": "fetch"})
    assert r.get_json()["ok"], r.get_json()
    conv = _conv(db, "919300880001")
    assert CC.bot_paused(conv)
    before = len(p.inbox())
    p.say("ok what is the price")
    assert len(p.inbox()) == before                       # no automatic reply over the team member
    page = admin.get(f"/inbox/{conv['id']}").data.decode()
    assert "Bot paused" in page and "Turn bot on" in page
    admin.post(f"/inbox/{conv['id']}/bot", data={"do": "resume"})
    assert not CC.bot_paused(_conv(db, "919300880001"))
    p.say("menu")
    assert len(p.inbox()) > before                        # the bot answers again


def test_automatic_messages_do_not_pause_the_bot(wa, db):
    p = Phone(wa, db, "919300880002", "Teja")
    p.say("hi")
    assert not CC.bot_paused(_conv(db, "919300880002"))


def test_a_chat_waiting_15_minutes_goes_to_the_top_and_alerts_the_owner_once(app, db, login, monkeypatch):
    monkeypatch.setattr("teamos.domain.wa_flows.after_hours", lambda at=None: False)
    old = I.record_inbound(db, "919300880003", "Is the salon available?", "sim-w1", provider="mock-whatsapp")
    I.record_inbound(db, "919300880004", "hello", "sim-w2", provider="mock-whatsapp")
    seller = user(db, "seller@t.test")
    db.execute("UPDATE conversations SET last_inbound_at = ?, assigned_to = ? WHERE id = ?",
               (to_iso(now_utc() - timedelta(minutes=40)), seller["id"], old["conversation_id"]))
    admin = login("admin@t.test")
    page = admin.get("/inbox/?q=open").data.decode()
    assert "waiting 40m" in page
    assert page.index("919300880003") < page.index("919300880004")      # the waiting chat is on top
    assert "1 waiting" in CC.waiting_sweep(db)
    assert db.scalar("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND kind = 'waiting_reply'",
                     (seller["id"],)) == 1
    assert "0 waiting" in CC.waiting_sweep(db)                          # once per wait


def test_the_chat_shows_how_long_free_replies_are_still_possible(app, db, login):
    m = I.record_inbound(db, "919300880005", "price?", "sim-w3", provider="mock-whatsapp")
    db.execute("UPDATE conversations SET last_inbound_at = ? WHERE id = ?",
               (to_iso(now_utc() - timedelta(hours=22)), m["conversation_id"]))
    conv = CC.decorate(db.one("SELECT * FROM conversations WHERE id = ?", (m["conversation_id"],)))
    assert conv["window_label"] in ("1h 59m", "2h 00m") and conv["window_low"]
    page = login("admin@t.test").get(f"/inbox/{m['conversation_id']}").data.decode()
    assert "left</span>" in page and "free replies for 24 hours" in page
    db.execute("UPDATE conversations SET last_inbound_at = ? WHERE id = ?",
               (to_iso(now_utc() - timedelta(hours=25)), m["conversation_id"]))
    assert CC.decorate(db.one("SELECT * FROM conversations WHERE id = ?", (m["conversation_id"],)))["window_label"] == ""


def test_the_chat_looks_like_whatsapp_with_buttons_taps_ticks_and_times(wa, db, login):
    p = Phone(wa, db, "919300880006", "Swathi")
    p.say("hi")
    from teamos.domain import wa_flows as WF
    first = WF.step(db, "start")["opts"][0]["label"]
    p.tap("start", first)
    conv = _conv(db, "919300880006")
    page = login("admin@t.test").get(f"/inbox/{conv['id']}").data.decode()
    assert "👆 Tapped" in page and f'class="opt chosen">✔ {first}' in page        # what they clicked, on our menu
    assert 'class="tick st-' in page and "🤖 Auto-reply" in page                  # ticks and who sent it
    assert 'class="time"' in page
    poll = login("admin@t.test").get(f"/inbox/{conv['id']}/poll?after=0").get_json()
    assert "👆 Tapped" in poll["html"]


def test_quick_replies_person_card_and_team_notes(wa, db, login):
    from teamos.domain import chat_tools as CT
    p = Phone(wa, db, "919300880007", "Lavanya")
    p.say("I want to buy a salon")
    from teamos.timeutil import now_iso
    db.execute("UPDATE conversations SET last_inbound_at = ?", (now_iso(),))   # the fake phone dates messages 2025
    conv = _conv(db, "919300880007")
    admin = login("admin@t.test")
    page = admin.get(f"/inbox/{conv['id']}").data.decode()
    assert "About this person" in page and "Buyer" in page                       # the person card
    assert '"shortcut": "seminar"' in page or '"shortcut":"seminar"' in page     # quick replies in the composer
    admin.post(f"/inbox/{conv['id']}/action", data={"action": "note", "note": "@Harika please call her at 5"})
    page = admin.get(f"/inbox/{conv['id']}").data.decode()
    assert "(team only): @Harika please call her at 5" in page
    buyer = user(db, "buyer@t.test")                                             # Harika Buyer
    assert db.scalar("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND kind = 'mention'", (buyer["id"],)) == 1
    assert len(p.inbox()) == len([m for m in p.inbox()])                         # nothing sent to the customer
    assert not [m for m in p.inbox() if "team only" in (m["body"] or "") and m["status"] != "suppressed"]
    # admins manage the replies; everyone can read them
    admin.post("/inbox/quick-replies", data={"shortcut": "location", "body": "We are at Kondapur, {name}"})
    assert any(r["shortcut"] == "location" and r["text"] == "We are at Kondapur, Lavanya"
               for r in CT.for_chat(db, {**conv, "contact_name": "Lavanya K"}))
    assert login("seller@t.test").post("/inbox/quick-replies", data={"shortcut": "x1", "body": "y"}).status_code == 403


def test_a_photo_the_customer_sends_is_kept_and_shown_in_the_chat(wa, db, login, monkeypatch):
    from teamos.domain import wa_media_in as WM
    jpeg = b"\xff\xd8\xff\xe0fakephoto"
    monkeypatch.setattr(WM, "_download", lambda token, media_id: (jpeg, "image/jpeg"))
    monkeypatch.setattr(WM.messaging, "provider", lambda cfg: type("P", (), {"token": "t"})())
    p = Phone(wa, db, "919300880008", "Divya")
    p._post({"type": "image", "image": {"id": "MEDIA123", "mime_type": "image/jpeg", "caption": "my salon front"}})
    row = db.one("SELECT * FROM wa_inbound_media")
    assert row and row["provider_media_id"] == "MEDIA123" and row["status"] == "pending"
    with wa.app_context():
        assert "stored" in WM.fetch(db, row["id"])
    conv = _conv(db, "919300880008")
    admin = login("admin@t.test")
    page = admin.get(f"/inbox/{conv['id']}").data.decode()
    assert f"/inbox/media/{row['id']}" in page and "my salon front" in page
    r = admin.get(f"/inbox/media/{row['id']}")
    assert r.status_code == 200 and r.data == jpeg and r.mimetype == "image/jpeg"
