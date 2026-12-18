"""WhatsApp team inbox, consent-guarded sending, opt-out, webhooks and reviewed batches (PRD §10; Milestone 7).

Every outbound message passes one gate (`check_send`) — template approved and fully filled (UAT-29), contact reachable,
not opted out (UAT-23), the right consent for the purpose (service vs marketing, UAT-30), frequency caps — and a
collision check that warns when a colleague is already talking to this person (UAT-44). Batches re-run the gate for
every recipient at the moment of sending (UAT-45). Timeouts are 'uncertain' and need a person to resolve them; they are
never resent automatically (UAT-25). Webhook events are processed once, however often the provider repeats them (UAT-24).
"""
from __future__ import annotations

import json
from datetime import timedelta

from flask import current_app, has_app_context

from .. import audit, messaging
from ..permissions import user_can
from ..timeutil import now_iso, now_utc, to_iso
from . import tasks as T
from .common import normalize_indian_mobile
from .errors import PermissionDenied, ValidationError

SERVICE_WINDOW_H = 24          # provider's customer-service window for free-text replies
COLLISION_MIN = 30             # warn if a colleague messaged this person in the last 30 minutes
DAILY_CAP = 3                  # max outbound messages per contact per 24 h (proposal, D-43)
CAP_EXEMPT = {"seminar_registered_direct", "seminar_reminder_direct"}   # a booking's own confirmation / joining link
MARKETING_DAYS = 7             # max one marketing message per contact per 7 days (proposal, D-43)
OPT_OUT_WORDS = {"stop", "unsubscribe", "stop messages", "opt out", "optout"}
OPT_IN_WORDS = {"start", "unstop"}
UPDATES_WORDS = {"updates", "update", "yes updates", "subscribe"}   # opt in to new opportunities (marketing)
INTEREST_WORDS = {"yes", "interested", "call me", "yes please", "call"}
STATUS_RANK = {"queued": 0, "provider_accepted": 1, "sent": 2, "delivered": 3, "read": 4}
STATUS_LABELS = {"queued": "Queued", "provider_accepted": "Accepted by provider", "sent": "Sent", "delivered": "Delivered",
                 "read": "Read", "failed": "Failed", "uncertain": "Uncertain — needs review", "suppressed": "Suppressed",
                 "received": "Received"}


class CollisionWarning(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(message)


def _config():
    return current_app.config if has_app_context() else None


# -- Templates --------------------------------------------------------------------------------
def ensure_templates(db) -> None:
    """Add any built-in template that is not in the database yet (edits made by an admin are kept), and give
    untouched built-ins their Meta category and Meta name."""
    from .. import meta_templates as MT
    rows = {r["key"]: r for r in db.all("SELECT * FROM message_templates")}
    missing = {k: v for k, v in messaging.TEMPLATES.items() if k not in rows}
    stale = [r for k, r in rows.items() if k in MT.META_CATEGORY and not r.get("meta_category")]
    if not missing and not stale:
        return
    now = now_iso()
    with db:
        for key, (name, cat, body) in missing.items():
            db.insert("message_templates", {"key": key, "name": name, "category": cat, "body": body,
                                            "status": "approved_local", "created_at": now, "updated_at": now,
                                            "meta_category": MT.META_CATEGORY.get(key), "provider_name": MT.meta_name(key),
                                            "notes": "Internal wording approved for testing; needs Meta approval "
                                                     "before live use."})
        for r in stale:
            upd = {"meta_category": MT.META_CATEGORY[r["key"]], "provider_name": r["provider_name"] or MT.meta_name(r["key"])}
            builtin = messaging.TEMPLATES.get(r["key"])
            if builtin and not r["created_by"] and r["body"] == builtin[2]:
                upd["category"] = builtin[1]  # e.g. the re-engagement follow-up is MARKETING under Meta's rules
            db.update("message_templates", r["id"], upd)


def usable_templates(db, live: bool) -> list[dict]:
    """Templates staff may pick: approved internally in test mode; once live, only Meta-approved with matching text."""
    ensure_templates(db)
    rows = db.all("SELECT * FROM message_templates WHERE status IN ('approved_local','provider_approved') ORDER BY name")
    rows = [r for r in rows if r["key"] != "optout_confirm"]  # system reply, never chosen by hand
    if live:
        rows = [r for r in rows if r["status"] == "provider_approved" and r["meta_status"] == "APPROVED"
                and not r["meta_issue"]]
    return rows


def template(db, key: str) -> dict | None:
    ensure_templates(db)
    return db.one("SELECT * FROM message_templates WHERE key = ?", (key,))


def template_problems(t: dict | None, variables: dict, live: bool) -> list[str]:
    """UAT-29: a template with missing placeholders (or not approved) cannot be dispatched."""
    if not t:
        return ["Unknown template"]
    out = []
    if t["status"] in ("draft", "paused", "rejected"):
        out.append(f"Template '{t['name']}' is {t['status']} — it must be approved before use")
    if live and (t["status"] != "provider_approved" or (t.get("meta_status") or "") != "APPROVED"):
        out.append(f"Template '{t['name']}' is not confirmed as approved by Meta (use 'Check with Meta')")
    elif live and t.get("meta_issue"):
        out.append(f"Template '{t['name']}': {t['meta_issue']}")
    elif live and not (t.get("provider_name") or "").strip():
        out.append(f"Template '{t['name']}' has no Meta template name recorded")
    missing = [p for p in messaging.placeholders(t["body"]) if not str(variables.get(p) or "").strip()]
    if missing:
        out.append("Missing values for: " + ", ".join("{" + m + "}" for m in missing))
    return out


def save_template(db, actor, key: str, name: str, category: str, body: str, status: str,
                  provider_name: str | None = None) -> None:
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    key = (key or "").strip().lower()
    if not key.replace("_", "").isalnum() or not (name or "").strip() or not (body or "").strip():
        raise ValidationError({"template": "Key (letters, digits, _), name and text are required."})
    if category not in ("service", "marketing") or status not in ("draft", "approved_local", "paused"):
        raise ValidationError({"template": "Choose a valid category and status."})
    if "stop" not in body.lower():
        raise ValidationError({"body": "Every customer template must tell people how to opt out (e.g. 'Reply STOP')."})
    from .. import meta_templates as MT
    provider_name = MT.meta_name((provider_name or "").strip() or key)
    now = now_iso()
    with db:
        ex = db.one("SELECT * FROM message_templates WHERE key = ?", (key,))
        if ex:
            changed = ex["body"] != body.strip() or (ex["provider_name"] or "") != provider_name
            db.update("message_templates", ex["id"], {
                "name": name.strip(), "category": category, "body": body.strip(), "status": status,
                "version": ex["version"] + (ex["body"] != body.strip()), "provider_name": provider_name,
                "meta_category": "MARKETING" if category == "marketing" else (ex["meta_category"] or "UTILITY"),
                "updated_at": now,
                # any wording change needs Meta's approval again before live use
                **({"meta_status": None, "meta_issue": "Changed after the last check with Meta — check again."}
                   if changed and ex["meta_status"] else {})})
        else:
            db.insert("message_templates", {"key": key, "name": name.strip(), "category": category, "body": body.strip(),
                                            "status": status, "provider_name": provider_name,
                                            "meta_category": "MARKETING" if category == "marketing" else "UTILITY",
                                            "created_by": actor["id"], "created_at": now,
                                            "updated_at": now})
        audit.record(db, actor["id"], "template.saved", None, None, {"key": key, "status": status})


# -- Which number a message goes from ------------------------------------------------------------
def sender_number(db, actor, conv: dict | None = None, free_text: bool = False) -> str | None:
    """Replies go from the number the customer wrote to (WhatsApp's 24-hour window belongs to that number).
    New template messages go from the sender's own WhatsApp number if they have one, else the company number (None)."""
    if free_text and conv and conv.get("business_number_id"):
        from .wa_health import team_number_problem
        if not team_number_problem(db, conv["business_number_id"]):
            return conv["business_number_id"]
        return None           # that number was refused by Meta (never reached the customer): the company number
    if actor:
        u = db.one("SELECT full_name, wa_phone_number_id FROM users WHERE id = ?", (actor["id"],))
        if not u or not u["wa_phone_number_id"]:
            return None
        from .wa_health import last_check
        line = next((ln for ln in (last_check(db) or {}).get("lines", [])
                     if ln[0] == f"Team number {u['full_name']}"), None)
        if line and not line[1]:
            return None       # Meta said this person's own number isn't ready: send from the company number
        from .wa_health import team_number_problem
        if team_number_problem(db, u["wa_phone_number_id"]):
            return None       # Meta refused their number on the last send: the company number until it's fixed
        return u["wa_phone_number_id"]
    return None


def number_label(db, number_id: str | None) -> str:
    if not number_id:
        return "the company WhatsApp number"
    u = db.one("SELECT full_name, wa_number FROM users WHERE wa_phone_number_id = ?", (number_id,))
    if u:
        return f"{u['full_name'].split()[0]}'s WhatsApp ({u['wa_number'] or 'number id …' + number_id[-4:]})"
    return f"WhatsApp number id …{number_id[-4:]}"


def set_team_number(db, actor, user_id: int, wa_number: str | None, number_id: str | None) -> None:
    """Admin: connect a team member's WhatsApp Business number (registered in Salon Shastra's Meta account)."""
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    u = db.one("SELECT * FROM users WHERE id = ? AND role <> 'finance'", (user_id,))
    if not u:
        raise ValidationError({"user": "Choose a team member."})
    wa_number = (wa_number or "").strip()
    number_id = (number_id or "").strip()
    if not wa_number and not number_id:
        norm, nid = None, None  # disconnect: this person's messages go from the company number again
    else:
        norm, err = normalize_indian_mobile(wa_number)
        if err or not norm:
            raise ValidationError({"wa_number": "Enter the WhatsApp number as a 10-digit Indian mobile."})
        if number_id and (not number_id.isdigit() or len(number_id) < 6):
            raise ValidationError({"number_id": "Enter Meta's phone number ID (digits only, from WhatsApp Manager / API setup)."})
        nid = number_id or None  # number saved now; the Meta ID is added once the number is in Meta's account
        # (no "? IS NOT NULL": PostgreSQL cannot tell the type of a bare parameter)
        clash = db.scalar("SELECT full_name FROM users WHERE id <> ? AND (wa_phone_number_id = ? OR wa_number = ?)",
                          (user_id, nid or "-", norm))
        if clash:
            raise ValidationError({"number_id": f"That number is already connected to {clash}."})
    with db:
        db.update("users", user_id, {"wa_number": norm, "wa_phone_number_id": nid})
        audit.record(db, actor["id"], "whatsapp.team_number", "user", user_id,
                     {"number": norm, "number_id": nid, "previous": u.get("wa_phone_number_id")})


# -- Conversations ----------------------------------------------------------------------------
def conversation_for(db, phone: str, contact_id: int | None = None) -> dict:
    conv = db.one("SELECT * FROM conversations WHERE phone = ?", (phone,))
    if conv:
        if contact_id and not conv["contact_id"]:
            db.update("conversations", conv["id"], {"contact_id": contact_id, "updated_at": now_iso()})
            conv["contact_id"] = contact_id
        return conv
    now = now_iso()
    cid = db.insert("conversations", {"phone": phone, "contact_id": contact_id, "status": "open", "created_at": now,
                                      "updated_at": now})
    return db.one("SELECT * FROM conversations WHERE id = ?", (cid,))


def _latest(db, contact_id, purpose):
    return db.one("SELECT * FROM contact_consents WHERE contact_id = ? AND purpose = ? ORDER BY captured_at DESC, id DESC "
                  "LIMIT 1", (contact_id, purpose))


def opted_out(db, contact_id) -> bool:
    c = _latest(db, contact_id, "service_contact")
    return bool(c and not c["granted"] and (c["source"] or "").startswith("whatsapp_optout"))


def check_send(db, actor, contact_id: int, category: str) -> tuple[list[str], list[str]]:
    """(blocking reasons, warnings) for messaging this contact now."""
    blocks, warns = [], []
    from .wa_switch import REASON as _STOP_REASON
    from .wa_switch import is_stopped
    if is_stopped(db):
        return [_STOP_REASON], []
    contact = db.one("SELECT * FROM contacts WHERE id = ?", (contact_id,))
    if not contact or not contact["phone_normalized"]:
        return ["no mobile number"], []
    if contact["do_not_contact"]:
        blocks.append("the contact asked not to be contacted")
    if opted_out(db, contact_id):
        blocks.append("the contact opted out of messages (replied STOP)")
    purpose = "marketing" if category == "marketing" else "service_contact"
    c = _latest(db, contact_id, purpose)
    if not c or not c["granted"]:
        blocks.append("no marketing consent" if purpose == "marketing" else "no consent to be contacted")
    since = to_iso(now_utc() - timedelta(hours=24))
    conv = db.one("SELECT * FROM conversations WHERE phone = ?", (contact["phone_normalized"],))
    if conv:
        n = db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND direction = 'out' AND created_at >= ? "
                      "AND status NOT IN ('failed','suppressed')", (conv["id"], since))
        if n >= DAILY_CAP:
            blocks.append(f"already messaged {n} times in the last 24 hours (limit {DAILY_CAP})")
        if category == "marketing" and db.scalar(
                "SELECT COUNT(*) FROM messages m JOIN message_templates t ON t.key = m.template_key WHERE "
                "m.conversation_id = ? AND t.category = 'marketing' AND m.created_at >= ? AND m.status NOT IN "
                "('failed','suppressed')", (conv["id"], to_iso(now_utc() - timedelta(days=MARKETING_DAYS)))):
            blocks.append(f"already received a marketing message in the last {MARKETING_DAYS} days")
        recent = to_iso(now_utc() - timedelta(minutes=COLLISION_MIN))
        if actor and conv["last_outbound_by"] and conv["last_outbound_by"] != actor["id"] and \
                (conv["last_outbound_at"] or "") >= recent:
            who = db.scalar("SELECT full_name FROM users WHERE id = ?", (conv["last_outbound_by"],))
            warns.append(f"{who} messaged this person {_ago(conv['last_outbound_at'])}")
        if actor and conv["assigned_to"] and conv["assigned_to"] != actor["id"] and conv["status"] == "open":
            who = db.scalar("SELECT full_name FROM users WHERE id = ?", (conv["assigned_to"],))
            warns.append(f"this conversation is assigned to {who}")
    return blocks, warns


