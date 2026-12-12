"""Automatic WhatsApp follow-ups through the company's WhatsApp API number, so no call, stage or form is left without
a message — and every message carries the name and direct number of the team member responsible for the next step
(the person the next call-back / follow-up is assigned to, else the record's owner, else the caller).

* After every call: missed-call message, thank-you, call-back confirmation, stage message or next steps — and, if the
  person has not filled their detailed form yet, their personal form link right after the call.
* When a record reaches a stage: that stage's message (documents checklist, listing live, shortlist, proof of funds…).
* Every 15 minutes (daytime only): welcome for new leads, the form link for people spoken to who never got one,
  reminders (with a fresh link — half-filled answers carry over) for forms not finished in 2 days (at most 3), and a
  reminder the day before a visit or meeting.

Every message passes the normal gate (consent, opt-out, do-not-contact, approved template, at most 3 a day), the same
message is never repeated within its window, and each automation can be paused by an admin. Customer messages start
after GO LIVE; tests and the local QA copy rehearse them with the mock provider.
"""
from __future__ import annotations

import logging
import os
from datetime import timedelta

from .. import messaging
from ..timeutil import fmt_ist, now_utc, to_iso
from . import automations as A
from . import inbox as I
from .errors import ValidationError

log = logging.getLogger("teamos.wa_auto")
AFTER_CALL, STAGE, NUDGES = "wa_after_call", "wa_stage", "wa_nudges"
COMPANY_NUMBER = "+91 86868 78090"

# every message's version with the responsible person's direct number (used first once Meta approves it)
DIRECT = {"callback_request": "missed_call_direct", "enquiry_ack": "welcome_direct",
          "call_thanks_seller": "thanks_direct_seller", "call_thanks_buyer": "thanks_direct_buyer",
          "callback_confirm": "callback_confirm_direct", "visit_confirm": "visit_reminder_direct",
          "next_steps": "next_steps_direct", "docs_checklist": "docs_checklist_direct",
          "funds_proof": "funds_proof_direct", "listing_live": "listing_live_direct",
          "shortlist_update": "shortlist_update_direct", "deep_form_link": "form_link_direct",
          "incomplete_form": "form_reminder_direct"}
BASE = {v: k for k, v in DIRECT.items()}
FORM_KEYS = ["form_link_direct", "deep_form_link"]
FORM_REMINDER_KEYS = ["form_reminder_direct", "deep_form_link"]
FORM_FOR = {"seller": "seller_deep", "buyer": "buyer_deep"}
FORM_STAGES = {"new", "contact_attempted", "connected", "basic_qualified", "requirements_captured", "form_sent"}
MAX_FORM_REMINDERS = 3

SKIP_AT_STAGE = {"form", "enquiry_ack", "callback_request", "call_thanks_seller", "call_thanks_buyer", "visit_confirm",
                 "incomplete_form"}   # handled by the call / welcome / reminder messages instead
REPEAT_HOURS = {"callback_request": 20, "callback_confirm": 2, "next_steps": 72, "visit_confirm": 20,
                "incomplete_form": 44, "enquiry_ack": 24 * 365, "deep_form_link": 44,
                "visit_booked_direct": 2, "visit_missed_direct": 20, "interview_booked_direct": 2,
                "demo_booked_direct": 2, "closed_won_direct": 24 * 365, "buyer_interest_direct": 24 * 7,
                "seminar_reminder_direct": 1, "seminar_registered_direct": 12, "seminar_thanks_direct": 24 * 5,
                "seminar_followup_direct": 24 * 5}
DEFAULT_REPEAT_H = 24 * 30   # thank-you and stage messages: once a month at most
NEW_LEAD_WINDOW_H = 14       # welcome only leads that arrived recently (never the old imported list)


def _stage_map(side: dict) -> dict:
    return {st: [k for k in keys if k not in SKIP_AT_STAGE][:1] for st, keys in side.items()
            if st != "form_sent" and [k for k in keys if k not in SKIP_AT_STAGE]}   # form_sent: the link went already


