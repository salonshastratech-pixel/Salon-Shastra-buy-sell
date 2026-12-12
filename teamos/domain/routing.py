"""Who gets each new WhatsApp lead, by topic. Defaults: salon sales, staff for salons, help for salons and ChairPe go
to Shaheen; investors, the Academy (and seminars), jobs and anything else go to Harika. An admin can change each one
(WhatsApp → Auto-replies → Who gets new WhatsApp leads). Someone away / on leave → the usual picker takes over."""
from __future__ import annotations

from .. import audit
from ..permissions import user_can
from ..timeutil import now_iso
from .errors import PermissionDenied

TOPICS = [("seller", "Salon sales — selling / partners", "Shaheen"),
          ("hire", "Staff for salons (salons hiring)", "Shaheen"),
          ("salon_help", "Help for salons", "Shaheen"),
          ("chairpe", "ChairPe", "Shaheen"),
          ("buyer", "Investors / buyers", "Harika"),
          ("academy", "Academy courses & seminars", "Harika"),
          ("job", "Jobs (people looking for work)", "Harika"),
          ("other", "Anything else", "Harika")]
LABELS = {k: label for k, label, _d in TOPICS}
DEFAULT = {k: d for k, _l, d in TOPICS}


def _key(topic: str) -> str:
    return f"wa_route:{topic}"


def _available(db, uid) -> bool:
    from .availability import away_ids
    from .progress import is_away
    u = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (uid,)) if uid else None
    return bool(u) and not is_away(u) and uid not in away_ids(db)


def chosen(db, topic: str) -> int | None:
    """The person set for this topic (or the default by name), whether or not they are in today."""
    raw = db.scalar("SELECT note FROM automation_settings WHERE key = ?", (_key(topic),))
    if raw and str(raw).isdigit():
        return int(raw)
    name = DEFAULT.get(topic) or DEFAULT["other"]
    for u in db.all("SELECT id, full_name FROM users WHERE is_active = 1 ORDER BY id"):
        if (u["full_name"] or "").split()[0:1] == [name] or (u["full_name"] or "").lower() == name.lower():
            return u["id"]
    return None


def owner_for(db, topic: str) -> int | None:
    """Who takes a new lead on this topic now: the chosen person if they are in, else None (the caller's own picker)."""
    uid = chosen(db, topic)
    return uid if uid and _available(db, uid) else None


def table(db) -> list[dict]:
    return [{"topic": k, "label": label, "user_id": chosen(db, k)} for k, label, _d in TOPICS]


def save(db, actor, form) -> None:
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    with db:
        for k, _l, _d in TOPICS:
            v = (form.get(f"route_{k}") or "").strip()
            if not v.isdigit() or not db.scalar("SELECT id FROM users WHERE id = ? AND is_active = 1", (int(v),)):
                continue
            if db.scalar("SELECT key FROM automation_settings WHERE key = ?", (_key(k),)):
                db.execute("UPDATE automation_settings SET note = ?, updated_at = ? WHERE key = ?",
                           (v, now_iso(), _key(k)))
            else:
                db.insert("automation_settings", {"key": _key(k), "enabled": 1, "note": v, "updated_at": now_iso()})
        audit.record(db, actor["id"], "wa.routing_saved", "settings", None,
                     {k: form.get(f"route_{k}") for k, _l, _d in TOPICS})