def _ago(iso):
    from ..timeutil import relative
    return relative(iso)


def send(db, actor, *, contact_id: int, opportunity_id: int | None = None, template_key: str | None = None,
         variables: dict | None = None, text: str | None = None, stored_variables: dict | None = None,
         invitation_id: int | None = None, batch_id: int | None = None, acknowledge: bool = False,
         system: bool = False, approved: bool = False) -> dict:
    """Send one WhatsApp message through the active provider. Returns the stored message row.

    `variables` go to the provider; `stored_variables` (if given) replace them in the stored copy, so secret links
    are never kept in the message log."""
    if actor and not user_can(db, actor, "crm.log_activity"):
        raise PermissionDenied("crm.log_activity")  # e.g. Finance can never message customers
    cfg = _config()
    status = messaging.whatsapp_status(cfg)
    contact = db.one("SELECT * FROM contacts WHERE id = ?", (contact_id,))
    if not contact or not contact["phone_normalized"]:
        raise ValidationError({"send": "This contact has no mobile number."})
    conv = conversation_for(db, contact["phone_normalized"], contact_id)
    variables = dict(variables or {})
    t = None
    as_text = False
    if text is not None:  # free text: only as a reply inside the customer-service window
        if not text.strip():
            raise ValidationError({"text": "Write a message."})
        window_ok = conv["last_inbound_at"] and conv["last_inbound_at"] >= to_iso(now_utc() - timedelta(hours=SERVICE_WINDOW_H))
        if not window_ok:
            raise ValidationError({"text": "Free text is only allowed within 24 hours of the customer's last message. "
                                           "Use an approved template instead."})
        category, body, stored = "service", text.strip()[:2000], text.strip()[:2000]
        blocks, warns = check_send(db, actor, contact_id, category)
        blocks = [b for b in blocks if not b.startswith("no consent")]  # replying to the customer's own message
    else:
        t = template(db, template_key)
        if not batch_id and (not approved or utility_only(db)):   # its approved utility version goes instead
            from . import utility_msgs as U
            t, variables = U.prefer_utility(db, t, variables, contact_id, opportunity_id, status["live"])
            template_key = t["key"] if t else template_key
        probs = template_problems(t, variables, status["live"])
        if probs:
            raise ValidationError({"template": "Cannot send: " + "; ".join(probs) + "."})
        if is_marketing(t) and utility_only(db):
            window_ok = conv["last_inbound_at"] and conv["last_inbound_at"] >= to_iso(
                now_utc() - timedelta(hours=SERVICE_WINDOW_H))
            if not window_ok or batch_id:
                audit.record(db, actor["id"] if actor else None, "message.blocked", "contact", contact_id,
                             {"reasons": ["utility only: Meta bills this template as marketing"],
                              "template": template_key}, outcome="denied")
                raise ValidationError({"send": "Not sent: Meta charges this message as marketing, and TeamOS is set "
                                               "to send utility messages only. Use a utility message, or reply once "
                                               "the person writes to us (replies are free)."})
            as_text = True       # they wrote in the last 24 hours: the same words as a normal reply — free
        category = t["category"]
        if batch_id and t.get("meta_category") == "MARKETING":
            category = "marketing"           # Meta bills and limits it as marketing: only people who agreed to updates
        body = messaging.render(t["body"], variables)
        stored = messaging.render(t["body"], {**variables, **(stored_variables or {})})
        blocks, warns = check_send(db, actor, contact_id, category)
        if template_key in CAP_EXEMPT:      # the class they paid for: its reminder is never held back by the cap
            blocks = [b for b in blocks if not b.startswith("already messaged")]
    if blocks:
        audit.record(db, actor["id"] if actor else None, "message.blocked", "contact", contact_id,
                     {"reasons": blocks, "template": template_key}, outcome="denied")
        raise ValidationError({"send": "Not sent: " + "; ".join(blocks) + "."})
    if warns and not acknowledge and not system:
        raise CollisionWarning("Heads-up: " + "; ".join(warns) + ". Send anyway?")
    if as_text:
        text, t = body, None     # sent as a plain reply (the template key is kept on the record for repeat checks)
    if t is not None and is_marketing(t) and not approved and not batch_id and (
            system or not (actor and user_can(db, actor, "settings.manage"))):
        # Meta charges for marketing messages: they wait for an admin (a bulk batch is approved as a whole)
        held = hold_for_approval(db, actor, contact_id, opportunity_id, template_key, variables, stored,
                                 "automatic" if system else None)
        raise ValidationError({"send": "Waiting for admin approval — this is a marketing message (Meta charges for "
                                       "it)." + ("" if held else " It is already in the approval list.")})
    prov = messaging.provider(cfg)
    now = now_iso()
    nid = sender_number(db, actor, conv, free_text=text is not None)
    from .. import meta_templates as MT

    def _go(number_id):
        try:
            return prov.send(contact["phone_normalized"], body, template_key if t else None, from_number_id=number_id,
                             template_name=(t["provider_name"] or MT.meta_name(t["key"])) if t else None,
                             language=t["language"] if t else "en",
                             params=[MT.clean_param(variables.get(p, "")) for p in
                                     messaging.ordered_placeholders(t["body"])] if t else None)
        except messaging.ProviderTimeout as e:
            return {"status": "uncertain", "detail": f"No answer from the provider ({e}). It may or may not have been "
                                                     "sent — check before sending again."}
    res = _go(nid)
    if nid and res["status"] == "failed" and t is not None:
        from .wa_health import explain
        if explain(res.get("detail"))["blocking"]:
            # the team member's own number was refused (e.g. not registered): record that, then send the same
            # template from the company number so the customer still gets it
            with db:
                db.insert("messages", {
                    "conversation_id": conv["id"], "direction": "out", "kind": "template", "template_key": template_key,
                    "body": stored, "status": "failed", "provider": prov.name, "provider_message_id": None,
                    "error": res.get("detail"), "sent_by": actor["id"] if actor else None,
                    "opportunity_id": opportunity_id, "invitation_id": invitation_id, "batch_id": batch_id,
                    "created_at": now, "status_at": now, "from_number_id": nid})
            nid = None
            res = _go(None)
            if res["status"] != "failed":
                res["detail"] = ("Sent from the company number — Meta refused your own WhatsApp number "
                                 "(see WhatsApp settings).")
    with db:
        mid = db.insert("messages", {
            "conversation_id": conv["id"], "direction": "out", "kind": "text" if text is not None else "template",
            "template_key": template_key, "body": stored, "status": res["status"], "provider": prov.name,
            "provider_message_id": res.get("provider_message_id"), "error": None if res["status"] != "failed"
            else res.get("detail"), "sent_by": actor["id"] if actor else None, "opportunity_id": opportunity_id,
            "invitation_id": invitation_id, "batch_id": batch_id, "created_at": now, "status_at": now,
            "from_number_id": nid})
        db.update("conversations", conv["id"], {"last_message_at": now, "last_outbound_at": now,
                                                "last_outbound_by": actor["id"] if actor else None, "updated_at": now,
                                                "status": "open", "unread": 0, "business_number_id": nid})
        if actor and not system and not batch_id and res["status"] != "failed":   # a person is talking: bot waits
            from .chat_care import pause_bot
            pause_bot(db, conv["id"], actor["id"])
        if opportunity_id:
            db.execute("INSERT INTO conversation_links (conversation_id, opportunity_id, linked_by, linked_at) "
                       "SELECT ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM conversation_links WHERE conversation_id = ? "
                       "AND opportunity_id = ?)", (conv["id"], opportunity_id, actor["id"] if actor else None, now,
                                                   conv["id"], opportunity_id))
        if res["status"] == "uncertain" and actor:
            T.notify(db, actor["id"], "message", "A WhatsApp send is uncertain — please check before resending",
                     f"/inbox/{conv['id']}")
        audit.record(db, actor["id"] if actor else None, "message.sent", "conversation", conv["id"],
                     {"message": mid, "status": res["status"], "template": template_key, "provider": prov.name,
                      "provider_message_id": res.get("provider_message_id")})
    return {**db.one("SELECT * FROM messages WHERE id = ?", (mid,)), "detail": res.get("detail"), "warnings": warns}


