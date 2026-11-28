"""Automatic WhatsApp follow-ups, so no call or stage is left without a message.

* After every call (connected or not) the right message goes out at once through the company's WhatsApp API number,
  signed by the person who made the call and carrying their direct number, so the prospect knows who to reach.
  (Team members keep their own numbers for regular chats.)
* When a record reaches certain stages, the stage message goes out (documents checklist, listing live, shortlist…).
* Every 15 minutes (daytime only): a welcome to brand-new leads, reminders the day before a visit, and a nudge for
  forms left unfinished for two days.

Every message still passes the normal gate (consent, opt-out, do-not-contact, approved template, at most 3 a day), the
same message is never repeated to a person within its repeat window, and each automation can be paused by an admin.
In test mode nothing leaves the server.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from .. import messaging
from ..timeutil import fmt_ist, now_utc, to_iso
from . import automations as A
from . import inbox as I
from .errors import ValidationError

log = logging.getLogger("teamos.wa_auto")
AFTER_CALL, STAGE, NUDGES = "wa_after_call", "wa_stage", "wa_nudges"

# what to send, best first: the version with the caller's direct number, then the older approved wording
MISSED = ["missed_call_direct", "callback_request"]
THANKS = {"seller": ["thanks_direct_seller", "call_thanks_seller"], "buyer": ["thanks_direct_buyer", "call_thanks_buyer"]}
SKIP_AT_STAGE = {"form", "enquiry_ack", "callback_request", "call_thanks_seller", "call_thanks_buyer", "visit_confirm",
                 "incomplete_form"}   # handled by the call / welcome / reminder messages instead


def _stage_map(side: dict) -> dict:
    return {st: [k for k in keys if k not in SKIP_AT_STAGE][:1] for st, keys in side.items()
            if st != "form_sent" and [k for k in keys if k not in SKIP_AT_STAGE]}   # form_sent: the link went already


def _stage_messages() -> dict:
    """Every stage's message = the first stage suggestion that is not a call/welcome/reminder message."""
    from . import quick_messages as Q
    return {"seller": _stage_map(Q.SELLER), "buyer": _stage_map(Q.BUYER)}
REPEAT_HOURS = {"missed_call_direct": 20, "callback_request": 20, "callback_confirm": 2, "next_steps": 72,
                "visit_confirm": 20, "incomplete_form": 24 * 5, "enquiry_ack": 24 * 365}
DEFAULT_REPEAT_H = 24 * 30   # thank-you and stage messages: once a month at most
NEW_LEAD_WINDOW_H = 14       # welcome only leads that arrived recently (never the old imported list)


def enabled(db, key: str) -> bool:
    cfg = I._config()
    if cfg is not None and not cfg.get("AUTO_WHATSAPP", True):
        return False
    if not live_or_rehearsal(cfg):
        return False     # test-only WhatsApp: no pretend messages logged against real customers
    return not A.paused(db, key)


def live_or_rehearsal(cfg) -> bool:
    """Automatic messages run once WhatsApp is live (GO LIVE); tests and the local QA copy may rehearse them."""
    import os
    if cfg is not None and (cfg.get("TESTING") or cfg.get("AUTO_WHATSAPP_REHEARSAL")):
        return True
    if os.environ.get("AUTO_WHATSAPP_REHEARSAL") == "1":
        return True
    return messaging.whatsapp_status(cfg)["live"]


def direct_number(db, user_id) -> str | None:
    """A team member's own number written for people: +91 99890 98483."""
    raw = db.scalar("SELECT wa_number FROM users WHERE id = ?", (user_id,)) if user_id else None
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        return f"+91 {digits[2:7]} {digits[7:]}"
    if len(digits) == 10:
        return f"+91 {digits[:5]} {digits[5:]}"
    return raw or None


def _recent(db, contact_id: int, keys: list[str], hours: float) -> bool:
    phone = db.scalar("SELECT phone_normalized FROM contacts WHERE id = ?", (contact_id,))
    if not phone:
        return False
    return bool(db.scalar(
        "SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE c.phone = ? AND "
        "m.direction = 'out' AND m.template_key IN (" + ",".join("?" * len(keys)) + ") AND m.created_at >= ? AND "
        "m.status NOT IN ('failed','suppressed')", (phone, *keys, to_iso(now_utc() - timedelta(hours=hours)))))


