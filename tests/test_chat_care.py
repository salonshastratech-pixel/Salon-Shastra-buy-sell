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
    assert "Automatic replies are paused" in page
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
    assert "Free replies for" in page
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