def reply_unmatched(db, actor, conv_id: int, text: str) -> dict:
    """Free-text reply to someone who wrote in from a number not yet in the CRM (e.g. "I saw your ad").

    Allowed only inside the 24-hour window the customer opened, never after they said STOP, and within the daily cap.
    Templates (outbound-first messages) still need a linked record with consent."""
    if not user_can(db, actor, "crm.log_activity"):
        raise PermissionDenied("crm.log_activity")
    conv = db.one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    if not conv or conv["contact_id"]:
        raise ValidationError({"text": "Use the normal reply box for linked conversations."})
    if not (text or "").strip():
        raise ValidationError({"text": "Write a message."})
    if not (conv["last_inbound_at"] and conv["last_inbound_at"] >= to_iso(now_utc() - timedelta(hours=SERVICE_WINDOW_H))):
        raise ValidationError({"text": "This person last wrote more than 24 hours ago. Link or create their record first, "
                                       "then use an approved template."})
    last_in = db.scalar("SELECT body FROM messages WHERE conversation_id = ? AND direction = 'in' ORDER BY id DESC LIMIT 1",
                        (conv_id,))
    if (last_in or "").strip().lower().rstrip(".!") in OPT_OUT_WORDS:
        raise ValidationError({"text": "Not sent: they asked to stop receiving messages."})
    n = db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND direction = 'out' AND created_at >= ? AND "
                  "status NOT IN ('failed','suppressed')", (conv_id, to_iso(now_utc() - timedelta(hours=24))))
    if n >= DAILY_CAP:
        raise ValidationError({"text": f"Not sent: already messaged {n} times in the last 24 hours (limit {DAILY_CAP})."})
    body = text.strip()[:2000]
    prov = messaging.provider(_config())
    nid = conv.get("business_number_id")
    try:
        res = prov.send(conv["phone"], body, None, from_number_id=nid)
    except messaging.ProviderTimeout as e:
        res = {"status": "uncertain", "detail": f"No answer from the provider ({e}). Check before sending again."}
    now = now_iso()
    with db:
        mid = db.insert("messages", {
            "conversation_id": conv_id, "direction": "out", "kind": "text", "template_key": None, "body": body,
            "status": res["status"], "provider": prov.name, "provider_message_id": res.get("provider_message_id"),
            "error": res.get("detail") if res["status"] == "failed" else None, "sent_by": actor["id"],
            "created_at": now, "status_at": now, "from_number_id": nid})
        db.update("conversations", conv_id, {"last_message_at": now, "last_outbound_at": now, "last_outbound_by": actor["id"],
                                             "updated_at": now, "status": "open", "unread": 0,
                                             "assigned_to": conv["assigned_to"] or actor["id"]})
        audit.record(db, actor["id"], "message.sent", "conversation", conv_id,
                     {"message": mid, "status": res["status"], "unmatched": True, "provider": prov.name})
    return {**db.one("SELECT * FROM messages WHERE id = ?", (mid,)), "detail": res.get("detail")}


def resolve_uncertain(db, actor, message_id: int, outcome: str) -> None:
    if not user_can(db, actor, "crm.log_activity"):
        raise PermissionDenied("crm.log_activity")
    m = db.one("SELECT * FROM messages WHERE id = ?", (message_id,))
    if not m or m["status"] != "uncertain":
        raise ValidationError("Only uncertain messages need resolving.")
    if outcome not in ("sent", "failed"):
        raise ValidationError("Choose whether it reached the customer.")
    with db:
        db.update("messages", message_id, {"status": outcome, "resolved_by": actor["id"], "resolved_at": now_iso(),
                                           "status_at": now_iso()})
        audit.record(db, actor["id"], "message.resolved", "message", message_id, {"outcome": outcome})