def _stage_messages() -> dict:
    """Every stage's message = the first stage suggestion that is not a call/welcome/reminder message."""
    from . import quick_messages as Q
    return {"seller": _stage_map(Q.SELLER), "buyer": _stage_map(Q.BUYER)}


def enabled(db, key: str) -> bool:
    cfg = I._config()
    if cfg is not None and not cfg.get("AUTO_WHATSAPP", True):
        return False
    if not live_or_rehearsal(cfg):
        return False     # test-only WhatsApp: no pretend messages logged against real customers
    return not A.paused(db, key)


def live_or_rehearsal(cfg) -> bool:
    """Automatic messages run once WhatsApp is live (GO LIVE); tests and the local QA copy may rehearse them."""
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


def with_direct(keys: list[str]) -> list[str]:
    """[x] -> [x_direct, x]: the version with the direct number first."""
    out = []
    for k in keys:
        for x in ([DIRECT[k], k] if k in DIRECT else [k]):
            if x not in out:
                out.append(x)
    return out


def twins(key: str) -> list[str]:
    """A message and its direct-number version count as the same message."""
    base = BASE.get(key, key)
    return [DIRECT[base], base] if base in DIRECT else [key]


def responsible(db, opp: dict, fallback: dict | None = None) -> dict | None:
    """Who the customer should reach: the person the next open task is assigned to, else the owner, else the caller."""
    uid = db.scalar("SELECT assignee_id FROM tasks WHERE entity_type = 'opportunity' AND entity_id = ? AND "
                    "status = 'open' AND assignee_id IS NOT NULL ORDER BY COALESCE(due_at, '9999') LIMIT 1",
                    (opp["id"],)) or opp.get("primary_owner_id")
    u = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1 AND role <> 'finance'", (uid,)) if uid else None
    return u or fallback


def variables_for(db, person: dict | None, opp: dict) -> dict:
    first = ((opp.get("contact_name") or "").split() or ["there"])[0]
    return {"name": first, "sender": (person["full_name"].split()[0] if person else "Salon Shastra"),
            "phone": (direct_number(db, person["id"]) if person else None) or COMPANY_NUMBER}


def _recent(db, contact_id: int, keys: list[str], hours: float) -> bool:
    phone = db.scalar("SELECT phone_normalized FROM contacts WHERE id = ?", (contact_id,))
    if not phone:
        return False
    from .utility_msgs import family
    keys = family(keys)                  # a message and its utility version are the same message
    return bool(db.scalar(
        "SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE c.phone = ? AND "
        "m.direction = 'out' AND m.template_key IN (" + ",".join("?" * len(keys)) + ") AND m.created_at >= ? AND "
        "m.status NOT IN ('failed','suppressed')", (phone, *keys, to_iso(now_utc() - timedelta(hours=hours)))))


def pick(db, keys: list[str], variables: dict):
    live = messaging.whatsapp_status(I._config())["live"]
    for k in keys:
        t = I.template(db, k)
        if t and not I.template_problems(t, variables, live):
            return t
    return None


def _send(db, sender: dict, opp: dict, keys: list[str], extra: dict | None = None, why: str = "") -> dict:
    """Send the first usable template of `keys` (direct-number versions first). Never raises."""
    keys = with_direct(keys)
    v = {**variables_for(db, sender, opp), **(extra or {})}
    t = pick(db, keys, v)
    if not t:
        return {"status": "skipped", "why": "no approved template for this message yet"}
    hours = max(REPEAT_HOURS.get(BASE.get(k, k), DEFAULT_REPEAT_H) for k in keys)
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
    sent = I.template(db, m["template_key"]) if m.get("template_key") != t["key"] else t   # its utility version
    return {"status": "failed" if m["status"] == "failed" else "sent", "label": (sent or t)["name"],
            "key": (sent or t)["key"], "why": m.get("detail") or why,
            "from": I.number_label(db, m.get("from_number_id"))}


