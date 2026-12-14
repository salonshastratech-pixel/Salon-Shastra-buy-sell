"""A form link works the moment the WhatsApp message carrying it is sent (14 Dec 2026: the 8:30 reminder job held its
links in one open transaction for two minutes, so a quick tap said "Link not recognised")."""
import re
from datetime import timedelta

from conftest import user
from test_wa_auto import _lead, auto  # noqa: F401

from teamos import jobs, messaging
from teamos.db import open_standalone
from teamos.domain import forms as F
from teamos.timeutil import now_utc, to_iso

LINK = re.compile(r"/f/i/([A-Za-z0-9_\-]+)")


def _watch(app, monkeypatch, fail=False):
    """While each message is being sent, open the link from ANOTHER connection, as the customer's phone would."""
    seen = []
    real = messaging.MockWhatsAppProvider.send

    def send(self, to_phone, body, template=None, **kw):
        m = LINK.search(body or "")
        if m:
            other = open_standalone(app.test_db_url)
            try:
                seen.append(F.resolve(other, m.group(1)) is not None)
            finally:
                other.close()
        if fail and m:
            return {"status": "failed", "detail": "test: refused"}
        return real(self, to_phone, body, template, **kw)
    monkeypatch.setattr(messaging.MockWhatsAppProvider, "send", send)
    return seen


def test_reminder_job_link_works_while_the_job_is_still_running(auto, db, monkeypatch, login):
    bid = _lead(db, "9300440001")
    login("buyer@t.test").post(f"/buyers/{bid}/call", {"outcome": "connected", "note": "ok", "next_title": "Call",
                                                       "next_due": "2030-01-01T11:00"})
    db.execute("UPDATE form_invitations SET created_at = ? WHERE opportunity_id = ?",
               (to_iso(now_utc() - timedelta(days=3)), bid))
    db.execute("UPDATE messages SET created_at = ?", (to_iso(now_utc() - timedelta(days=3)),))
    seen = _watch(auto, monkeypatch)
    jobs.enqueue(db, "wa_nudges", dedupe_key="t1")
    with auto.app_context():
        jobs.run_once(db)
    assert seen and all(seen), seen                 # every link already opened fine while being sent
    assert "wa_nudges" in jobs.NO_TX


def test_staff_sent_link_works_at_once(auto, db, monkeypatch):
    bid = _lead(db, "9300440002")
    seen = _watch(auto, monkeypatch)
    with auto.test_request_context():
        F.create_invitation(db, user(db, "buyer@t.test"), bid, "buyer_deep", "whatsapp_mock",
                            link_base="https://team.example")
    assert seen == [True]


def test_a_failed_send_keeps_the_old_link_working(auto, db, monkeypatch):
    bid = _lead(db, "9300440003")
    harika = user(db, "buyer@t.test")
    with auto.test_request_context():
        first = F.create_invitation(db, harika, bid, "buyer_deep", "whatsapp_mock", link_base="https://team.example")
    _watch(auto, monkeypatch, fail=True)
    with auto.test_request_context():
        F.create_invitation(db, harika, bid, "buyer_deep", "whatsapp_mock", link_base="https://team.example")
    old = F.resolve(db, first["token"])
    assert old["status"] == "sent"                  # the link they already have still opens their form
    assert db.scalar("SELECT COUNT(*) FROM form_invitations WHERE opportunity_id = ? AND status IN "
                     "('sent','opened','started')", (bid,)) == 1