# -- Inbound, opt-out, status updates -------------------------------------------------------------
def _contact_for_phone(db, phone):
    rows = db.all("SELECT id FROM contacts WHERE phone_normalized = ? OR alt_phone_normalized = ?", (phone, phone))
    return rows[0]["id"] if len(rows) == 1 else None   # 0 or ambiguous → unmatched queue, never guessed (UAT-43)


def record_inbound(db, phone_raw: str, text: str, provider_message_id: str, at: str | None = None,
                   provider: str = messaging.PROVIDER_NAME, business_number_id: str | None = None) -> dict | None:
    phone, err = normalize_indian_mobile(phone_raw if str(phone_raw).startswith("+") else "+" + str(phone_raw))
    phone = phone or ("+" + str(phone_raw).lstrip("+"))
    if provider_message_id and db.scalar("SELECT id FROM messages WHERE provider_message_id = ?", (provider_message_id,)):
        return None  # duplicate delivery of the same inbound message
    now = at or now_iso()
    contact_id = _contact_for_phone(db, phone)
    with db:
        conv = conversation_for(db, phone, contact_id)
        mid = db.insert("messages", {"conversation_id": conv["id"], "direction": "in", "kind": "text",
                                     "body": (text or "")[:4000], "status": "received", "provider": provider,
                                     "provider_message_id": provider_message_id, "created_at": now, "status_at": now})
        upd = {"last_message_at": now, "last_inbound_at": now, "status": "open", "unread": conv["unread"] + 1,
               "updated_at": now}
        if business_number_id:
            upd["business_number_id"] = business_number_id
            owner = db.scalar("SELECT id FROM users WHERE wa_phone_number_id = ? AND is_active = 1", (business_number_id,))
            if owner and not conv["assigned_to"]:
                upd["assigned_to"] = owner  # a customer who writes to Harika's number lands with Harika
                conv["assigned_to"] = owner
        db.update("conversations", conv["id"], upd)
        word = (text or "").strip().lower().rstrip(".!")
        if conv["contact_id"] and word in OPT_OUT_WORDS:
            opt_out(db, conv["contact_id"], conv, provider)
        elif conv["contact_id"] and word in UPDATES_WORDS:
            grant_marketing(db, None, conv["contact_id"], "whatsapp_updates", now)
        if conv["contact_id"] and word in INTEREST_WORDS | UPDATES_WORDS:
            for o in db.all("SELECT id, kind, primary_owner_id, ref_code FROM opportunities WHERE contact_id = ? AND "
                            "status <> 'closed'", (conv["contact_id"],)):
                if o["primary_owner_id"] and not db.scalar(
                        "SELECT COUNT(*) FROM tasks WHERE entity_type = 'opportunity' AND entity_id = ? AND status = "
                        "'open' AND title LIKE 'Replied on WhatsApp%'", (o["id"],)):
                    T.create_task(db, None, title=f"Replied on WhatsApp: \"{(text or '').strip()[:40]}\" — call now",
                                  assignee_id=o["primary_owner_id"], due_at=T.first_contact_due(60), task_type="call",
                                  priority="high", entity_type="opportunity", entity_id=o["id"])
        if conv["contact_id"] and word in OPT_IN_WORDS:
            db.insert("contact_consents", {"contact_id": conv["contact_id"], "purpose": "service_contact", "channel":
                                           "whatsapp", "granted": 1, "source": "whatsapp_optin", "text_version": "START",
                                           "note": "Customer replied START", "captured_at": now})
        recipients = {conv["assigned_to"]} if conv["assigned_to"] else {
            r["primary_owner_id"] for r in db.all("SELECT o.primary_owner_id FROM opportunities o WHERE o.contact_id = ? "
                                                  "AND o.status <> 'closed'", (conv["contact_id"],))} if conv["contact_id"] else set()
        if not recipients:
            recipients = {r["id"] for r in db.all("SELECT id FROM users WHERE role IN ('super_admin','team_lead') "
                                                  "AND is_active = 1")}
        name = db.scalar("SELECT full_name FROM contacts WHERE id = ?", (conv["contact_id"],)) if conv["contact_id"] else phone
        for uid in recipients - {None}:
            T.notify(db, uid, "message", f"New WhatsApp message from {name}", f"/inbox/{conv['id']}")
    return db.one("SELECT * FROM messages WHERE id = ?", (mid,))


def grant_marketing(db, actor, contact_id: int, source: str, at: str | None = None) -> None:
    """The person agreed to receive new opportunities / updates on WhatsApp (said so on a call, or replied UPDATES)."""
    if opted_out(db, contact_id):
        return
    c = _latest(db, contact_id, "marketing")
    if c and c["granted"]:
        return
    db.insert("contact_consents", {"contact_id": contact_id, "purpose": "marketing", "channel": "whatsapp", "granted": 1,
                                   "source": source, "text_version": "UPDATES" if source == "whatsapp_updates" else None,
                                   "note": "Agreed on the call" if source == "verbal_on_call"
                                   else "Customer replied UPDATES on WhatsApp",
                                   "captured_by": actor["id"] if actor else None, "captured_at": at or now_iso()})
    audit.record(db, actor["id"] if actor else None, "consent.marketing", "contact", contact_id, {"source": source})


REFUSAL_SOURCES = ("staff_do_not_contact", "whatsapp_optout")


def is_refusal(row: dict | None) -> bool:
    """The person said NO (Do not contact, replied STOP). A "not given" row from a sheet import, a form left half-way
    or an unticked box on the new-lead page is not a refusal — it can be given later."""
    return bool(row and not row["granted"] and (row.get("source") or "") in REFUSAL_SOURCES)


def grant_contact(db, actor, contact_id: int, source: str) -> bool:
    """They agreed (on a call) that we may contact them about their enquiry — form links, updates on WhatsApp.
    Never overrides a real refusal. True if recorded now."""
    if db.scalar("SELECT do_not_contact FROM contacts WHERE id = ?", (contact_id,)) or opted_out(db, contact_id):
        return False
    c = _latest(db, contact_id, "service_contact")
    if (c and c["granted"]) or is_refusal(c):
        return False
    db.insert("contact_consents", {"contact_id": contact_id, "purpose": "service_contact", "channel": "any",
                                   "granted": 1, "source": source, "note": "Agreed on the call",
                                   "captured_by": actor["id"] if actor else None, "captured_at": now_iso()})
    audit.record(db, actor["id"] if actor else None, "consent.contact", "contact", contact_id, {"source": source})
    return True


def opt_out(db, contact_id: int, conv: dict, provider: str) -> None:
    """UAT-23/45: stop future outreach everywhere, cancel queued batch sends, tell the owner, confirm to the customer."""
    now = now_iso()
    for purpose in ("service_contact", "marketing"):
        db.insert("contact_consents", {"contact_id": contact_id, "purpose": purpose, "channel": "any", "granted": 0,
                                       "source": "whatsapp_optout", "text_version": "STOP",
                                       "note": "Customer replied STOP on WhatsApp", "captured_at": now})
    db.execute("UPDATE batch_recipients SET status = 'suppressed', reason = 'opted out' WHERE contact_id = ? AND "
               "status = 'pending'", (contact_id,))
    for o in db.all("SELECT id, primary_owner_id, ref_code FROM opportunities WHERE contact_id = ? AND status <> 'closed'",
                    (contact_id,)):
        T.add_activity(db, None, "opportunity", o["id"], "system", "Customer opted out of WhatsApp messages (STOP)")
        if o["primary_owner_id"]:
            T.create_task(db, None, title=f"Customer opted out on WhatsApp — review how to proceed ({o['ref_code']})",
                          assignee_id=o["primary_owner_id"], due_at=T.first_contact_due(24 * 60), task_type="review",
                          priority="normal", entity_type="opportunity", entity_id=o["id"])
    res = messaging.provider(_config()).send(conv["phone"], messaging.TEMPLATES["optout_confirm"][2], "optout_confirm")
    db.insert("messages", {"conversation_id": conv["id"], "direction": "out", "kind": "system",
                           "template_key": "optout_confirm", "body": messaging.TEMPLATES["optout_confirm"][2],
                           "status": res.get("status", "failed"), "provider": provider,
                           "provider_message_id": res.get("provider_message_id"), "created_at": now, "status_at": now})
    audit.record(db, None, "consent.opt_out", "contact", contact_id, {"channel": "whatsapp"})


META_ERRORS = {
    131049: "Meta held it back: this person has received many marketing messages lately. Try again in a few days, "
            "or call them.",
    131050: "This person has stopped marketing messages from businesses on WhatsApp.",
    131026: "Could not be delivered: the number is not on WhatsApp or cannot receive messages (old app, blocked us).",
    131047: "More than 24 hours since they last wrote: only an approved template can be sent now.",
    131051: "WhatsApp does not support this kind of message.",
    131053: "Meta could not download the picture / video / audio. Check the file in the media library.",
    131056: "Too many messages to this person in a short time — slow down.",
    132001: "Template not found in Meta (or not approved in this language).",
    132015: "Meta paused this template because of low quality ratings.",
    132016: "Meta disabled this template because of low quality ratings.",
    130472: "Meta's own experiment: this message was not delivered to this person.",
}


