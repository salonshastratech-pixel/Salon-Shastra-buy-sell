"""Re-plan overdue calls after a break, so nobody opens My Day to hundreds of red tasks.

Each person's overdue open tasks are spread over the coming working days (Mon–Sat, 10:00–18:00 IST), at most
PER_DAY a day counting what is already planned that day. Promised call-backs and hot leads go first, then the
oldest. Only the due time changes; every move is logged on the task, and each person gets one summary alert."""
from __future__ import annotations

from datetime import datetime, time, timedelta

from ..timeutil import IST, fmt_ist, now_iso, now_utc, to_iso
from . import tasks as T

PER_DAY = 40
GAP_MIN = 12                     # 40 calls x 12 min = 10:00 to 18:00


def _rank(t: dict) -> tuple:
    promised = t["task_type"] in ("follow_up", "call", "visit")
    heat = {"hot": 3, "warm": 2}.get(t.get("lead_temperature") or "", 0)
    return (-(heat + (2 if t["priority"] == "high" else 0) + (1 if promised else 0)), t["due_at"] or "", t["id"])


def _days(start):
    d = start
    while True:
        if d.weekday() != 6:     # no calls on Sunday
            yield d
        d += timedelta(days=1)


def spread(db, dry: bool = False, per_day: int = PER_DAY, user_ids: list[int] | None = None) -> dict:
    now = now_utc()
    today = now.astimezone(IST).date()
    # today still counts while there is a working day left (before 5 pm IST)
    first = today if now.astimezone(IST).hour < 17 else today + timedelta(days=1)
    overdue = db.all(
        "SELECT t.id, t.assignee_id, t.task_type, t.priority, t.due_at, t.entity_type, t.entity_id, "
        "o.lead_temperature FROM tasks t "
        "LEFT JOIN opportunities o ON t.entity_type = 'opportunity' AND o.id = t.entity_id "
        "JOIN users u ON u.id = t.assignee_id AND u.is_active = 1 "
        "WHERE t.status = 'open' AND t.due_at IS NOT NULL AND t.due_at < ?", (to_iso(now),))
    by_user: dict[int, list] = {}
    for t in overdue:
        if user_ids is None or t["assignee_id"] in user_ids:
            by_user.setdefault(t["assignee_id"], []).append(t)
    report = {}
    moves = []
    for uid, items in by_user.items():
        items.sort(key=_rank)
        load: dict = {}
        for r in db.all("SELECT due_at FROM tasks WHERE assignee_id = ? AND status = 'open' AND due_at >= ?",
                        (uid, to_iso(now))):
            d = datetime.fromisoformat(r["due_at"].replace("Z", "+00:00")).astimezone(IST).date()
            load[d] = load.get(d, 0) + 1
        days = _days(first)
        day = next(days)
        planned = []
        for t in items:
            while load.get(day, 0) >= per_day:
                day = next(days)
            slot = load.get(day, 0)
            due = datetime.combine(day, time(10, 0), tzinfo=IST) + timedelta(minutes=slot * GAP_MIN)
            if day == today:                     # today: from a few minutes from now, not in the past
                k = sum(1 for p in planned if p[3] == today)
                due = max(due, now.astimezone(IST) + timedelta(minutes=10 + k * GAP_MIN))
            load[day] = slot + 1
            planned.append((t["id"], t["due_at"], due, day, t["entity_type"], t["entity_id"]))
        moves += [(uid, *p) for p in planned]
        report[uid] = {"tasks": len(planned), "from": min(p[3] for p in planned).isoformat() if planned else None,
                       "to": max(p[3] for p in planned).isoformat() if planned else None,
                       "per_day": {d.isoformat(): n for d, n in sorted(load.items())[:40]}}
    if dry:
        return report
    stamp = now_iso()
    with db:
        for uid, tid, old, due, _day, etype, eid in moves:
            db.execute("UPDATE tasks SET due_at = ?, updated_at = ? WHERE id = ? AND status = 'open'",
                       (to_iso(due), stamp, tid))
            T._task_event(db, tid, "rescheduled", None,
                          f"Overdue since {fmt_ist(old, '%d %b')}: re-planned after the break")
        for etype, eid in {(m[5], m[6]) for m in moves}:
            T.refresh_next_action(db, etype, eid)
        for uid, r in report.items():
            if r["tasks"]:
                T.notify(db, uid, "task_assigned",
                         f"{r['tasks']} overdue calls re-planned from {fmt_ist(r['from'] + 'T06:00:00Z', '%a %d %b')} "
                         f"to {fmt_ist(r['to'] + 'T06:00:00Z', '%a %d %b')}, at most {per_day} a day — "
                         "promised call-backs and hot leads first", "/tasks/")
    return report