def twins(key: str) -> list[str]:
    """The newer version of a message counts as the same message."""
    for group in [MISSED, *THANKS.values(), ["welcome_direct", "enquiry_ack"]]:
        if key in group:
            return group
    return [key]


def _pick(db, keys: list[str], variables: dict):
    live = messaging.whatsapp_status(I._config())["live"]
    for k in keys:
        t = I.template(db, k)
        if t and not I.template_problems(t, variables, live):
            return t
    return None


def _send(db, sender: dict, opp: dict, keys: list[str], extra: dict | None = None, why: str = "") -> dict:
    """Send the first usable template of `keys` to this record's contact. Never raises."""
    first = ((opp.get("contact_name") or "").split() or ["there"])[0]
    v = {"name": first, "sender": sender["full_name"].split()[0],
         "phone": direct_number(db, sender["id"]) or "+91 86868 78090", **(extra or {})}
    t = _pick(db, keys, v)
    if not t:
        return {"status": "skipped", "why": "no approved template for this message yet"}
    hours = max(REPEAT_HOURS.get(k, DEFAULT_REPEAT_H) for k in keys)
    if _recent(db, opp["contact_id"], keys, hours):
        return {"status": "skipped", "why": "already sent recently — not repeated", "label": t["name"]}
    try:
        m = I.send(db, sender, contact_id=opp["contact_id"], opportunity_id=opp["id"], template_key=t["key"],
                   variables=v, system=True)
    except ValidationError as e:
        return {"status": "blocked", "why": " ".join(str(x) for x in e.errors.values()), "label": t["name"]}
    except Exception as e:  # noqa: BLE001 — a messaging problem must never break the call or stage save
        log.exception("auto whatsapp failed")
        return {"status": "blocked", "why": f"{type(e).__name__}", "label": t["name"]}
    return {"status": "failed" if m["status"] == "failed" else "sent", "label": t["name"], "key": t["key"],
            "why": m.get("detail") or why, "from": I.number_label(db, m.get("from_number_id"))}


def _opp(db, opp_id):
    return db.one("SELECT o.*, c.full_name AS contact_name, c.do_not_contact FROM opportunities o JOIN contacts c ON "
                  "c.id = o.contact_id WHERE o.id = ?", (opp_id,))


def after_call(db, actor: dict, opp_id: int, outcome: str) -> dict:
    """The message that follows a logged call. Returns {status: sent|blocked|skipped|off, label, why}."""
    from . import quick_messages as Q
    if not enabled(db, AFTER_CALL):
        return {"status": "off"}
    opp = _opp(db, opp_id)
    if not opp or opp["status"] == "closed" or opp["do_not_contact"] or outcome in Q.NO_MESSAGE:
        return {"status": "skipped", "why": "no message after this outcome"}
    if outcome in Q.NO_ANSWER:
        return _send(db, actor, opp, MISSED)
    if outcome == "callback_requested":
        due = Q._callback_due(db, opp_id)
        if not due:
            return {"status": "skipped", "why": "no call-back time was set"}
        return _send(db, actor, opp, ["callback_confirm"], {"when": fmt_ist(due, "%a %d %b, %I:%M %p")})
    if outcome == "connected":
        thanks = THANKS.get(opp["kind"], [])
        if not _recent(db, opp["contact_id"], thanks, DEFAULT_REPEAT_H * 12):  # first real conversation
            return _send(db, actor, opp, thanks)
        stage_keys = _stage_messages().get(opp["kind"], {}).get(opp["stage"])
        if stage_keys and not _recent(db, opp["contact_id"], stage_keys, DEFAULT_REPEAT_H):
            return _send(db, actor, opp, stage_keys, _stage_vars(db, opp))
        return _send(db, actor, opp, ["next_steps"])
    return {"status": "skipped", "why": "no message after this outcome"}


def _stage_vars(db, opp) -> dict:
    from . import quick_messages as Q
    return {"area": Q._area(db, opp["id"]) or "your preferred areas"}


def stage_changed(db, actor: dict, opp_id: int, to: str) -> dict:
    """Called after a stage change was saved."""
    if not enabled(db, STAGE):
        return {"status": "off"}
    opp = _opp(db, opp_id)
    keys = _stage_messages().get((opp or {}).get("kind"), {}).get(to)
    if not opp or not keys or opp["status"] == "closed" or opp["do_not_contact"]:
        return {"status": "skipped"}
    return _send(db, actor, opp, keys, _stage_vars(db, opp))


def _owner(db, opp) -> dict | None:
    return db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (opp["primary_owner_id"],)) \
        if opp.get("primary_owner_id") else None