def meta_error_text(errors: list | None) -> str | None:
    if not errors:
        return None
    e = errors[0] or {}
    code = e.get("code")
    nice = META_ERRORS.get(int(code)) if str(code or "").isdigit() else None
    return (nice + f" (Meta {code})") if nice else (e.get("title") or e.get("message") or f"Meta error {code}")


def apply_status(db, provider_message_id: str, status: str, error: str | None = None) -> bool | None:
    """True = applied; False = nothing new (a repeat or an older status); None = no such message (yet)."""
    m = db.one("SELECT * FROM messages WHERE provider_message_id = ?", (provider_message_id,))
    if not m:
        return None
    if status == "failed":
        db.update("messages", m["id"], {"status": "failed", "error": (error or "Provider reported failure")[:300],
                                        "status_at": now_iso()})
        return True
    if status in STATUS_RANK and STATUS_RANK.get(status, 0) > STATUS_RANK.get(m["status"], -1):
        db.update("messages", m["id"], {"status": status, "status_at": now_iso()})   # only ever moves forward
        return True
    return False


def ingest_webhook(db, payload: dict, provider: str = "meta-cloud") -> dict:
    """Store each event once (provider event id is unique) and process it; failures stay visible for retry."""
    stats = {"new": 0, "duplicate": 0, "failed": 0}
    events = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            v = change.get("value", {})
            to_number = (v.get("metadata") or {}).get("phone_number_id")
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in v.get("contacts", [])}
            for msg in v.get("messages", []):
                events.append((msg.get("id"), "message", {**msg, "_to_number_id": to_number,
                                                          "_profile_name": names.get(msg.get("from"))}))
            for st in v.get("statuses", []):
                events.append((f"{st.get('id')}:{st.get('status')}", "status", st))
    for event_id, kind, body in events:
        if not event_id:
            continue
        ex = db.one("SELECT * FROM webhook_events WHERE event_id = ?", (event_id,))
        if ex and ex["status"] in ("processed", "ignored"):
            stats["duplicate"] += 1
            continue
        if not ex:
            db.insert("webhook_events", {"provider": provider, "event_id": event_id, "kind": kind,
                                         "payload": json.dumps(body), "received_at": now_iso()})
            ex = db.one("SELECT * FROM webhook_events WHERE event_id = ?", (event_id,))
        process_event(db, ex)  # new, or a previously failed event being redelivered
        failed = db.scalar("SELECT status FROM webhook_events WHERE id = ?", (ex["id"],)) == "failed"
        stats["failed" if failed else "new"] += 1
    return stats


def process_event(db, ev: dict) -> None:
    body = json.loads(ev["payload"])
    try:
        if ev["kind"] == "message":
            from datetime import datetime, timezone
            ts = body.get("timestamp")
            at = to_iso(datetime.fromtimestamp(int(ts), tz=timezone.utc)) if ts else None
            inter = body.get("interactive") or {}
            reply = inter.get("button_reply") or inter.get("list_reply") or {}
            from . import wa_media_in as WM
            media = WM.from_webhook(body)
            text = ((body.get("text") or {}).get("body") or reply.get("title") or (body.get("button") or {}).get("text")
                    or (WM.text_for(*media) if media else None) or f"[{body.get('type') or 'non-text'} message]")
            msg = record_inbound(db, body.get("from", ""), text, body.get("id"), at, provider=ev["provider"],
                                 business_number_id=body.get("_to_number_id"))
            if msg and media:     # keep the photo / voice note: Meta's link expires
                WM.register(db, msg["id"], *media)
            from . import lead_digest
            staff = lead_digest.team_member(db, body.get("from", "")) if msg else None
            if staff:   # a team member writing to the company number (LEADS → their new-lead list): never a lead
                with db:
                    lead_digest.on_team_message(db, staff, msg["conversation_id"], text)
            elif msg:   # a chat from a Meta ad (or any new chat, if switched on) becomes a lead — once
                from . import wa_leads
                raw = str(body.get("from", ""))
                phone, _e = normalize_indian_mobile(raw if raw.startswith("+") else "+" + raw)
                with db:
                    made = wa_leads.on_inbound(db, phone or ("+" + raw.lstrip("+")), text, body.get("referral"),
                                               body.get("_profile_name"), at, msg["conversation_id"])
                if not (made or {}).get("inquiry_id"):      # a new "to sort" lead already read this message
                    try:                # what they say fills the "to sort" lead's fields (Others)
                        from . import lead_sort
                        with db:
                            lead_sort.fill(db, phone or ("+" + raw.lstrip("+")), text, body.get("_profile_name"))
                    except Exception:  # noqa: BLE001 — never loses the customer's message
                        import logging
                        logging.getLogger("teamos.lead_sort").exception("filling the lead failed")
                try:                    # the automatic reply for this category (menus, buttons, media)
                    from . import wa_flows
                    with db:
                        wa_flows.on_inbound(db, msg["conversation_id"], text, reply.get("id"),
                                            body.get("_profile_name"), referral=body.get("referral"))
                except Exception:  # noqa: BLE001 — an auto-reply problem never loses the customer's message
                    import logging
                    logging.getLogger("teamos.wa_flows").exception("flow reply failed")
            outcome = "processed"
        else:
            err = meta_error_text(body.get("errors"))
            done = apply_status(db, body.get("id"), body.get("status"), err)
            # Meta often reports "sent / delivered" before our send has been saved: keep it and try again shortly
            outcome = "processed" if done else ("received" if done is None else "ignored")
        db.update("webhook_events", ev["id"], {"status": outcome, "attempts": ev["attempts"] + 1,
                                               "processed_at": now_iso(), "error": None})
    except Exception as e:  # noqa: BLE001 — keep the event and its error for a visible retry
        db.update("webhook_events", ev["id"], {"status": "failed", "attempts": ev["attempts"] + 1,
                                               "error": f"{type(e).__name__}: {e}"[:500]})


WAIT_DAYS = 3     # a delivery receipt whose message never turns up is let go after this


def retry_failed_events(db, reapply_days: int = 0) -> str:
    """Failed events again; receipts that came before their message was saved (left "received") matched now.
    reapply_days: also re-read receipts marked ignored in that many days (once, after the timing fix)."""
    n = 0
    for ev in db.all("SELECT * FROM webhook_events WHERE status = 'failed' AND attempts < 5"):
        process_event(db, ev)
        n += 1
    since = to_iso(now_utc() - timedelta(days=WAIT_DAYS))
    states = ("received", "ignored") if reapply_days else ("received",)
    floor = to_iso(now_utc() - timedelta(days=max(reapply_days, WAIT_DAYS)))
    matched = 0
    for ev in db.all("SELECT * FROM webhook_events WHERE kind = 'status' AND status IN (" + ",".join("?" * len(states))
                     + ") AND received_at >= ? ORDER BY id", (*states, floor)):
        process_event(db, ev)
        st = db.scalar("SELECT status FROM webhook_events WHERE id = ?", (ev["id"],))
        matched += st == "processed"
        if st == "received" and ev["received_at"] < since:
            db.update("webhook_events", ev["id"], {"status": "ignored"})   # never ours (e.g. sent from a phone)
    return f"retried {n} webhook event(s), matched {matched} delivery receipt(s)"


# -- Staff actions on conversations -------------------------------------------------------------
def assign(db, actor, conv_id: int, user_id: int | None, note: str | None = None) -> None:
    if not user_can(db, actor, "crm.log_activity"):
        raise PermissionDenied("crm.log_activity")
    conv = db.one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    if not conv:
        raise ValidationError("Conversation not found.")
    if conv["assigned_to"] and conv["assigned_to"] != actor["id"] and user_id != actor["id"] \
            and not user_can(db, actor, "crm.assign"):
        raise PermissionDenied("crm.assign")
    u = db.one("SELECT id, full_name FROM users WHERE id = ? AND is_active = 1 AND role <> 'finance'", (user_id,)) \
        if user_id else None
    with db:
        db.update("conversations", conv_id, {"assigned_to": u["id"] if u else None, "updated_at": now_iso()})
        db.insert("messages", {"conversation_id": conv_id, "direction": "out", "kind": "system", "status": "suppressed",
                               "provider": "internal", "body": f"Handed to {u['full_name'] if u else 'nobody'} by "
                               f"{actor['full_name']}" + (f": {note.strip()}" if note and note.strip() else ""),
                               "sent_by": actor["id"], "created_at": now_iso()})
        if u and u["id"] != actor["id"]:
            T.notify(db, u["id"], "assignment", f"{actor['full_name']} handed you a WhatsApp conversation",
                     f"/inbox/{conv_id}")