def _opp(db, opp_id):
    return db.one("SELECT o.*, c.full_name AS contact_name, c.do_not_contact, c.phone_normalized FROM opportunities o "
                  "JOIN contacts c ON c.id = o.contact_id WHERE o.id = ?", (opp_id,))


# -- the detailed form ----------------------------------------------------------------------
def form_done(db, opp: dict) -> bool:
    return bool(db.scalar("SELECT COUNT(*) FROM form_invitations WHERE opportunity_id = ? AND template_key = ? AND "
                          "status IN ('submitted','accepted','more_info_required')",
                          (opp["id"], FORM_FOR.get(opp["kind"]))))


def open_form(db, opp: dict) -> dict | None:
    return db.one("SELECT * FROM form_invitations WHERE opportunity_id = ? AND template_key = ? AND status IN "
                  "('sent','opened','started') AND expires_at > ? ORDER BY id DESC LIMIT 1",
                  (opp["id"], FORM_FOR.get(opp["kind"]), to_iso(now_utc())))


def link_base() -> str:
    base = messaging.setting("PUBLIC_BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or ""
    if not base:
        try:
            from flask import has_request_context, request
            if has_request_context():
                base = request.host_url
        except Exception:  # noqa: BLE001
            base = ""
    return (base or "https://salon-shastra-teamos.onrender.com").rstrip("/")


def send_form(db, sender: dict, opp: dict, reminder: bool = False) -> dict:
    """Create the personal detailed-form link and send it (a reminder sends a fresh link; answers carry over)."""
    from . import forms as F
    if opp["kind"] not in FORM_FOR or opp["status"] == "closed" or opp["do_not_contact"] or form_done(db, opp):
        return {"status": "skipped"}
    keys = FORM_REMINDER_KEYS if reminder else FORM_KEYS
    probe = {**variables_for(db, sender, opp), "link": "x", "expires": "x"}
    t = pick(db, keys, probe)
    if not t:
        return {"status": "skipped", "why": "no approved form template yet"}
    if _recent(db, opp["contact_id"], FORM_KEYS + FORM_REMINDER_KEYS, 44):
        return {"status": "skipped", "why": "form link already sent in the last 2 days", "label": t["name"]}
    blocks, _w = I.check_send(db, sender, opp["contact_id"], t["category"])
    blocks += F.send_blockers(db, F.load_opportunity(db, opp["id"]), "whatsapp_mock")
    if blocks:
        return {"status": "blocked", "why": "; ".join(dict.fromkeys(blocks)), "label": t["name"]}
    try:
        res = F.create_invitation(db, sender, opp["id"], FORM_FOR[opp["kind"]], "whatsapp_mock",
                                  link_base=link_base(), message="reminder" if reminder else "link")
    except ValidationError as e:
        return {"status": "blocked", "why": " ".join(str(x) for x in e.errors.values()), "label": t["name"]}
    except Exception as e:  # noqa: BLE001
        log.exception("auto form link failed")
        return {"status": "blocked", "why": type(e).__name__, "label": t["name"]}
    comm = res.get("communication") or {}
    st = "failed" if comm.get("status") == "failed" else "sent"
    return {"status": st, "label": "Personal form link" + (" (reminder)" if reminder else ""),
            "why": comm.get("detail") or "", "from": I.number_label(db, I.sender_number(db, sender))}


# -- triggers -----------------------------------------------------------------------------------
def after_call(db, actor: dict, opp_id: int, outcome: str) -> list[dict]:
    """The messages that follow a logged call. Each result: {status: sent|blocked|skipped|off, label, why}."""
    from . import quick_messages as Q
    if not enabled(db, AFTER_CALL):
        return [{"status": "off"}]
    opp = _opp(db, opp_id)
    if not opp or opp["status"] == "closed" or opp["do_not_contact"] or outcome in Q.NO_MESSAGE:
        return [{"status": "skipped", "why": "no message after this outcome"}]
    who = responsible(db, opp, actor)
    if outcome in Q.NO_ANSWER:
        return [_send(db, who, opp, ["callback_request"])]
    if outcome == "callback_requested":
        due = db.one("SELECT due_at, assignee_id FROM tasks WHERE entity_type = 'opportunity' AND entity_id = ? AND "
                     "status = 'open' AND due_at IS NOT NULL AND due_at >= ? ORDER BY id DESC LIMIT 1",
                     (opp_id, to_iso(now_utc())))
        if not due:
            return [{"status": "skipped", "why": "no call-back time was set"}]
        caller_back = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (due["assignee_id"],)) or who
        return [_send(db, caller_back, opp, ["callback_confirm"], {"when": fmt_ist(due["due_at"], "%a %d %b, %I:%M %p")})]
    if outcome == "connected":
        out = []
        thanks = ["call_thanks_" + opp["kind"]]
        stage_keys = _stage_messages().get(opp["kind"], {}).get(opp["stage"])
        if not _recent(db, opp["contact_id"], with_direct(thanks), DEFAULT_REPEAT_H * 12):  # first real conversation
            out.append(_send(db, who, opp, thanks))
        elif stage_keys and not _recent(db, opp["contact_id"], with_direct(stage_keys), DEFAULT_REPEAT_H):
            out.append(_send(db, who, opp, stage_keys, _stage_vars(db, opp)))
        else:
            out.append(_send(db, who, opp, ["next_steps"]))
        if opp["stage"] in FORM_STAGES and not form_done(db, opp) and not open_form(db, opp):
            out.append(send_form(db, who, _opp(db, opp_id)))        # their detailed form, right after the call
        return out
    return [{"status": "skipped", "why": "no message after this outcome"}]


