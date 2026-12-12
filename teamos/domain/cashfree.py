"""Cashfree payment → seminar seat confirmed, with no manual check.

Cashfree calls /webhooks/cashfree when someone pays on the payment form. The call is signed: base64(HMAC-SHA256(
timestamp + raw body, CASHFREE_SECRET_KEY)). Until that secret is set (a Cloudflare secret the admin adds) the
webhook refuses everything, and the old "say PAID → we check" flow carries on.

On a paid order: the payer's number → their Academy learner (created if new) → a seat in the next seminar session,
the payment recorded (once per order), the "check the payment in Cashfree" task closed, and — inside their free
24-hour WhatsApp window — a confirmation with the group link."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from datetime import timedelta

from flask import current_app

from ..timeutil import now_iso, now_utc, to_iso
from . import tasks as T
from .common import normalize_indian_mobile

PAID = {"PAID", "SUCCESS"}


def secret() -> str:
    return (current_app.config.get("CASHFREE_SECRET_KEY") or os.environ.get("CASHFREE_SECRET_KEY") or "").strip()


def verify(raw: bytes, timestamp: str | None, signature: str | None) -> bool:
    key = secret()
    if not key or not timestamp or not signature:
        return False
    mac = hmac.new(key.encode(), timestamp.encode() + raw, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(mac).decode(), signature.strip())


def _find(d, *keys):
    """The first value for any of `keys` anywhere in the payload (Cashfree's form and gateway webhooks nest
    differently)."""
    if isinstance(d, dict):
        for k in keys:
            if d.get(k) not in (None, ""):
                return d[k]
        for v in d.values():
            got = _find(v, *keys)
            if got not in (None, ""):
                return got
    elif isinstance(d, list):
        for v in d:
            got = _find(v, *keys)
            if got not in (None, ""):
                return got
    return None


def parse(payload: dict) -> dict:
    status = str(_find(payload, "order_status", "payment_status") or "").upper()
    amount = _find(payload, "order_amount", "payment_amount", "amount")
    return {"paid": status in PAID, "status": status,
            "order_id": str(_find(payload, "order_id", "cf_order_id") or ""),
            "phone": str(_find(payload, "customer_phone", "phone") or ""),
            "name": str(_find(payload, "customer_name", "name") or "").strip(),
            "amount": int(float(amount)) if amount not in (None, "") else 0,
            "form": str(_find(payload, "form_id", "form_url") or "")}


def on_payment(db, payload: dict) -> str:
    from . import academy as AC
    from . import inbox as I
    from . import wa_flows as WF
    p = parse(payload)
    if not p["paid"]:
        return f"ignored ({p['status'] or 'no status'})"
    ref = f"cashfree:{p['order_id']}" if p["order_id"] else None
    if ref and db.scalar("SELECT id FROM academy_payments WHERE reference = ?", (ref,)):
        return "already recorded"
    digits = "".join(ch for ch in p["phone"] if ch.isdigit())
    phone, _err = normalize_indian_mobile(digits[-10:] if len(digits) >= 10 else "")
    if not phone:
        admin = db.scalar("SELECT id FROM users WHERE role = 'super_admin' AND is_active = 1 ORDER BY id LIMIT 1")
        T.notify(db, admin, "hot_lead", f"💰 Cashfree payment ₹{p['amount']} (order {p['order_id']}) with no usable "
                 "phone number — match it by hand", "/academy/")
        return "no phone"
    conv = db.one("SELECT * FROM conversations WHERE phone = ?", (phone,))
    if conv:
        lid = AC.seminar_lead(db, conv, p["name"] or None)
    else:
        lid, _new = AC.create_lead(db, None, {"full_name": p["name"] or "Seminar payer", "phone": phone,
                                              "course_id": AC.ensure_seminar(db), "no_task": True},
                                   source="cashfree")
    eid, b = AC.seminar_self_paid(db, lid)
    now = now_iso()
    with db:
        db.insert("academy_payments", {"lead_id": lid, "enrolment_id": eid, "kind": "registration",
                                       "amount": p["amount"], "paid_on": now[:10], "mode": "cashfree",
                                       "reference": ref, "note": "Paid on the Cashfree form — confirmed automatically",
                                       "created_at": now})
        T.add_activity(db, None, AC.ENTITY, lid, "system", f"💰 Paid ₹{p['amount']} on Cashfree (order "
                       f"{p['order_id'] or '—'}) — seat confirmed automatically")
        for t in db.all("SELECT id FROM tasks WHERE entity_type = ? AND entity_id = ? AND status = 'open' AND title "
                        "LIKE '%check the payment in Cashfree%'", (AC.ENTITY, lid)):
            db.execute("UPDATE tasks SET status = 'done', outcome = 'Paid — confirmed by Cashfree', completed_at = ? "
                       "WHERE id = ?", (now, t["id"]))
    lead = db.one("SELECT * FROM academy_leads WHERE id = ?", (lid,))
    if lead and lead.get("counsellor_id"):
        T.notify(db, lead["counsellor_id"], "hot_lead", f"💰 {lead['full_name']} paid ₹{p['amount']} for the "
                 "seminar — seat confirmed", f"/academy/leads/{lid}")
    sent = ""
    window = to_iso(now_utc() - timedelta(hours=I.SERVICE_WINDOW_H))
    if conv and b and (conv.get("last_inbound_at") or "") >= window and not I.opted_out(db, conv.get("contact_id")):
        if not db.scalar("SELECT 1 FROM messages WHERE conversation_id = ? AND direction = 'out' AND body LIKE ?",
                         (conv["id"], "%payment received%")):
            body = (f"✅ Payment received — thank you{', ' + lead['full_name'].split(' ')[0] if lead else ''}! 🎉\n"
                    f"Your seat for the masterclass on *{AC.seminar_when(b)}* is confirmed.")
            if b.get("join_link"):
                body += f"\n\n👥 Join the masterclass WhatsApp group (class link and updates): {b['join_link']}"
            WF._text(db, conv, body, None)
            sent = ", confirmation sent"
            db.update("conversations", conv["id"], {"flow_step": None})
    return f"seat confirmed for lead {lid}{sent}"


def handle(db, raw: bytes, headers) -> tuple[int, str]:
    if not secret():
        return 503, "Cashfree auto-confirm is not set up (CASHFREE_SECRET_KEY missing)"
    if not verify(raw, headers.get("x-webhook-timestamp"), headers.get("x-webhook-signature")):
        return 401, "bad signature"
    try:
        payload = json.loads(raw.decode() or "{}")
    except ValueError:
        return 400, "not JSON"
    return 200, on_payment(db, payload)
