"""The job queue keeps moving: a job left "running" by an app restart is closed, and the slow full re-match runs
every 2 hours (not every 15 minutes) so it cannot hold up sheet checks, alerts and WhatsApp."""
from datetime import timedelta

from teamos import jobs
from teamos.timeutil import now_utc, to_iso


def test_a_job_left_running_by_a_restart_is_closed(app, db):
    old = to_iso(now_utc() - timedelta(hours=3))
    jid = db.insert("jobs", {"kind": "match_refresh", "payload": "{}", "status": "running", "dedupe_key": "x:1",
                             "run_after": old, "attempts": 1, "created_at": old, "updated_at": old})
    fresh = db.insert("jobs", {"kind": "match_refresh", "payload": "{}", "status": "running", "dedupe_key": "x:2",
                               "run_after": old, "attempts": 1, "created_at": old, "updated_at": to_iso(now_utc())})
    with app.app_context():
        jobs.run_once(db)
    assert db.one("SELECT status, last_error FROM jobs WHERE id = ?", (jid,)) == {
        "status": "done", "last_error": "Stopped when the app restarted"}
    assert db.scalar("SELECT status FROM jobs WHERE id = ?", (fresh,)) == "running"   # still genuinely working


def test_full_rematch_is_queued_at_most_once_per_two_hours(app, db):
    with app.app_context():
        jobs.schedule_periodic(db)
        jobs.schedule_periodic(db)
    keys = [r["dedupe_key"] for r in db.all("SELECT dedupe_key FROM jobs WHERE kind = 'match_refresh'")]
    assert len(keys) == 1 and len(keys[0].split(":")[1]) in (9, 10)   # date + 2-hour block (0-11)
    with app.app_context():
        jobs.run_once(db)
    assert db.scalar("SELECT status FROM jobs WHERE kind = 'match_refresh'") == "done"


def test_rematch_is_skipped_when_nothing_changed(app):
    from teamos.db import Database
    from teamos.domain import matching
    with app.app_context():
        db = Database(app.test_db_url)
        first = matching.refresh_if_changed(db)
        assert not first.get("skipped")
        assert matching.refresh_if_changed(db).get("skipped") == "nothing changed"
        db.execute("UPDATE automation_settings SET note = 'old' WHERE key = ?", (matching.SIGNATURE_KEY,))
        assert not matching.refresh_if_changed(db).get("skipped")


def test_template_check_reports_a_meta_refusal_instead_of_dying(app, db, monkeypatch):
    from teamos import meta_templates as MT
    from teamos import messaging
    monkeypatch.setattr(messaging, "_cfg", lambda k, c=None: "x")
    def boom(cfg):
        raise RuntimeError("HTTP Error 400: API access blocked")
    monkeypatch.setattr(MT, "fetch_meta_templates", boom)
    with app.app_context():
        msg = jobs.HANDLERS["wa_templates_check"](db, {})
    assert msg.startswith("Meta did not answer") and "blocked" in msg