def link(db, actor, conv_id: int, opportunity_id: int) -> None:
    if not user_can(db, actor, "crm.edit"):
        raise PermissionDenied("crm.edit")
    conv = db.one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    opp = db.one("SELECT id, contact_id, ref_code FROM opportunities WHERE id = ?", (opportunity_id,))
    if not conv or not opp:
        raise ValidationError("Choose a buyer or seller record to link.")
    contact_phone = db.scalar("SELECT phone_normalized FROM contacts WHERE id = ?", (opp["contact_id"],))
    with db:
        if not conv["contact_id"]:
            db.update("conversations", conv_id, {"contact_id": opp["contact_id"], "updated_at": now_iso()})
        db.execute("INSERT INTO conversation_links (conversation_id, opportunity_id, linked_by, linked_at) SELECT ?, ?, ?, ? "
                   "WHERE NOT EXISTS (SELECT 1 FROM conversation_links WHERE conversation_id = ? AND opportunity_id = ?)",
                   (conv_id, opportunity_id, actor["id"], now_iso(), conv_id, opportunity_id))
        T.add_activity(db, actor["id"], "opportunity", opportunity_id, "system",
                       f"WhatsApp conversation with {conv['phone']} linked to this record"
                       + ("" if contact_phone == conv["phone"] else " (different number from the contact's mobile)"))
        audit.record(db, actor["id"], "conversation.linked", "conversation", conv_id, {"opportunity": opportunity_id})


def set_status(db, actor, conv_id: int, status: str) -> None:
    if not user_can(db, actor, "crm.log_activity"):
        raise PermissionDenied("crm.log_activity")
    if status not in ("open", "closed"):
        raise ValidationError("Unknown status.")
    db.update("conversations", conv_id, {"status": status, "unread": 0, "updated_at": now_iso()})


# -- Batches ---------------------------------------------------------------------------------------
AUDIENCES = {
    "buyers_active": ("Active buyers / investors", "o.kind = 'buyer' AND o.status = 'active'"),
    "buyers_nurture": ("Buyers on hold / exploring", "o.kind = 'buyer' AND o.status = 'holding'"),
    "sellers_active": ("Active salon owners", "o.kind = 'seller' AND o.status = 'active'"),
    "sellers_nurture": ("Salon owners in nurture", "o.kind = 'seller' AND o.status = 'holding'"),
    "custom": ("Choose with filters", None),
}
# Approximate Meta price per delivered template message in India (₹). Meta bills it; this is only for the estimate.
PRICE_INR = {"marketing": 0.88, "service": 0.13}
CHUNK = 100                  # recipients per step (progress is saved after each step)
STALE_MIN = 5                # a 'sending' batch with no progress for this long is resumed by the 10-minute job


SYSTEM_ONLY_TEMPLATES = {"optout_confirm"}


def batch_allowed(t) -> bool:
    """Batches send the same values to everyone, so personal links (forms, teasers) can never go in a batch."""
    return bool(t) and t["key"] not in SYSTEM_ONLY_TEMPLATES and "link" not in messaging.placeholders(t["body"])


def _audience_where(audience: str, filters: dict | None) -> tuple[str, list]:
    if audience != "custom":
        return AUDIENCES[audience][1], []
    f = filters or {}
    w, p = ["1 = 1"], []
    kinds = [k for k in (f.get("kinds") or ([f["kind"]] if f.get("kind") else [])) if k]
    if kinds:
        opp_kinds = [k for k in kinds if k in ("seller", "buyer")]
        if not opp_kinds:
            return "1 = 0", []                 # only academy / job inquiries chosen
        w.append("o.kind IN (" + ",".join("?" * len(opp_kinds)) + ")")
        p += opp_kinds
    statuses = [s for s in (f.get("statuses") or []) if s in ("active", "holding", "closed")]
    st = f.get("status") or "open"
    if statuses:
        w.append("o.status IN (" + ",".join("?" * len(statuses)) + ")")
        p += statuses
    elif st == "open":
        w.append("o.status <> 'closed'")
    elif st in ("active", "holding", "closed"):
        w.append("o.status = ?")
        p.append(st)
    stages = [s for s in (f.get("stages") or []) if s]
    plain = [s for s in stages if ":" not in s]
    pairs = [s.split(":", 1) for s in stages if ":" in s and s.split(":", 1)[0] in ("seller", "buyer")]
    if plain or pairs:
        parts = []
        if plain:
            parts.append("o.stage IN (" + ",".join("?" * len(plain)) + ")")
            p += plain
        for kind, stage in pairs:
            parts.append("(o.kind = ? AND o.stage = ?)")
            p += [kind, stage]
        w.append("(" + " OR ".join(parts) + ")")
    if (f.get("city") or "").strip():
        w.append("LOWER(c.city) = LOWER(?)")
        p.append(f["city"].strip())
    if (f.get("locality") or "").strip():
        w.append("LOWER(c.locality) LIKE LOWER(?)")
        p.append("%" + f["locality"].strip() + "%")
    if (f.get("source") or "").strip():
        w.append("o.source = ?")
        p.append(f["source"].strip())
    if str(f.get("owner_id") or "").isdigit():
        w.append("o.primary_owner_id = ?")
        p.append(int(f["owner_id"]))
    if f.get("temperature") in ("hot", "warm", "normal", "cold"):
        w.append("o.lead_temperature = ?")
        p.append(f["temperature"])
    if str(f.get("idle_days") or "").isdigit() and int(f["idle_days"]) > 0:
        w.append("(o.last_contact_at IS NULL OR o.last_contact_at < ?)")
        p.append(to_iso(now_utc() - timedelta(days=int(f["idle_days"]))))
    return " AND ".join(w), p


def audience_count(db, audience: str, filters: dict | None = None) -> int:
    from . import broadcast as BC
    where, params = _audience_where(audience, filters)
    n = db.scalar("SELECT COUNT(DISTINCT o.contact_id) FROM opportunities o JOIN contacts c ON c.id = o.contact_id "
                  "WHERE COALESCE(c.do_not_contact, 0) = 0 AND " + where, params) or 0
    return n + (BC.inquiry_count(db, filters or {}) if audience == "custom" else 0)


def create_batch(db, actor, name: str, template_key: str, audience: str, variables: dict,
                 filters: dict | None = None) -> int:
    if not user_can(db, actor, "crm.log_activity"):
        raise PermissionDenied("crm.log_activity")
    if audience not in AUDIENCES:
        raise ValidationError({"audience": "Choose who should receive it."})
    t = template(db, template_key)
    if t and not batch_allowed(t):
        raise ValidationError({"template": "This template carries a personal link or is system-only, so it can't go in a "
                                           "batch. Send it from each person's record instead."})
    if t and is_marketing(t) and utility_only(db):
        raise ValidationError({"template": "Meta charges this template as marketing, and TeamOS is set to send utility "
                                           "messages only (WhatsApp → Settings)."})
    probs = [p for p in template_problems(t, {**variables, "name": "x", "sender": "x", "phone": "x"},
                                          messaging.whatsapp_status(_config())["live"])]
    if probs:
        raise ValidationError({"template": "; ".join(probs)})
    if not (name or "").strip():
        raise ValidationError({"name": "Name the batch."})
    where, params = _audience_where(audience, filters)
    now = now_iso()
    with db:
        bid = db.insert("batches", {"name": name.strip()[:120], "template_key": template_key,
                                    "audience": json.dumps({"key": audience, "variables": variables,
                                                            "filters": filters or {}}), "status": "draft",
                                    "created_by": actor["id"], "created_at": now, "updated_at": now})
        # one statement, however many people (10,000+ is fine)
        db.execute("INSERT INTO batch_recipients (batch_id, contact_id, opportunity_id) SELECT ?, o.contact_id, MIN(o.id) "
                   "FROM opportunities o JOIN contacts c ON c.id = o.contact_id WHERE COALESCE(c.do_not_contact, 0) = 0 "
                   "AND " + where + " GROUP BY o.contact_id", (bid, *params))
        if audience == "custom":
            from . import broadcast as BC
            BC.add_inquiry_recipients(db, bid, filters or {}, actor)          # academy / job seekers
        n = db.scalar("SELECT COUNT(*) FROM batch_recipients WHERE batch_id = ?", (bid,))
        if not n:
            raise ValidationError({"audience": "Nobody matches these filters."})
        audit.record(db, actor["id"], "batch.created", "batch", bid,
                     {"audience": audience, "template": template_key, "filters": filters or {}, "people": n})
    return bid