def nudges(db, config=None) -> str:
    """Every 15 minutes in the daytime: welcome new leads, remind visits, chase unfinished forms."""
    if A.quiet_now(db, config):
        return "quiet hours — nothing sent"
    sent = {"welcome": 0, "visit": 0, "form": 0}
    now = now_utc()
    # 1. speed to lead: a new lead hears from their owner within minutes
    for o in db.all("SELECT o.id FROM opportunities o WHERE o.stage = 'new' AND o.status = 'active' AND "
                    "o.created_at >= ? ORDER BY o.id LIMIT 50", (to_iso(now - timedelta(hours=NEW_LEAD_WINDOW_H)),)):
        opp = _opp(db, o["id"])
        owner = _owner(db, opp)
        if owner and not opp["do_not_contact"] and not _any_outbound(db, opp["contact_id"]):
            if _send(db, owner, opp, ["welcome_direct", "enquiry_ack"])["status"] == "sent":
                sent["welcome"] += 1
    # 2. visits / meetings tomorrow-ish (2 to 26 hours away): a reminder with the time
    soon, later = to_iso(now + timedelta(hours=2)), to_iso(now + timedelta(hours=26))
    for t in db.all("SELECT t.entity_id, t.due_at FROM tasks t WHERE t.task_type = 'visit' AND t.status = 'open' AND "
                    "t.entity_type = 'opportunity' AND t.due_at BETWEEN ? AND ? LIMIT 100", (soon, later)):
        opp = _opp(db, t["entity_id"])
        owner = _owner(db, opp) if opp else None
        if owner and opp["status"] != "closed" and not opp["do_not_contact"]:
            if _send(db, owner, opp, ["visit_confirm"], {"when": fmt_ist(t["due_at"], "%a %d %b, %I:%M %p")})[
                    "status"] == "sent":
                sent["visit"] += 1
    for v in db.all("SELECT v.scheduled_at, d.buyer_opp_id, d.seller_opp_id FROM deal_visits v JOIN deals d ON "
                    "d.id = v.deal_id WHERE v.status = 'scheduled' AND v.scheduled_at BETWEEN ? AND ? LIMIT 100",
                    (soon, later)):
        for oid in (v["buyer_opp_id"], v["seller_opp_id"]):
            opp = _opp(db, oid) if oid else None
            owner = _owner(db, opp) if opp else None
            if owner and opp["status"] != "closed" and not opp["do_not_contact"]:
                if _send(db, owner, opp, ["visit_confirm"], {"when": fmt_ist(v["scheduled_at"], "%a %d %b, %I:%M %p")})[
                        "status"] == "sent":
                    sent["visit"] += 1
    # 3. a personal form sent 2+ days ago and still not finished
    for f in db.all("SELECT DISTINCT opportunity_id FROM form_invitations WHERE status IN ('sent','opened','started') "
                    "AND created_at <= ? AND created_at >= ? AND expires_at > ? LIMIT 100",
                    (to_iso(now - timedelta(days=2)), to_iso(now - timedelta(days=10)), to_iso(now))):
        opp = _opp(db, f["opportunity_id"])
        owner = _owner(db, opp) if opp else None
        if owner and opp["status"] != "closed" and not opp["do_not_contact"]:
            if _send(db, owner, opp, ["incomplete_form"])["status"] == "sent":
                sent["form"] += 1
    return f"welcomed {sent['welcome']}, visit reminders {sent['visit']}, form nudges {sent['form']}"


def _any_outbound(db, contact_id) -> bool:
    return bool(db.scalar("SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id = m.conversation_id JOIN "
                          "contacts k ON k.phone_normalized = c.phone WHERE k.id = ? AND m.direction = 'out'",
                          (contact_id,)))


def tell(r: dict) -> None:
    """Show the caller what was sent automatically (only inside a web request)."""
    from flask import flash, has_request_context
    msg = flash_text(r)
    if msg and has_request_context():
        flash(*msg)


def flash_text(r: dict) -> tuple[str, str] | None:
    """What to tell the caller about the automatic message."""
    if r.get("status") == "sent":
        return (f"📲 WhatsApp sent automatically: “{r['label']}” from {r.get('from') or 'the company number'}.", "ok")
    if r.get("status") in ("blocked", "failed"):
        return (f"Automatic WhatsApp not sent ({r.get('label', 'message')}): {r.get('why')}", "warn")
    return None
