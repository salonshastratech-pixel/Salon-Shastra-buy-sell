"""Feature switches for new screens (PRD v2 — Wylto-style revamp). Every switch starts OFF.

Stored in the existing automation_settings table under "feature:<name>" (no new table). A missing row means off,
so a fresh database and the live system keep today's screens until an admin switches the new one on.
"""
from __future__ import annotations

from .. import audit
from ..permissions import user_can
from ..timeutil import now_iso
from .errors import PermissionDenied, ValidationError

FEATURES = {
    "inbox_workspace_v2": ("New inbox: chat + lead card side by side",
                           "Chats, the open chat and the person's record in one screen: log the call, set hot / warm / "
                           "cold, sort new leads and see tasks without leaving the chat. Filters: All, Mine, Unread, "
                           "Waiting, Due today, Resolved."),
    "nav_six_pillars": ("New menu: 6 groups instead of 11",
                        "Inbox · Leads · Deals · Broadcasts · Automations · Reports & settings. Every page is still "
                        "there, only grouped differently. Old links keep working."),
    "lead_buckets_tags": ("Simple buckets and tags on every lead",
                          "One ladder for all lead types — New → Warm → Hot → Converted / Lost (worked out from the "
                          "existing stages) — plus tags you add in one tap from the chat. Leads → Overview shows "
                          "the counts; the inbox can filter chats by tag."),
}


def _key(name: str) -> str:
    return "feature:" + name


def is_on(db, name: str) -> bool:
    r = db.one("SELECT enabled FROM automation_settings WHERE key = ?", (_key(name),))
    return bool(r and r["enabled"])


def all_states(db) -> list[dict]:
    return [{"name": n, "label": lab, "what": what, "on": is_on(db, n)} for n, (lab, what) in FEATURES.items()]


def set_on(db, actor: dict, name: str, on: bool) -> None:
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    if name not in FEATURES:
        raise ValidationError("Unknown switch.")
    now = now_iso()
    with db:
        if db.one("SELECT 1 FROM automation_settings WHERE key = ?", (_key(name),)):
            db.execute("UPDATE automation_settings SET enabled = ?, updated_by = ?, updated_at = ? WHERE key = ?",
                       (1 if on else 0, actor["id"], now, _key(name)))
        else:
            db.execute("INSERT INTO automation_settings (key, enabled, note, updated_by, updated_at) "
                       "VALUES (?, ?, NULL, ?, ?)", (_key(name), 1 if on else 0, actor["id"], now))
        audit.record(db, actor["id"], "feature." + ("on" if on else "off"), None, None, {"feature": name})