def _stage_vars(db, opp) -> dict:
    from . import quick_messages as Q
    return {"area": Q._area(db, opp["id"]) or "your preferred areas"}


CLOSING = {"closed_lost": ["closed_thanks_direct"], "withdrawn": ["closed_thanks_direct"],
           "closed_won": ["closed_won_direct"]}       # never for unqualified / do-not-contact


def stage_changed(db, actor: dict, opp_id: int, to: str) -> dict:
    """Called after a stage change was saved."""
    if not enabled(db, STAGE):
        return {"status": "off"}
    opp = _opp(db, opp_id)
    if opp and to in CLOSING and not opp["do_not_contact"]:
        return _send(db, responsible(db, opp, actor) or actor, opp, CLOSING[to])
    keys = _stage_messages().get((opp or {}).get("kind"), {}).get(to)
    if not opp or not keys or opp["status"] == "closed" or opp["do_not_contact"]:
        return {"status": "skipped"}
    return _send(db, responsible(db, opp, actor), opp, keys, _stage_vars(db, opp))


def nudges(db, config=None) -> str:
    """Every 15 minutes in the daytime: welcome new leads, send / chase forms, remind visits."""
    if A.quiet_now(db, config):
        return "quiet hours — nothing sent"
    sent = {"welcome": 0, "visit": 0, "form": 0, "form_reminder": 0}
    now = now_utc()

    def ok(opp):
        return opp and opp["status"] != "closed" and not opp["do_not_contact"]

    # 1. speed to lead: a new lead hears from their owner within minutes
    for o in db.all("SELECT o.id FROM opportunities o WHERE o.stage = 'new' AND o.status = 'active' AND "
                    "o.created_at >= ? ORDER BY o.id LIMIT 50", (to_iso(now - timedelta(hours=NEW_LEAD_WINDOW_H)),)):
        opp = _opp(db, o["id"])
        who = responsible(db, opp)
        if who and ok(opp) and not _any_outbound(db, opp["contact_id"]):
            if _send(db, who, opp, ["enquiry_ack"])["status"] == "sent":
                sent["welcome"] += 1
    # 2. spoken to, but never sent the detailed form (only people contacted in the last 30 days)
    for o in db.all("SELECT o.id FROM opportunities o WHERE o.status = 'active' AND o.stage IN ('connected', "
                    "'basic_qualified', 'requirements_captured') AND o.last_contact_at >= ? AND o.last_contact_at <= ? "
                    "AND NOT EXISTS (SELECT 1 FROM form_invitations f WHERE f.opportunity_id = o.id AND f.template_key "
                    "IN ('seller_deep','buyer_deep')) ORDER BY o.last_contact_at DESC LIMIT 30",
                    (to_iso(now - timedelta(days=30)), to_iso(now - timedelta(hours=2)))):
        opp = _opp(db, o["id"])
        who = responsible(db, opp)
        if who and ok(opp) and send_form(db, who, opp)["status"] == "sent":
            sent["form"] += 1
    # 3. form link sent 2+ days ago and still not finished: a reminder with a fresh link (answers carry over), max 3
    for f in db.all("SELECT DISTINCT opportunity_id FROM form_invitations WHERE template_key IN ('seller_deep', "
                    "'buyer_deep') AND status IN ('sent','opened','started') AND created_at <= ? AND created_at >= ? "
                    "LIMIT 60", (to_iso(now - timedelta(days=2)), to_iso(now - timedelta(days=21)))):
        opp = _opp(db, f["opportunity_id"])
        who = responsible(db, opp) if opp else None
        if not (who and ok(opp)) or form_done(db, opp):
            continue
        if db.scalar("SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE "
                     "c.phone = ? AND m.template_key IN ('form_reminder_direct','incomplete_form') AND m.created_at >= ? "
                     "AND m.status NOT IN ('failed','suppressed')",
                     (opp["phone_normalized"], to_iso(now - timedelta(days=21)))) >= MAX_FORM_REMINDERS:
            continue
        if send_form(db, who, opp, reminder=True)["status"] == "sent":
            sent["form_reminder"] += 1
    # 4. visits / meetings 2 to 26 hours away: a reminder with the time and who to call
    soon, later = to_iso(now + timedelta(hours=2)), to_iso(now + timedelta(hours=26))
    for t in db.all("SELECT t.entity_id, t.due_at, t.assignee_id FROM tasks t WHERE t.task_type = 'visit' AND "
                    "t.status = 'open' AND t.entity_type = 'opportunity' AND t.due_at BETWEEN ? AND ? LIMIT 100",
                    (soon, later)):
        opp = _opp(db, t["entity_id"])
        who = (db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (t["assignee_id"],))
               or responsible(db, opp)) if opp else None
        if who and ok(opp) and _send(db, who, opp, ["visit_confirm"],
                                     {"when": fmt_ist(t["due_at"], "%a %d %b, %I:%M %p")})["status"] == "sent":
            sent["visit"] += 1
    for v in db.all("SELECT v.scheduled_at, d.buyer_opp_id, d.seller_opp_id FROM deal_visits v JOIN deals d ON "
                    "d.id = v.deal_id WHERE v.status = 'scheduled' AND v.scheduled_at BETWEEN ? AND ? LIMIT 100",
                    (soon, later)):
        for oid in (v["buyer_opp_id"], v["seller_opp_id"]):
            opp = _opp(db, oid) if oid else None
            who = responsible(db, opp) if opp else None
            if who and ok(opp) and _send(db, who, opp, ["visit_confirm"],
                                         {"when": fmt_ist(v["scheduled_at"], "%a %d %b, %I:%M %p")})["status"] == "sent":
                sent["visit"] += 1
    return (f"welcomed {sent['welcome']}, form links {sent['form']}, form reminders {sent['form_reminder']}, "
            f"visit reminders {sent['visit']}")


