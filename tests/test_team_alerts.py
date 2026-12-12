"""Team alerts people read: one clear alert per new lead, bursts grouped into one, and the morning plan / evening
progress (free — in TeamOS and phone notifications, never WhatsApp)."""
from datetime import datetime, timedelta

from conftest import user
from test_wa_e2e import Phone, SECRET, wa  # noqa: F401

from teamos.domain import tasks as T
from teamos.domain import team_alerts as TA
from teamos.timeutil import IST, now_utc, to_iso


def _alerts(db, uid, kind=None):
    return db.all("SELECT * FROM notifications WHERE user_id = ?" + (" AND kind = ?" if kind else "") + " ORDER BY id",
                  (uid, kind) if kind else (uid,))


def test_a_burst_of_overdue_alerts_becomes_one_with_a_count(app, db):
    uid = user(db, "seller@t.test")["id"]
    for i in range(3):
        T.notify(db, uid, "overdue", f"Overdue: Call client {i}", f"/tasks/{i}")
    rows = _alerts(db, uid, "overdue")
    assert len(rows) == 1 and rows[0]["count"] == 3 and rows[0]["title"].startswith("3 tasks are overdue")
    db.execute("UPDATE notifications SET read_at = created_at")
    T.notify(db, uid, "overdue", "Overdue: Call client 9", "/tasks/9")          # after reading: a fresh one
    assert len(_alerts(db, uid, "overdue")) == 2


def test_hot_leads_and_messages_are_never_grouped(app, db):
    uid = user(db, "seller@t.test")["id"]
    for i in range(2):
        T.notify(db, uid, "hot_lead", f"Hot {i}", None)
    assert len(_alerts(db, uid, "hot_lead")) == 2


def test_a_new_whatsapp_lead_gets_one_clear_alert(wa, db):
    shaheen = user(db, "seller@t.test")["id"]
    Phone(wa, db, "919300880001", "Ravi").say("i want to sell my salon")
    new = _alerts(db, shaheen, "new_lead")
    assert len(new) == 1 and "Ravi" in new[0]["title"] and "sell" in new[0]["title"] and "WhatsApp" in new[0]["title"]
    assert not [a for a in _alerts(db, shaheen, "task_assigned") if "Ravi" in a["title"]]
    Phone(wa, db, "919300880002", "Glow").say("i need staff")
    assert any("staff" in a["title"].lower() for a in _alerts(db, shaheen, "new_lead"))


def _at(hour):
    return datetime.now(IST).replace(hour=hour, minute=30).astimezone(now_utc().tzinfo)


def test_morning_plan_and_evening_progress_once_a_day(app, db):
    shaheen = user(db, "seller@t.test")
    admin = user(db, "admin@t.test")
    T.create_task(db, admin, title="Call Ravi", assignee_id=shaheen["id"], due_at=to_iso(now_utc() + timedelta(hours=1)),
                  task_type="call", priority="high")
    T.create_task(db, admin, title="Call Old", assignee_id=shaheen["id"], due_at=to_iso(now_utc() - timedelta(hours=3)),
                  task_type="call", priority="high")
    assert "not the time" in TA.summaries(db, _at(14))
    TA.summaries(db, _at(9))
    plan = _alerts(db, shaheen["id"], "daily_plan")
    assert len(plan) == 1 and "1 overdue" in plan[0]["title"]
    TA.summaries(db, _at(9))
    assert len(_alerts(db, shaheen["id"], "daily_plan")) == 1                     # once a day
    TA.summaries(db, _at(19))
    prog = _alerts(db, shaheen["id"], "daily_progress")
    assert len(prog) == 1 and "calls" in prog[0]["title"]
    team = _alerts(db, admin["id"], "team_progress")
    assert len(team) == 1 and "Shaheen" in team[0]["title"]
