"""Team alerts that people actually read (free: in TeamOS and as phone notifications, never WhatsApp).

* A new lead: one clear alert — who, what they want, where from, "call within 10 minutes".
* Grouped: a burst of task assignments or overdue tasks becomes one alert with a count ("12 tasks are overdue"),
  not a long list that buries the new leads.
* Morning plan (9 am) and evening progress (7 pm) for each person; the admin also gets the team's evening summary."""
from __future__ import annotations

from datetime import datetime, timedelta

from ..timeutil import IST, ist_day_bounds, now_iso, now_utc, to_iso

# kind -> (minutes an unread alert keeps collecting, title for the group, link)
GROUPED = {"task_assigned": (60, "{n} new tasks for you — latest: {title}", "/tasks/"),
           "overdue": (6 * 60, "{n} tasks are overdue — latest: {title}", "/tasks/"),
           "stuck": (24 * 60, "{title}", None)}
MORNING, EVENING = (9, 11), (19, 21)        # IST hours in which the summaries go (once a day each)


def grouped(db, user_id: int, kind: str, title: str, link: str | None) -> bool:
    """Fold this alert into an unread one of the same kind. True when folded (no new alert, no new push)."""
    rule = GROUPED.get(kind)
    if not rule:
        return False
    minutes, fmt, glink = rule
    row = db.one("SELECT id, count, title FROM notifications WHERE user_id = ? AND kind = ? AND read_at IS NULL AND "
                 "created_at >= ? ORDER BY id DESC LIMIT 1",
                 (user_id, kind, to_iso(now_utc() - timedelta(minutes=minutes))))
    if not row:
        return False
    n = (row.get("count") or 1) + 1
    short = title          # the latest alert in full ("Admin assigned you: Visit the salon")
    db.execute("UPDATE notifications SET count = ?, title = ?, link = ?, created_at = ? WHERE id = ?",
               (n, fmt.format(n=n, title=short)[:300], glink or link, now_iso(), row["id"]))
    return True


def new_lead(db, owner_id: int | None, name: str, what: str, source: str, link: str, minutes: int = 10) -> None:
    """🆕 New lead for you — one alert per lead, with what they want."""
    from . import tasks as T
    if not owner_id:
        return
    T.notify(db, owner_id, "new_lead", f"🆕 New lead: {name} — {what} ({source}). Call within {minutes} min", link)


def _ids(db, sql: str, params) -> int:
    return db.scalar(sql, params) or 0


def day_numbers(db, uid: int) -> dict:
    """One person's day: calls, moves, tasks done, new leads, and what is due / overdue."""
    start, end = ist_day_bounds()
    now = now_iso()
    new = sum(_ids(db, sql, (uid, start)) for sql in (
        "SELECT COUNT(*) FROM opportunities WHERE primary_owner_id = ? AND created_at >= ?",
        "SELECT COUNT(*) FROM academy_leads WHERE counsellor_id = ? AND created_at >= ?",
        "SELECT COUNT(*) FROM staff_candidates WHERE recruiter_id = ? AND created_at >= ?",
        "SELECT COUNT(*) FROM service_requests WHERE owner_id = ? AND created_at >= ?"))
    return {
        "calls": _ids(db, "SELECT COUNT(*) FROM activities WHERE actor_id = ? AND kind = 'call' AND at >= ?", (uid, start)),
        "moved": _ids(db, "SELECT COUNT(*) FROM activities WHERE actor_id = ? AND kind = 'stage_change' AND at >= ?",
                      (uid, start)),
        "done": _ids(db, "SELECT COUNT(*) FROM task_events WHERE actor_id = ? AND event = 'completed' AND at >= ?",
                     (uid, start)),
        "new": new,
        "due_today": _ids(db, "SELECT COUNT(*) FROM tasks WHERE assignee_id = ? AND status = 'open' AND due_at >= ? AND "
                          "due_at < ?", (uid, now, end)),
        "overdue": _ids(db, "SELECT COUNT(*) FROM tasks WHERE assignee_id = ? AND status = 'open' AND due_at < ?",
                        (uid, now)),
    }


def _sent_today(db, uid: int, kind: str) -> bool:
    start, _e = ist_day_bounds()
    return bool(db.scalar("SELECT 1 FROM notifications WHERE user_id = ? AND kind = ? AND created_at >= ?",
                          (uid, kind, start)))


def summaries(db, at: datetime | None = None) -> str:
    """Hourly job: the morning plan and the evening progress, once a day each, to everyone working that day."""
    from . import tasks as T
    from .availability import away_ids
    local = (at or now_utc()).astimezone(IST)
    h = local.hour
    slot = "daily_plan" if MORNING[0] <= h < MORNING[1] else "daily_progress" if EVENING[0] <= h < EVENING[1] else None
    if not slot:
        return "not the time"
    away = away_ids(db, local.date())
    team = db.all("SELECT id, full_name, role FROM users WHERE is_active = 1 AND role <> 'finance' ORDER BY id")
    sent, lines = 0, []
    for u in team:
        if u["id"] in away or _sent_today(db, u["id"], slot):
            continue
        d = day_numbers(db, u["id"])
        first = (u["full_name"] or "").split()[0] if u["full_name"] else "there"
        if slot == "daily_plan":
            if not (d["due_today"] or d["overdue"] or d["new"]):
                continue
            title = (f"☀️ Good morning {first}: {d['due_today']} calls/tasks due today, {d['overdue']} overdue"
                     + (f", {d['new']} new leads" if d["new"] else "") + " — open your board")
        else:
            title = (f"🌙 Your day, {first}: {d['calls']} calls, {d['moved']} leads moved forward, {d['done']} tasks "
                     f"done, {d['new']} new leads. Still pending: {d['overdue']} overdue")
            if u["role"] != "super_admin":
                lines.append(f"{first}: {d['calls']} calls, {d['moved']} moved, {d['overdue']} overdue")
        T.notify(db, u["id"], slot, title, "/")
        sent += 1
    if slot == "daily_progress" and lines:
        for a in db.all("SELECT id FROM users WHERE is_active = 1 AND role = 'super_admin'"):
            if not _sent_today(db, a["id"], "team_progress"):
                T.notify(db, a["id"], "team_progress", "📊 Team today — " + " · ".join(lines), "/desk")
    return f"{slot}: {sent} sent"