def _any_outbound(db, contact_id) -> bool:
    return bool(db.scalar("SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id = m.conversation_id JOIN "
                          "contacts k ON k.phone_normalized = c.phone WHERE k.id = ? AND m.direction = 'out'",
                          (contact_id,)))


def tell(results) -> None:
    """Show the caller what was sent automatically (only inside a web request)."""
    from flask import flash, has_request_context
    if not has_request_context():
        return
    for r in (results if isinstance(results, list) else [results]):
        msg = flash_text(r)
        if msg:
            flash(*msg)


def flash_text(r: dict) -> tuple[str, str] | None:
    """What to tell the caller about the automatic message."""
    if r.get("status") == "sent":
        return (f"📲 WhatsApp sent automatically: “{r['label']}” from {r.get('from') or 'the company number'}.", "ok")
    if r.get("status") in ("blocked", "failed"):
        return (f"Automatic WhatsApp not sent ({r.get('label', 'message')}): {r.get('why')}", "warn")
    return None


# -- events beyond stages: inquiries, visits, deals ------------------------------------------------------------
INQUIRY_MESSAGES = {("job", "screened"): ["shortlisted_job_direct"], ("job", "interview"): ["interview_booked_direct"],
                    ("academy", "demo"): ["demo_booked_direct"], ("academy", "enrolled"): ["enrolled_welcome_direct"],
                    ("job", "not_interested"): ["closed_thanks_direct"], ("academy", "not_interested"):
                    ["closed_thanks_direct"]}
