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


def spread(db, dry: bool = False, per_day: int = PER_DAY, user_ids: list[int] | None = None,
           rebalance: bool = False) -> dict:
    """rebalance=True also moves the extra calls off any coming day that already has more than per_day (e.g. a
    big import's first calls all landing today) — the lowest-ranked ones move, promised call-backs stay."""
    now = now_utc()
    today = now.astimezone(IST).date()
    # today still counts while there is a working day left (before 5 pm IST)
    first = today if now.astimezone(IST).hour < 17 else today + timedelta(days=1)
    rows = db.all(
        "SELECT t.id, t.assignee_id, t.task_type, t.priority, t.due_at, t.entity_type, t.entity_id, "
        "o.lead_temperature FROM tasks t "
        "LEFT JOIN opportunities o ON t.entity_type = 'opportunity' AND o.id = t.entity_id "
        "JOIN users u ON u.id = t.assignee_id AND u.is_active = 1 "
        "WHERE t.status = 'open' AND t.due_at IS NOT NULL")
    by_user: dict[int, dict] = {}
    for t in rows:
        if user_ids is None or t["assignee_id"] in user_ids:
            u = by_user.setdefault(t["assignee_id"], {"move": [], "future": {}})
            if t["due_at"] < to_iso(now):
                u["move"].append(t)
            else:
                d = datetime.fromisoformat(t["due_at"].replace("Z", "+00:00")).astimezone(IST).date()
                u["future"].setdefault(d, []).append(t)
    report = {}
    moves = []
    for uid, u in by_user.items():
        load: dict = {}
        for d, ts in u["future"].items():
            if rebalance and len(ts) > per_day and d.weekday() != 6:
                ts.sort(key=_rank)
                u["move"] += ts[per_day:]                 # the lowest-ranked extras move to later days
                load[d] = per_day
            else:
                load[d] = len(ts)
        items = sorted(u["move"], key=_rank)
        if not items:
            continue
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
        report[uid] = {"tasks": len(planned), "from": min(p[3] for p in planned).isoformat(),
                       "to": max(p[3] for p in planned).isoformat(),
                       "per_day": {d.isoformat(): n for d, n in sorted(load.items())[:40]}}
    if dry:
        return report
    stamp = now_iso()
    with db:
        for uid, tid, old, due, _day, etype, eid in moves:
            db.execute("UPDATE tasks SET due_at = ?, updated_at = ? WHERE id = ? AND status = 'open'",
                       (to_iso(due), stamp, tid))
            T._task_event(db, tid, "rescheduled", None,
                          (f"Was due {fmt_ist(old, '%d %b')}: re-planned" + (" (busy day)" if old >= stamp else
                                                                               " after the break")))
        for etype, eid in {(m[5], m[6]) for m in moves}:
            T.refresh_next_action(db, etype, eid)
        for uid, r in report.items():
            if r["tasks"]:
                T.notify(db, uid, "task_assigned",
                         f"{r['tasks']} {'calls' if rebalance else 'overdue calls'} re-planned from {fmt_ist(r['from'] + 'T06:00:00Z', '%a %d %b')} "
                         f"to {fmt_ist(r['to'] + 'T06:00:00Z', '%a %d %b')}, at most {per_day} a day — "
                         "promised call-backs and hot leads first", "/tasks/")
    return report