def _consent_sql(purpose: str) -> str:
    return ("(SELECT cc.granted FROM contact_consents cc WHERE cc.contact_id = r.contact_id AND cc.purpose = '"
            + purpose + "' ORDER BY cc.captured_at DESC, cc.id DESC LIMIT 1)")


def used_today(db) -> int:
    """People who got a business-started (template) message in the last 24 hours — what Meta's daily limit counts."""
    return db.scalar("SELECT COUNT(DISTINCT conversation_id) FROM messages WHERE direction = 'out' AND kind = 'template' "
                     "AND created_at >= ? AND status NOT IN ('failed','suppressed')",
                     (to_iso(now_utc() - timedelta(hours=24)),)) or 0


def batch_summary(db, batch_id: int) -> dict:
    """Counts for the batch page, computed in the database (fast for 10,000 people)."""
    b = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    t = template(db, b["template_key"])
    purpose = "marketing" if t and (t["category"] == "marketing" or t.get("meta_category") == "MARKETING") \
        else "service_contact"
    by = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) AS n FROM batch_recipients WHERE batch_id = ? "
                                              "GROUP BY status", (batch_id,))}
    pending = by.get("pending", 0)
    ok = db.scalar("SELECT COUNT(*) FROM batch_recipients r JOIN contacts c ON c.id = r.contact_id WHERE r.batch_id = ? "
                   "AND r.status = 'pending' AND COALESCE(c.do_not_contact, 0) = 0 AND c.phone_normalized IS NOT NULL "
                   "AND " + _consent_sql(purpose) + " = 1", (batch_id,)) or 0
    msgs = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) AS n FROM messages WHERE batch_id = ? "
                                                "GROUP BY status", (batch_id,))}
    replied = db.scalar("SELECT COUNT(DISTINCT m.conversation_id) FROM messages m WHERE m.batch_id = ? AND EXISTS ("
                        "SELECT 1 FROM messages i WHERE i.conversation_id = m.conversation_id AND i.direction = 'in' "
                        "AND i.created_at >= m.created_at)", (batch_id,)) or 0
    cap = messaging.daily_cap(db)
    used = used_today(db)
    room = None if cap is None else max(cap - used, 0)
    counts = json.loads(b["counts"]) if b["counts"] else {}
    total = sum(by.values())
    out_n = sum(msgs.values())
    return {"total": total, "pending": pending, "eligible_now": ok, "no_consent": pending - ok,
            "purpose": "marketing" if purpose == "marketing" else "contact", "sent": by.get("sent", 0),
            "suppressed": by.get("suppressed", 0), "failed": by.get("failed", 0),
            "delivered": msgs.get("delivered", 0) + msgs.get("read", 0), "read": msgs.get("read", 0),
            "msg_failed": msgs.get("failed", 0), "replied": replied,
            "cost": round(ok * PRICE_INR["marketing" if purpose == "marketing" or (t and t.get("meta_category") ==
                                                                                 "MARKETING") else "service"]),
            "cap": cap, "used_today": used, "room_today": room,
            "days": 1 if not cap or not ok else -(-max(ok - (room or 0), 0) // cap) + (1 if room else 0),
            "state": counts.get("state"), "why": counts.get("why"),
            "progress": round(100 * (total - pending) / total) if total else 0,
            "delivery_rate": round(100 * (msgs.get("delivered", 0) + msgs.get("read", 0)) / out_n) if out_n else None,
            "reply_rate": round(100 * replied / out_n) if out_n else None}


def batch_preview(db, batch_id: int, limit: int = 100) -> list[dict]:
    """The first people in the batch, each checked exactly as at sending time."""
    b = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    t = template(db, b["template_key"])
    rows = db.all("SELECT r.*, c.full_name, c.phone_normalized FROM batch_recipients r JOIN contacts c ON c.id = r.contact_id "
                  "WHERE batch_id = ? ORDER BY CASE r.status WHEN 'pending' THEN 1 ELSE 0 END, c.full_name LIMIT ?",
                  (batch_id, limit))
    cat = "marketing" if t["category"] == "marketing" or t.get("meta_category") == "MARKETING" else t["category"]
    for r in rows:
        if r["status"] == "pending":
            blocks, _ = check_send(db, None, r["contact_id"], cat)
            r["eligible"], r["why"] = not blocks, "; ".join(blocks)
        else:
            r["eligible"], r["why"] = False, r["reason"] or r["status"]
    return rows


def approve_batch(db, actor, batch_id: int) -> None:
    """Bulk outreach needs a reviewer (team lead / admin); the creator cannot approve their own batch. A marketing
    batch (Meta charges for every message) needs an admin."""
    if not user_can(db, actor, "crm.assign"):
        raise PermissionDenied("crm.assign")
    b = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    if not b or b["status"] != "draft":
        raise ValidationError("Only a draft batch can be approved.")
    if is_marketing(template(db, b.get("template_key"))) and not user_can(db, actor, "settings.manage"):
        raise ValidationError("This is a marketing message (Meta charges for it): only an admin can approve it.")
    if b["created_by"] == actor["id"] and not user_can(db, actor, "settings.manage"):
        raise ValidationError("Someone other than the creator must approve a batch.")
    from . import broadcast as BC
    stop = BC.blockers(db, batch_id)
    if stop:
        raise ValidationError("Not approved — " + " · ".join(stop))
    with db:
        db.update("batches", batch_id, {"status": "approved", "approved_by": actor["id"], "approved_at": now_iso(),
                                        "updated_at": now_iso()})
        audit.record(db, actor["id"], "batch.approved", "batch", batch_id, {})


def _save_counts(db, batch_id, counts):
    db.update("batches", batch_id, {"counts": json.dumps(counts), "updated_at": now_iso()})


def send_batch(db, actor, batch_id: int) -> dict:
    """Start sending an approved batch. Large batches go out in the background, in steps of 100, keeping to Meta's
    daily limit; whatever is left continues by itself (the 10-minute job), so 10,000 people need no babysitting.
    UAT-45: every recipient is re-checked at the moment of sending; anyone who opted out since approval is skipped."""
    if not user_can(db, actor, "crm.assign"):
        raise PermissionDenied("crm.assign")
    b = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    if not b or b["status"] != "approved":
        raise ValidationError("Only an approved batch can be sent.")
    from . import automations as A
    held = A.bulk_send_blockers(db, _config())
    if held:
        raise ValidationError(" ".join(held))
    from . import broadcast as BC
    stop = BC.blockers(db, batch_id)
    if stop:
        raise ValidationError("Not sent — " + " · ".join(stop))
    counts = {"sent": 0, "suppressed": 0, "failed": 0, **(json.loads(b["counts"]) if b["counts"] else {}),
              "state": "sending", "by": actor["id"], "why": None}
    with db:
        _save_counts(db, batch_id, counts)
        audit.record(db, actor["id"], "batch.started", "batch", batch_id, {})
    app = current_app._get_current_object() if has_app_context() else None
    if app is not None and not app.config.get("TESTING"):
        from .. import background
        background.run(app, f"batch:{batch_id}", lambda bdb: run_batch(bdb, batch_id))
        return counts
    return run_batch(db, batch_id)


def run_batch(db, batch_id: int, budget: int | None = None) -> dict:
    """Send pending recipients until done, paused, quiet hours, or Meta's daily limit; progress saved every step."""
    from . import automations as A
    from . import wa_auto as W
    b = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    counts = {"sent": 0, "suppressed": 0, "failed": 0, **(json.loads(b["counts"]) if b["counts"] else {})}
    actor = db.one("SELECT * FROM users WHERE id = ?", (counts.get("by") or b["approved_by"] or b["created_by"],))
    variables = json.loads(b["audience"]).get("variables", {})
    cap = messaging.daily_cap(db)
    done = 0
    while True:
        b = db.one("SELECT status FROM batches WHERE id = ?", (batch_id,))
        if b["status"] != "approved":          # cancelled meanwhile
            return counts
        held = A.bulk_send_blockers(db, _config())
        room = None if cap is None else cap - used_today(db)
        if held or (room is not None and room <= 0):
            counts.update(state="waiting", why=held[0] if held else
                          f"Meta's daily limit for this number ({cap:,} people a day) is reached — the rest goes out "
                          "automatically as the limit frees up.")
            _save_counts(db, batch_id, counts)
            return counts
        size = min(CHUNK, room or CHUNK, (budget - done) if budget else CHUNK)
        chunk = db.all("SELECT r.*, c.full_name, o.primary_owner_id FROM batch_recipients r JOIN contacts c ON "
                       "c.id = r.contact_id LEFT JOIN opportunities o ON o.id = r.opportunity_id WHERE r.batch_id = ? "
                       "AND r.status = 'pending' ORDER BY r.id LIMIT ?", (batch_id, size))
        if not chunk:
            break
        for r in chunk:
            owner = db.one("SELECT id, full_name FROM users WHERE id = ? AND is_active = 1", (r["primary_owner_id"],)) \
                if r["primary_owner_id"] else None
            who = owner or actor
            try:
                own = json.loads(r["variables"]) if r.get("variables") else {}
                own = {k: v for k, v in own.items() if str(v or "").strip()}
                m = send(db, actor, contact_id=r["contact_id"], opportunity_id=r["opportunity_id"],
                         template_key=b_key(db, batch_id), variables={
                             **variables, "name": (r["full_name"] or "there").split()[0], **own,
                             "sender": who["full_name"].split()[0],
                             "phone": W.direct_number(db, who["id"]) or "+91 86868 78090"},
                         batch_id=batch_id, system=True)
                st = "failed" if m["status"] == "failed" else "sent"
                db.update("batch_recipients", r["id"], {"status": st, "message_id": m["id"]})
                counts[st] += 1
            except ValidationError as e:
                db.update("batch_recipients", r["id"], {"status": "suppressed",
                                                        "reason": " ".join(str(v) for v in e.errors.values())[:300]})
                counts["suppressed"] += 1
            done += 1
        counts.update(state="sending", why=None)
        _save_counts(db, batch_id, counts)
        if budget and done >= budget:
            return counts
    counts["suppressed"] += db.scalar("SELECT COUNT(*) FROM batch_recipients WHERE batch_id = ? AND status = 'suppressed' "
                                      "AND reason = 'opted out'", (batch_id,))
    counts.update(state="done", why=None)
    with db:
        db.update("batches", batch_id, {"status": "sent", "sent_at": now_iso(), "counts": json.dumps(counts),
                                        "updated_at": now_iso()})
        audit.record(db, actor["id"] if actor else None, "batch.sent", "batch", batch_id, counts)
    return counts


def b_key(db, batch_id: int) -> str:
    return db.scalar("SELECT template_key FROM batches WHERE id = ?", (batch_id,))


def resume_batches(db) -> str:
    """Every 10 minutes: carry on with batches still sending or waiting (after a restart, quiet hours or the daily
    limit). A batch making progress right now is left alone."""
    stale = to_iso(now_utc() - timedelta(minutes=STALE_MIN))
    done = []
    for b in db.all("SELECT id, counts, updated_at FROM batches WHERE status = 'approved' AND counts IS NOT NULL"):
        c = json.loads(b["counts"] or "{}")
        if c.get("state") == "waiting" or (c.get("state") == "sending" and (b["updated_at"] or "") < stale):
            r = run_batch(db, b["id"], budget=3000)
            done.append(f"#{b['id']} {r.get('state')} ({r.get('sent', 0)} sent)")
    return "; ".join(done) or "nothing to resume"


# -- marketing messages wait for an admin -----------------------------------------------------------------------
APPROVAL_DAYS = 3        # a marketing message nobody approved in this time is dropped (it would be stale)


UTILITY_ONLY_KEY = "utility_only"


def utility_only(db) -> bool:
    """Never send a template Meta bills as MARKETING (₹0.86) — only utility (₹0.115) or free replies. ON unless an
    admin has switched it off (WhatsApp → Settings → Message costs): the founder's rule, 14 Dec 2026."""
    v = db.scalar("SELECT enabled FROM automation_settings WHERE key = ?", (UTILITY_ONLY_KEY,))
    return v is None or v == 1


def set_utility_only(db, actor, on: bool) -> None:
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    now = now_iso()
    if db.scalar("SELECT 1 FROM automation_settings WHERE key = ?", (UTILITY_ONLY_KEY,)):
        db.execute("UPDATE automation_settings SET enabled = ?, updated_by = ?, updated_at = ? WHERE key = ?",
                   (1 if on else 0, actor["id"], now, UTILITY_ONLY_KEY))
    else:
        db.insert("automation_settings", {"key": UTILITY_ONLY_KEY, "enabled": 1 if on else 0, "updated_by": actor["id"],
                                          "updated_at": now, "note": "Only utility WhatsApp templates"})
    audit.record(db, actor["id"], "settings.utility_only", "settings", None, {"on": bool(on)})


def is_marketing(t: dict | None) -> bool:
    """Meta bills / limits it as marketing (its category from Meta, else ours)."""
    if not t:
        return False
    return (t.get("meta_category") or "").upper() == "MARKETING" or t.get("category") == "marketing"


def hold_for_approval(db, actor, contact_id, opportunity_id, template_key, variables, preview, why=None) -> bool:
    """Queue a marketing message for an admin. False when the same one is already waiting."""
    if db.scalar("SELECT id FROM message_approvals WHERE contact_id = ? AND template_key = ? AND (status = 'pending' "
                 "OR (status IN ('rejected', 'expired') AND created_at >= ?))",
                 (contact_id, template_key, to_iso(now_utc() - timedelta(days=7)))):
        return False             # already waiting, or an admin said no recently: the automatic trigger does not re-ask
    db.insert("message_approvals", {"contact_id": contact_id, "opportunity_id": opportunity_id,
                                    "template_key": template_key, "variables": json.dumps(variables or {}),
                                    "preview": (preview or "")[:2000], "requested_by": actor["id"] if actor else None,
                                    "sender_id": actor["id"] if actor else None,
                                    "why": why or (f"Sent by {actor['full_name']}" if actor else "automatic"),
                                    "status": "pending", "created_at": now_iso()})
    since = to_iso(now_utc() - timedelta(hours=3))
    n = db.scalar("SELECT COUNT(*) FROM message_approvals WHERE status = 'pending'")
    for u in db.all("SELECT id FROM users WHERE role = 'super_admin' AND is_active = 1"):
        if not db.scalar("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND link = '/inbox/approvals' AND "
                         "created_at >= ?", (u["id"], since)):
            T.notify(db, u["id"], "system", f"{n} marketing WhatsApp message(s) waiting for your approval",
                     "/inbox/approvals")
    return True


def approvals(db, status: str = "pending") -> list[dict]:
    db.execute("UPDATE message_approvals SET status = 'expired' WHERE status = 'pending' AND created_at < ?",
               (to_iso(now_utc() - timedelta(days=APPROVAL_DAYS)),))
    return db.all("SELECT a.*, c.full_name AS contact_name, c.phone_normalized, t.name AS template_name, "
                  "u.full_name AS sender_name, d.full_name AS decided_name FROM message_approvals a JOIN contacts c ON "
                  "c.id = a.contact_id LEFT JOIN message_templates t ON t.key = a.template_key LEFT JOIN users u ON "
                  "u.id = a.sender_id LEFT JOIN users d ON d.id = a.decided_by WHERE a.status = ? ORDER BY a.id DESC "
                  "LIMIT 300" if status == "pending" else
                  "SELECT a.*, c.full_name AS contact_name, c.phone_normalized, t.name AS template_name, "
                  "u.full_name AS sender_name, d.full_name AS decided_name FROM message_approvals a JOIN contacts c ON "
                  "c.id = a.contact_id LEFT JOIN message_templates t ON t.key = a.template_key LEFT JOIN users u ON "
                  "u.id = a.sender_id LEFT JOIN users d ON d.id = a.decided_by WHERE a.status <> 'pending' ORDER BY "
                  "a.decided_at DESC, a.id DESC LIMIT 100", (status,) if status == "pending" else ())


def decide_approvals(db, actor, ids: list[int], approve: bool) -> dict:
    """Send (approve) or drop (reject) waiting marketing messages. Admins only."""
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    out = {"sent": 0, "failed": 0, "rejected": 0}
    for aid in ids:
        a = db.one("SELECT * FROM message_approvals WHERE id = ? AND status = 'pending'", (aid,))
        if not a:
            continue
        upd = {"decided_by": actor["id"], "decided_at": now_iso()}
        if not approve:
            db.update("message_approvals", aid, {**upd, "status": "rejected"})
            out["rejected"] += 1
            continue
        sender = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (a["sender_id"],)) if a["sender_id"] \
            else None
        try:
            m = send(db, sender or actor, contact_id=a["contact_id"], opportunity_id=a["opportunity_id"],
                     template_key=a["template_key"], variables=json.loads(a["variables"] or "{}"), system=True,
                     approved=True)
            db.update("message_approvals", aid, {**upd, "status": "sent" if m["status"] != "failed" else "failed",
                                                 "message_id": m["id"], "error": m.get("error")})
            out["sent" if m["status"] != "failed" else "failed"] += 1
        except (ValidationError, PermissionDenied) as e:
            msg = " ".join(str(x) for x in e.errors.values()) if isinstance(getattr(e, "errors", None), dict) \
                else str(e)
            db.update("message_approvals", aid, {**upd, "status": "failed", "error": msg[:300]})
            out["failed"] += 1
    audit.record(db, actor["id"], "message.approvals", "message_approval", None, {"ids": ids, "approve": approve,
                                                                                  **out})
    return out
