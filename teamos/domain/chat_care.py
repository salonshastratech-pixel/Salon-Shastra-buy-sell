"""Small things that keep chats in good hands.

1. The bot steps aside: when a team member replies in a chat (text or template), the automatic replies and follow-ups
   pause for that chat (24 hours by default, setting "wa_bot_pause_hours"), so the bot never talks over a person.
   The chat shows it, with a button to switch the bot back on.
2. Waiting for a reply: a customer who wrote last and got no answer for 15 minutes (in working hours) goes to the top
   of the chat list with a badge, and the chat's owner gets one alert per wait.
3. The 24-hour window: how long free replies are still possible before only a paid template can be sent."""
from __future__ import annotations

from datetime import datetime, timedelta

from ..timeutil import fmt_ist, now_iso, now_utc, to_iso

PAUSE_HOURS = 24
WAIT_MINUTES = 15
WINDOW_HOURS = 24


def _parse(iso: str | None) -> datetime | None:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")) if iso else None


def pause_hours(db) -> int:
    raw = db.scalar("SELECT note FROM automation_settings WHERE key = 'wa_bot_pause_hours'")
    return int(raw) if raw and str(raw).isdigit() else PAUSE_HOURS


def pause_bot(db, conv_id: int, user_id: int | None) -> None:
    """A person replied in this chat: the bot waits."""
    until = to_iso(now_utc() + timedelta(hours=pause_hours(db)))
    db.execute("UPDATE conversations SET bot_paused_until = ?, bot_paused_by = ? WHERE id = ?",
               (until, user_id, conv_id))


def resume_bot(db, conv_id: int) -> None:
    db.execute("UPDATE conversations SET bot_paused_until = NULL, bot_paused_by = NULL WHERE id = ?", (conv_id,))


def bot_paused(conv: dict) -> bool:
    return bool(conv.get("bot_paused_until") and conv["bot_paused_until"] > now_iso())


def waiting_minutes(conv: dict) -> int | None:
    """Minutes the customer has been waiting for an answer (they wrote last, within the 24-hour window)."""
    inb, out = conv.get("last_inbound_at"), conv.get("last_outbound_at")
    if not inb or (out and out >= inb):
        return None
    t = _parse(inb)
    mins = int((now_utc() - t).total_seconds() // 60)
    return mins if 0 <= mins < WINDOW_HOURS * 60 else None


def window_left(conv: dict) -> timedelta | None:
    """Time left for free replies (None once the 24-hour window has closed)."""
    t = _parse(conv.get("last_inbound_at"))
    if not t:
        return None
    left = t + timedelta(hours=WINDOW_HOURS) - now_utc()
    return left if left.total_seconds() > 0 else None


def label_left(left: timedelta | None) -> str:
    if not left:
        return ""
    mins = int(left.total_seconds() // 60)
    return f"{mins // 60}h {mins % 60:02d}m" if mins >= 60 else f"{mins}m"


def label_wait(mins: int | None) -> str:
    if mins is None:
        return ""
    return f"{mins // 60}h {mins % 60:02d}m" if mins >= 60 else f"{mins}m"


def decorate(conv: dict) -> dict:
    """Adds what the chat list / chat header show."""
    w = waiting_minutes(conv)
    conv["waiting_min"] = w
    conv["waiting_label"] = label_wait(w) if w is not None and w >= WAIT_MINUTES else ""
    left = window_left(conv)
    conv["window_label"] = label_left(left)
    conv["window_low"] = bool(left and left < timedelta(hours=3))
    conv["bot_paused"] = bot_paused(conv)
    conv["bot_paused_label"] = fmt_ist(conv["bot_paused_until"], "%a %d %b, %I:%M %p") if conv["bot_paused"] else ""
    return conv


def waiting_sweep(db) -> str:
    """Every 15 minutes in working hours: one alert to the owner per chat left waiting for 15 minutes or more."""
    from . import tasks as T
    from .wa_flows import after_hours
    if after_hours():
        return "after hours"
    now = now_utc()
    rows = db.all("SELECT v.*, c.full_name AS contact_name FROM conversations v LEFT JOIN contacts c ON c.id = "
                  "v.contact_id WHERE v.status = 'open' AND v.last_inbound_at IS NOT NULL AND v.last_inbound_at < ? AND "
                  "v.last_inbound_at >= ? AND (v.last_outbound_at IS NULL OR v.last_outbound_at < v.last_inbound_at) "
                  "AND (v.waiting_alerted_at IS NULL OR v.waiting_alerted_at < v.last_inbound_at)",
                  (to_iso(now - timedelta(minutes=WAIT_MINUTES)), to_iso(now - timedelta(hours=WINDOW_HOURS))))
    admin = db.scalar("SELECT id FROM users WHERE role = 'super_admin' AND is_active = 1 ORDER BY id LIMIT 1")
    sent = 0
    for v in rows:
        who = v.get("assigned_to") or admin
        mins = waiting_minutes(v) or WAIT_MINUTES
        T.notify(db, who, "waiting_reply", f"⏱ {v.get('contact_name') or v['phone']} is waiting {label_wait(mins)} "
                 "for a reply on WhatsApp", f"/inbox/{v['id']}")
        db.execute("UPDATE conversations SET waiting_alerted_at = ? WHERE id = ?", (now_iso(), v["id"]))
        sent += 1
    return f"{sent} waiting chats flagged"