NEEDS_WHEN = {"interview_booked_direct", "demo_booked_direct", "visit_booked_direct", "visit_missed_direct"}


def _inquiry_target(db, inq: dict, who: dict | None) -> dict:
    """An academy / job inquiry as a message target: their contact (made once), with contact consent — they wrote or
    called us themselves. A refusal (STOP, do-not-contact) is never overridden."""
    from . import broadcast as BC
    cid = BC.contact_for(db, inq["phone_normalized"], inq["full_name"], who, inq.get("city"))
    BC.grant(db, cid, "service_contact", f"inquiry:{inq['kind']}:{inq.get('source') or 'other'}", who,
             f"{inq.get('ref_code') or 'Inquiry'} — they contacted us themselves")
    return {"id": None, "contact_id": cid, "contact_name": inq["full_name"], "do_not_contact":
            db.scalar("SELECT do_not_contact FROM contacts WHERE id = ?", (cid,)), "status": "active"}


def _when_for(db, entity_type: str, entity_id: int, given: str | None) -> str | None:
    due = given or db.scalar("SELECT due_at FROM tasks WHERE entity_type = ? AND entity_id = ? AND status = 'open' AND "
                             "due_at >= ? ORDER BY due_at LIMIT 1", (entity_type, entity_id, to_iso(now_utc())))
    return fmt_ist(due, "%a %d %b, %I:%M %p") if due else None


def inquiry_status_changed(db, actor: dict, inq_id: int, old: str, new: str, when: str | None = None) -> dict:
    """Academy / job inquiry moved on: the matching message from its owner, with their number."""
    if old == new or not enabled(db, STAGE):
        return {"status": "off"}
    inq = db.one("SELECT * FROM inquiries WHERE id = ?", (inq_id,))
    keys = INQUIRY_MESSAGES.get(((inq or {}).get("kind"), new))
    if not inq or not keys or not inq.get("phone_normalized"):
        return {"status": "skipped"}
    who = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (inq["owner_id"],)) or actor
    extra = {}
    if keys[0] in NEEDS_WHEN:
        w = _when_for(db, "inquiry", inq_id, when)
        if not w:
            return {"status": "skipped", "why": "set the date and time (follow-up) to send the confirmation"}
        extra["when"] = w
    r = _send(db, who, _inquiry_target(db, inq, who), keys, extra)
    if r.get("status") == "sent":
        from . import tasks as T
        T.add_activity(db, None, "inquiry", inq_id, "system", f"WhatsApp sent: “{r['label']}”")
    return r


def visit_booked(db, actor: dict, entity_type: str, entity_id: int, due_at: str) -> dict:
    """A visit / meeting / appointment was booked: confirm it to the person at once, with the time and who to call."""
    if not enabled(db, STAGE) or not due_at or due_at < to_iso(now_utc()):
        return {"status": "off"}
    extra = {"when": fmt_ist(due_at, "%a %d %b, %I:%M %p")}
    if entity_type == "opportunity":
        opp = _opp(db, entity_id)
        if not opp or opp["status"] == "closed" or opp["do_not_contact"]:
            return {"status": "skipped"}
        return _send(db, responsible(db, opp, actor) or actor, opp, ["visit_booked_direct"], extra)
    if entity_type == "inquiry":
        inq = db.one("SELECT * FROM inquiries WHERE id = ?", (entity_id,))
        if not inq or not inq.get("phone_normalized"):
            return {"status": "skipped"}
        who = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (inq["owner_id"],)) or actor
        key = "demo_booked_direct" if inq["kind"] == "academy" else "interview_booked_direct"
        return _send(db, who, _inquiry_target(db, inq, who), [key], extra)
    return {"status": "skipped"}


