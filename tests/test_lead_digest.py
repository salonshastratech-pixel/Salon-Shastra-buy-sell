"""New-lead lists on the team's WhatsApp, on the free route: the team member sends LEADS to the company number and
gets their new leads (name, number, what they asked, source); a fresh list follows every 2 hours while the free
24-hour window is open; after it closes TeamOS reminds them instead of paying for a template. A team member's own
messages never become leads and never get the customer auto-replies."""
from datetime import timedelta

from conftest import user
from test_wa_leads import AD, _payload

from teamos.domain import inbox as I
from teamos.domain import lead_digest as LD
from teamos.domain.team_alerts import new_lead
from teamos.timeutil import IST, now_utc, to_iso


def _setup(db):
    sh = user(db, "seller@t.test")
    db.execute("UPDATE users SET wa_number = '+919300700001' WHERE id = ?", (sh["id"],))
    from test_matching import seller
    opp = seller(db, phone="9300700050", salon="Glow Salon")
    return sh, opp


def _digests(db):
    return db.all("SELECT * FROM messages WHERE template_key = 'team:lead_digest' ORDER BY id")


def test_leads_word_sends_the_list_and_never_makes_a_lead(app, db, login):
    sh, opp = _setup(db)
    with app.app_context():
        I.ingest_webhook(db, _payload("wamid.c1", "919300700050", "Is the salon still for sale?"))   # the customer
        new_lead(db, sh["id"], "Owner Glow Salon", "wants to sell their salon", "WhatsApp ad", f"/sellers/{opp}")
        before = db.scalar("SELECT COUNT(*) FROM opportunities")
        I.ingest_webhook(db, _payload("wamid.t1", "919300700001", "Leads", name="Shaheen", referral=AD))
    assert db.scalar("SELECT COUNT(*) FROM opportunities") == before          # the team member is not a lead
    sent = _digests(db)
    assert len(sent) == 1
    body = sent[0]["body"]
    assert "1 new lead for you, Shaheen" in body and "Owner Glow Salon" in body and "+91 93007 00050" in body
    assert "Wants to sell their salon" in body and "WhatsApp ad" in body and "Is the salon still for sale?" in body
    assert f"/sellers/{opp}" in body
    conv = db.one("SELECT * FROM conversations WHERE phone LIKE '%9300700001'")
    assert conv["status"] == "closed" and not conv["unread"]                     # not in the customer chats
    assert not db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND template_key LIKE 'flow:%'",
                         (conv["id"],))                                        # no customer auto-reply
    # asking again: nothing new since the last list
    with app.app_context():
        I.ingest_webhook(db, _payload("wamid.t2", "919300700001", "LEADS", name="Shaheen"))
    assert "No new leads for you" in _digests(db)[-1]["body"]
    # any other message: a short how-to, still never a lead
    with app.app_context():
        I.ingest_webhook(db, _payload("wamid.t3", "919300700001", "hello", name="Shaheen"))
    assert "Send *LEADS*" in db.scalar("SELECT body FROM messages WHERE direction = 'out' ORDER BY id DESC LIMIT 1")
    assert db.scalar("SELECT COUNT(*) FROM opportunities") == before


def test_every_two_hours_while_the_window_is_open_then_a_reminder(app, db, login):
    sh, opp = _setup(db)
    noon = now_utc().astimezone(IST).replace(hour=12, minute=0)
    with app.app_context():
        I.ingest_webhook(db, _payload("wamid.t4", "919300700001", "leads", name="Shaheen"))
        assert LD.run(db, at=noon) == "0 lists sent, 0 reminders"               # nothing new yet
        new_lead(db, sh["id"], "Owner Glow Salon", "wants to sell their salon", "WhatsApp", f"/sellers/{opp}")
        assert LD.run(db, at=noon) == "0 lists sent, 0 reminders"               # last list < 2 hours ago
        LD._mark(db, sh["id"], to_iso(now_utc() - timedelta(hours=2, minutes=1)))
        assert LD.run(db, at=noon) == "1 lists sent, 0 reminders"
        assert "Owner Glow Salon" in _digests(db)[-1]["body"]
        assert LD.run(db, at=noon.replace(hour=23)) == "not the time"           # nights are quiet
        # the window closes: no WhatsApp message (that would cost), a TeamOS reminder instead — once a day
        db.execute("UPDATE conversations SET last_inbound_at = ? WHERE phone LIKE '%9300700001'",
                   (to_iso(now_utc() - timedelta(hours=25)),))
        LD._mark(db, sh["id"], to_iso(now_utc() - timedelta(hours=3)))
        n = len(_digests(db))
        assert LD.run(db, at=noon) == "0 lists sent, 1 reminders"
        assert LD.run(db, at=noon) == "0 lists sent, 0 reminders"
    assert len(_digests(db)) == n
    assert "send LEADS" in db.scalar("SELECT title FROM notifications WHERE kind = 'lead_digest_off'")


def test_warns_before_the_free_window_closes(app, db, login):
    sh, opp = _setup(db)
    with app.app_context():
        I.ingest_webhook(db, _payload("wamid.t5", "919300700001", "leads", name="Shaheen"))
        db.execute("UPDATE conversations SET last_inbound_at = ? WHERE phone LIKE '%9300700001'",
                   (to_iso(now_utc() - timedelta(hours=20)),))
        new_lead(db, sh["id"], "Owner Glow Salon", "wants to sell their salon", "WhatsApp", f"/sellers/{opp}")
        LD._mark(db, sh["id"], to_iso(now_utc() - timedelta(hours=3)))
        LD.run(db, at=now_utc().astimezone(IST).replace(hour=12))
    assert "Reply *LEADS* to keep getting" in _digests(db)[-1]["body"]


def test_phone_alerts_page_explains_how(app, db, login):
    _setup(db)
    page = login("seller@t.test").get("/me/notifications").data.decode()
    assert "Send LEADS on WhatsApp" in page and "wa.me/918686878090?text=LEADS" in page and "9300700001" in page
    assert "save your WhatsApp number" in login("buyer@t.test").get("/me/notifications").data.decode()
