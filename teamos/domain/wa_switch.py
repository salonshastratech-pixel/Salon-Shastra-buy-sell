"""One-click Stop / Start for all outgoing WhatsApp (admin). Stored in automation_settings under "whatsapp_stopped"
(enabled = 1 means STOPPED; a missing row means running).

While stopped nothing leaves through the WhatsApp API: team replies and templates are refused with a clear message,
bulk batches wait (and continue by themselves after Start), and the auto-replies / bot are recorded as "Not sent".
Incoming messages still arrive (the webhook is not touched), so no customer message is lost.
"""
from __future__ import annotations

from .. import audit
from ..permissions import user_can
from ..timeutil import now_iso
from .errors import PermissionDenied

KEY = "whatsapp_stopped"
REASON = "WhatsApp sending is stopped by an admin (WhatsApp → Start sending)"


def state(db) -> dict:
    r = db.one("SELECT a.enabled, a.note, a.updated_at, u.full_name AS who FROM automation_settings a LEFT JOIN users u "
               "ON u.id = a.updated_by WHERE a.key = ?", (KEY,))
    return {"stopped": bool(r and r["enabled"]), "note": r["note"] if r else None, "at": r["updated_at"] if r else None,
            "who": r["who"] if r else None}


def is_stopped(db) -> bool:
    return state(db)["stopped"]


def set_stopped(db, actor: dict, stopped: bool, note: str | None = None) -> None:
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    note = (note or "").strip()[:200] or None
    now = now_iso()
    with db:
        if db.one("SELECT 1 FROM automation_settings WHERE key = ?", (KEY,)):
            db.execute("UPDATE automation_settings SET enabled = ?, note = ?, updated_by = ?, updated_at = ? WHERE key = ?",
                       (1 if stopped else 0, note, actor["id"], now, KEY))
        else:
            db.execute("INSERT INTO automation_settings (key, enabled, note, updated_by, updated_at) VALUES (?, ?, ?, ?, ?)",
                       (KEY, 1 if stopped else 0, note, actor["id"], now))
        audit.record(db, actor["id"], "whatsapp.stopped" if stopped else "whatsapp.started", None, None, {"note": note})


def stopped_now() -> bool:
    """For the provider: is sending stopped? (Inside a request / job with an app context; never breaks a send path
    with its own error — if the setting cannot be read, sending is allowed as before.)"""
    try:
        from flask import has_app_context
        if not has_app_context():
            return False
        from ..db import get_db
        return is_stopped(get_db())
    except Exception:  # noqa: BLE001
        return False