def deal_visit(db, actor: dict, deal_id: int, when: str, missed: bool = False) -> None:
    """Site visit booked (or missed) on a deal: both the investor and the salon owner hear from their own advisor."""
    if not enabled(db, STAGE):
        return
    d = db.one("SELECT * FROM deals WHERE id = ?", (deal_id,))
    for oid in (d["buyer_opp_id"], d["seller_opp_id"]) if d else ():
        opp = _opp(db, oid) if oid else None
        if not opp or opp["status"] == "closed" or opp["do_not_contact"]:
            continue
        key = "visit_missed_direct" if missed else "visit_booked_direct"
        _send(db, responsible(db, opp, actor) or actor, opp, [key], {"when": fmt_ist(when, "%a %d %b, %I:%M %p")})


def buyer_interested(db, actor: dict, deal_id: int) -> None:
    """A deal was opened from an approved match: the salon owner hears that a verified buyer is interested."""
    if not enabled(db, STAGE):
        return
    d = db.one("SELECT * FROM deals WHERE id = ?", (deal_id,))
    opp = _opp(db, d["seller_opp_id"]) if d and d["seller_opp_id"] else None
    if opp and opp["status"] != "closed" and not opp["do_not_contact"]:
        _send(db, responsible(db, opp, actor) or actor, opp, ["buyer_interest_direct"])


# -- once: resend what a refused number never delivered -------------------------------------------
LATE_SWAP = {"missed_call_direct": "enquiry_ack", "callback_request": "enquiry_ack"}   # "I just tried calling" is
# untrue days later: those people get the welcome ("I will call you shortly") instead


def resend_failed(db, number_id: str, dry: bool = False) -> dict:
    """For every chat whose latest message from `number_id` failed and nobody reached the person since: send that
    message again through the normal path (company number; form reminders get a fresh personal link). Skips closed
    leads, opted-out people and anyone already reached. Returns counts and per-chat outcomes."""
    rows = db.all(
        "SELECT m.* FROM messages m WHERE m.id IN (SELECT MAX(id) FROM messages WHERE from_number_id = ? AND "
        "direction = 'out' GROUP BY conversation_id) AND m.status = 'failed' ORDER BY m.id", (number_id,))
    out = {"sent": 0, "skipped": 0, "failed": 0, "blocked": 0, "would_send": 0, "items": []}
    for m in rows:
        reached = db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND direction = 'out' AND id > ? "
                            "AND status IN ('provider_accepted','sent','delivered','read')", (m["conversation_id"], m["id"]))
        opp = _opp(db, m["opportunity_id"]) if m["opportunity_id"] else None
        sender = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (m["sent_by"],)) if m["sent_by"] else None
        why = ("reached since" if reached else "no linked lead" if not opp else "lead closed" if opp["status"] == "closed"
               else "opted out" if opp["do_not_contact"] else "")
        if why:
            r = {"status": "skipped", "why": why}
        elif dry:
            r = {"status": "would_send"}
        elif BASE.get(m["template_key"], m["template_key"]) == "incomplete_form":
            r = send_form(db, sender or responsible(db, opp), opp, reminder=True)
        else:
            key = BASE.get(m["template_key"], m["template_key"])
            r = _send(db, sender or responsible(db, opp), opp, [LATE_SWAP.get(m["template_key"], key)])
        st = r["status"] if r["status"] in out else "skipped"
        out[st] += 1
        out["items"].append({"conv": m["conversation_id"], "was": m["template_key"], "status": r["status"],
                             "why": r.get("why", "")})
    return out
