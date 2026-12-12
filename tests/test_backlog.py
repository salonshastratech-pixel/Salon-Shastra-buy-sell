"""Overdue calls after a break are spread over working days, at most N a day, promised/hot first."""
from datetime import datetime, timedelta

from teamos.domain import backlog
from teamos.timeutil import IST, now_utc, to_iso


def _task(db, uid, days_ago, ttype="first_contact", prio="normal"):
    return db.insert("tasks", {"title": "Call", "task_type": ttype, "status": "open", "priority": prio,
                               "due_at": to_iso(now_utc() - timedelta(days=days_ago)), "assignee_id": uid,
                               "creator_id": uid, "created_at": to_iso(now_utc()), "updated_at": to_iso(now_utc())})


def test_overdue_calls_are_spread_capped_and_promised_first(app, db):
    uid = db.scalar("SELECT id FROM users WHERE is_active = 1 ORDER BY id LIMIT 1")
    db.execute("UPDATE tasks SET status = 'done' WHERE assignee_id = ?", (uid,))
    ids = [_task(db, uid, 10 + i) for i in range(25)]
    promised = _task(db, uid, 1, "follow_up", "high")
    with app.app_context():
        plan = backlog.spread(db, dry=True, per_day=10)
        assert plan[uid]["tasks"] == 26
        assert db.scalar("SELECT COUNT(*) FROM tasks WHERE assignee_id = ? AND status = 'open' AND due_at < ?",
                         (uid, to_iso(now_utc()))) == 26                       # dry run changed nothing
        backlog.spread(db, per_day=10)
    rows = db.all("SELECT id, due_at FROM tasks WHERE assignee_id = ? AND status = 'open' ORDER BY due_at", (uid,))
    assert all(r["due_at"] >= to_iso(now_utc()) for r in rows)                  # nothing overdue any more
    per_day = {}
    for r in rows:
        d = datetime.fromisoformat(r["due_at"].replace("Z", "+00:00")).astimezone(IST)
        assert d.weekday() != 6                                                    # never on Sunday
        per_day[d.date()] = per_day.get(d.date(), 0) + 1
    assert max(per_day.values()) <= 10
    assert rows[0]["id"] == promised                                               # the promised call-back first
    assert db.scalar("SELECT COUNT(*) FROM task_events WHERE event = 'rescheduled'") == 26
    assert db.scalar("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND title LIKE '26 overdue calls%'", (uid,)) == 1
    assert set(ids) <= {r["id"] for r in rows}


def test_rebalance_moves_the_extra_calls_off_a_busy_day(app, db):
    uid = db.scalar("SELECT id FROM users WHERE is_active = 1 ORDER BY id LIMIT 1")
    db.execute("UPDATE tasks SET status = 'done' WHERE assignee_id = ?", (uid,))
    # 30 first calls all due on the same coming Monday, plus one promised call-back that day
    d = now_utc().astimezone(IST).date() + timedelta(days=1)
    while d.weekday() != 0:
        d += timedelta(days=1)
    when = to_iso(datetime(d.year, d.month, d.day, 11, 0, tzinfo=IST))
    for _ in range(30):
        db.insert("tasks", {"title": "First call", "task_type": "first_contact", "status": "open", "priority": "normal",
                            "due_at": when, "assignee_id": uid, "creator_id": uid, "created_at": when, "updated_at": when})
    keep = db.insert("tasks", {"title": "Call back", "task_type": "follow_up", "status": "open", "priority": "high",
                               "due_at": when, "assignee_id": uid, "creator_id": uid, "created_at": when,
                               "updated_at": when})
    with app.app_context():
        backlog.spread(db, per_day=10, rebalance=True, user_ids=[uid])
    per_day = {}
    for r in db.all("SELECT due_at FROM tasks WHERE assignee_id = ? AND status = 'open'", (uid,)):
        x = datetime.fromisoformat(r["due_at"].replace("Z", "+00:00")).astimezone(IST).date()
        per_day[x] = per_day.get(x, 0) + 1
    assert per_day[d] == 10 and max(per_day.values()) <= 10 and sum(per_day.values()) == 31
    assert db.scalar("SELECT due_at FROM tasks WHERE id = ?", (keep,)) == when          # the promised call stays
