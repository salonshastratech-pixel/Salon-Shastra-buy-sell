"""Database-backed job queue and worker.

* enqueue() is idempotent via dedupe_key.
* Claiming uses a conditional UPDATE so two workers never run the same job.
* Failures retry with exponential back-off (1, 2, 4, 8 min); after MAX_ATTEMPTS the job is 'dead'
  and visible in Admin → Background jobs. Nothing fails silently.
* The worker schedules the SLA sweep every 15 minutes (M5 adds re-scoring, M7 adds message sends).
"""
from __future__ import annotations

import json
import logging
import time
import traceback
from datetime import timedelta

from .domain import tasks as T
from .timeutil import now_iso, now_utc, to_iso

log = logging.getLogger("teamos.jobs")
MAX_ATTEMPTS = 5
ESCALATE_AFTER_HOURS = 24
DUE_SOON_MINUTES = 20   # reminder this long before a call-back / visit
HANDLERS = {}


# Jobs that send WhatsApp messages run WITHOUT one big transaction around them: each message and its records are
# saved as it goes. Inside one transaction a form link sent at the start of a 2-minute run would say "Link not
# recognised" until the run ended, and a failure half-way would undo the records of messages already delivered
# (dead links, and the retry would message people twice).
NO_TX: set[str] = set()


def handler(kind, tx: bool = True):
    def deco(fn):
        HANDLERS[kind] = fn
        if not tx:
            NO_TX.add(kind)
        return fn
    return deco


def enqueue(db, kind: str, payload: dict | None = None, dedupe_key: str | None = None,
            run_after: str | None = None) -> int | None:
    if dedupe_key and db.scalar("SELECT id FROM jobs WHERE dedupe_key = ?", (dedupe_key,)):
        return None
    now = now_iso()
    return db.insert("jobs", {"kind": kind, "payload": json.dumps(payload or {}), "status": "queued",
                              "dedupe_key": dedupe_key, "run_after": run_after or now, "attempts": 0,
                              "created_at": now, "updated_at": now})


def schedule_periodic(db) -> None:
    n = now_utc()
    bucket = n.replace(minute=(n.minute // 15) * 15, second=0)
    enqueue(db, "sla_sweep", dedupe_key="sla_sweep:" + bucket.strftime("%Y%m%d%H%M"))
    enqueue(db, "form_chase", dedupe_key="form_chase:" + n.strftime("%Y%m%d%H"))  # hourly
    # every 2 hours: a full pass reads every record (~15 min on the hosted database); a record that changes is
    # re-matched at once when it is saved, so this pass only catches what slipped through
    enqueue(db, "match_refresh", dedupe_key="match_refresh:" + n.strftime("%Y%m%d") + str(n.hour // 2))
    enqueue(db, "webhook_retry", dedupe_key="webhook_retry:" + bucket.strftime("%Y%m%d%H%M"))  # every 15 min
    enqueue(db, "waiting_chats", dedupe_key="waiting_chats:" + bucket.strftime("%Y%m%d%H%M"))  # every 15 min
    enqueue(db, "daily_digest", dedupe_key="daily_digest:" + n.strftime("%Y%m%d%H"))  # hourly; sends once/user/day
    enqueue(db, "team_summaries", dedupe_key="team_summaries:" + n.strftime("%Y%m%d%H"))  # morning plan / evening
    enqueue(db, "lead_digests", dedupe_key="lead_digests:" + bucket.strftime("%Y%m%d%H%M"))  # every 15 min; 2-hourly each
    enqueue(db, "stuck_sweep", dedupe_key="stuck_sweep:" + n.strftime("%Y%m%d"))  # daily; one alert per person
    enqueue(db, "learning_propose", dedupe_key="learning_propose:" + n.strftime("%G%V"))  # weekly
    ten = n.replace(minute=(n.minute // 10) * 10, second=0)
    enqueue(db, "sheet_watch", dedupe_key="sheet_watch:" + ten.strftime("%Y%m%d%H%M"))  # every 10 min (ad leads)
    enqueue(db, "area_retry", dedupe_key="area_retry:" + n.strftime("%Y%m%d%H"))  # hourly
    enqueue(db, "lead_time_backfill", dedupe_key="lead_time_backfill:v1")  # once
    enqueue(db, "wa_nudges", dedupe_key="wa_nudges:" + bucket.strftime("%Y%m%d%H%M"))  # every 15 min
    enqueue(db, "wa_standing", dedupe_key="wa_standing:" + n.strftime("%Y%m%d") + str(n.hour // 6))  # 4 a day
    enqueue(db, "meta_submit_new", dedupe_key="meta_submit_new:v8")    # v8: the utility versions
    enqueue(db, "webhook_retry", {"reapply_days": 4}, dedupe_key="webhook_reapply:v1")   # once: receipts missed before
    enqueue(db, "wa_templates_check", dedupe_key="wa_templates_check:" + n.strftime("%Y%m%d%H"))  # hourly  # once: new templates go to Meta
    enqueue(db, "batch_resume", dedupe_key="batch_resume:" + ten.strftime("%Y%m%d%H%M"))  # every 10 min
    enqueue(db, "seminar_sort_backfill", {"since": "2026-12-11T18:30:00Z"}, dedupe_key="seminar_sort_backfill:v1")


def run_once(db, limit: int = 20) -> int:
    """Run due jobs. Returns how many were processed."""
    from .domain import automations as A
    processed = 0
    # a job left "running" by an app restart (new code deployed, machine moved) would stay that way for ever
    stale = to_iso(now_utc() - timedelta(hours=1))
    db.execute("UPDATE jobs SET status = 'done', last_error = 'Stopped when the app restarted', updated_at = ? "
               "WHERE status = 'running' AND updated_at < ?", (now_iso(), stale))
    for job in db.all("SELECT * FROM jobs WHERE status = 'queued' AND run_after <= ? ORDER BY run_after, id LIMIT ?",
                      (now_iso(), limit)):
        if A.paused(db, job["kind"]):  # M10: an admin paused this automation (or everything)
            if job["kind"] in A.HOLD_WHEN_PAUSED:  # e.g. lead ads wait, nothing is lost
                db.execute("UPDATE jobs SET run_after = ?, updated_at = ? WHERE id = ? AND status = 'queued'",
                           (to_iso(now_utc() + timedelta(minutes=15)), now_iso(), job["id"]))
                continue
            if db.execute("UPDATE jobs SET status = 'done', last_error = NULL, updated_at = ? WHERE id = ? AND "
                          "status = 'queued'", (now_iso(), job["id"])).rowcount:
                db.insert("job_runs", {"job_id": job["id"], "started_at": now_iso(), "finished_at": now_iso(),
                                       "outcome": "skipped", "message": "paused by an admin"})
                processed += 1
            continue
        claimed = db.execute("UPDATE jobs SET status = 'running', attempts = attempts + 1, updated_at = ? "
                             "WHERE id = ? AND status = 'queued'", (now_iso(), job["id"])).rowcount
        if not claimed:
            continue
        run_id = db.insert("job_runs", {"job_id": job["id"], "started_at": now_iso()})
        attempts = job["attempts"] + 1
        try:
            fn = HANDLERS.get(job["kind"])
            if fn is None:
                raise RuntimeError(f"No handler for job kind '{job['kind']}'")
            if job["kind"] in NO_TX:
                message = fn(db, json.loads(job["payload"] or "{}")) or ""
            else:
                with db:
                    message = fn(db, json.loads(job["payload"] or "{}")) or ""
            db.execute("UPDATE jobs SET status = 'done', last_error = NULL, updated_at = ? WHERE id = ?",
                       (now_iso(), job["id"]))
            db.execute("UPDATE job_runs SET finished_at = ?, outcome = 'done', message = ? WHERE id = ?",
                       (now_iso(), str(message)[:500], run_id))
            log.info("job done", extra={"job_id": job["id"], "kind": job["kind"]})
        except Exception as exc:  # noqa: BLE001 — every failure is recorded and retried
            err = f"{type(exc).__name__}: {exc}"
            dead = attempts >= MAX_ATTEMPTS
            retry_at = to_iso(now_utc() + timedelta(minutes=2 ** (attempts - 1)))
            db.execute("UPDATE jobs SET status = ?, last_error = ?, run_after = ?, updated_at = ? WHERE id = ?",
                       ("dead" if dead else "queued", err[:1000], retry_at, now_iso(), job["id"]))
            db.execute("UPDATE job_runs SET finished_at = ?, outcome = 'error', message = ? WHERE id = ?",
                       (now_iso(), traceback.format_exc()[-1500:], run_id))
            log.error("job failed", extra={"job_id": job["id"], "kind": job["kind"], "error": err, "dead": dead})
        processed += 1
    return processed


def worker_loop(db, interval: int = 30) -> None:  # pragma: no cover — exercised via run_once in tests
    log.info("worker started")
    while True:
        schedule_periodic(db)
        run_once(db)
        time.sleep(interval)


# -- handlers ------------------------------------------------------------------------
@handler("wa_nudges", tx=False)
def wa_nudges(db, payload) -> str:
    from flask import current_app, has_app_context

    from .domain import wa_auto as W
    if not W.enabled(db, W.NUDGES):
        return "off"
    cfg = current_app.config if has_app_context() else None
    out = W.nudges(db, cfg)
    from .domain import wa_flows as WF
    if WF.enabled(db):
        out += "; " + WF.followups(db, cfg)
    from .domain import academy as AC
    out += "; " + AC.seminar_nudges(db, cfg)
    return out


@handler("wa_standing")
def wa_standing(db, payload) -> str:
    from flask import current_app, has_app_context

    from . import messaging
    st = messaging.meta_standing(current_app.config if has_app_context() else None)
    if st.get("error"):
        return st["error"]
    messaging.save_standing(db, st)
    return f"tier {st.get('tier')}, quality {st.get('quality')}"


@handler("seminar_catchup", tx=False)
def seminar_catchup(db, payload) -> str:
    """Once, queued by an admin: the seminar registration + group links to everyone who asked through the ad."""
    from .domain import wa_flows
    return wa_flows.seminar_catchup(db, (payload or {}).get("since") or to_iso(now_utc() - timedelta(hours=24)))


@handler("seminar_sort_backfill")
def seminar_sort_backfill(db, payload) -> str:
    """Once: seminar enquiries since 12 Dec become "to sort" leads in Others, filled from their WhatsApp chat."""
    from .domain import lead_sort
    return f"{lead_sort.seminar_backfill(db, (payload or {}).get('since') or '2026-12-11T18:30:00Z')} leads to sort"


@handler("wa_media_fetch")
def wa_media_fetch(db, payload) -> str:
    from .domain import wa_media_in
    return wa_media_in.fetch(db, int((payload or {}).get("id") or 0))


@handler("waiting_chats", tx=False)
def waiting_chats(db, payload) -> str:
    from .domain import chat_care
    return chat_care.waiting_sweep(db)


@handler("lead_digests", tx=False)
def lead_digests(db, payload) -> str:
    from .domain import lead_digest
    return lead_digest.run(db)


@handler("team_summaries", tx=False)
def team_summaries(db, payload) -> str:
    from .domain import team_alerts
    return team_alerts.summaries(db)


@handler("meta_submit_new")
def meta_submit_new(db, payload) -> str:
    """One-off after an update that adds templates: submit the ones Meta does not have yet, tell the admins."""
    from flask import current_app, has_app_context

    from . import messaging
    from . import meta_templates as MT
    cfg = current_app.config if has_app_context() else None
    if not (messaging._cfg("WHATSAPP_BUSINESS_ACCOUNT_ID", cfg) and messaging._cfg("WHATSAPP_ACCESS_TOKEN", cfg)):
        return "WhatsApp not set up - nothing submitted"
    r = MT.submit_all(db, None, cfg)
    msg = (f"New WhatsApp templates sent to Meta for approval: {len(r['submitted'])}"
           + (f" ({', '.join(r['submitted'])})" if r["submitted"] else "")
           + (f"; refused: " + "; ".join(f"{n} ({w})" for n, w in r["failed"]) if r["failed"] else "")
           + ". Press Check with Meta once they are approved.")
    for u in db.all("SELECT id FROM users WHERE role = 'super_admin' AND is_active = 1"):
        T.notify(db, u["id"], "system", msg[:480], "/admin/templates")
    return msg[:480]


@handler("wa_templates_check")
def wa_templates_check(db, payload) -> str:
    """Hourly: Meta's approval status for every template, so approvals take effect without anyone pressing a button.
    The admins hear about rejections once."""
    from flask import current_app, has_app_context

    from . import messaging
    from . import meta_templates as MT
    cfg = current_app.config if has_app_context() else None
    if not (messaging._cfg("WHATSAPP_BUSINESS_ACCOUNT_ID", cfg) and messaging._cfg("WHATSAPP_ACCESS_TOKEN", cfg)):
        return "WhatsApp not set up"
    before = {r["key"]: r["meta_status"] for r in db.all("SELECT key, meta_status FROM message_templates")}
    try:
        fetched = MT.fetch_meta_templates(cfg)
    except Exception as e:  # noqa: BLE001 — Meta refusing (e.g. app blocked) is reported, not retried 5 times and left dead
        return f"Meta did not answer: {str(e)[:200]} — see Tools & admin → WhatsApp"
    c = MT.cross_check(db, None, fetched)
    bad = [r for r in db.all("SELECT key, name, meta_status FROM message_templates WHERE meta_status IN "
                             "('REJECTED','DISABLED','PAUSED')") if before.get(r["key"]) != r["meta_status"]]
    for r in bad:
        for u in db.all("SELECT id FROM users WHERE role = 'super_admin' AND is_active = 1"):
            T.notify(db, u["id"], "system", f"Meta {r['meta_status'].lower()} the WhatsApp template “{r['name']}” — "
                                            "open Message templates to fix the wording", "/admin/templates")
    return f"{c['approved']} approved, {c['pending']} pending, {c['rejected']} rejected, {c['missing']} missing"


@handler("wa_brand_images")
def wa_brand_images(db, payload) -> str:
    """Admin, once: put the Salon Shastra pictures on the auto-replies (steps with their own picture keep it)."""
    from .domain import wa_flows
    admin = db.one("SELECT * FROM users WHERE is_active = 1 AND role = 'super_admin' ORDER BY id LIMIT 1")
    r = wa_flows.install_brand_images(db, admin, replace=bool((payload or {}).get("replace")))
    return f"added to {len(r['added'])}: {', '.join(r['added'])}; kept {len(r['kept'])}; missing {r['missing']}"


@handler("resend_failed", tx=False)
def resend_failed(db, payload) -> str:
    """Admin, once: resend what a refused WhatsApp number never delivered. payload {"number_id": "...", "dry": true}"""
    import json as _json
    from .domain import wa_auto
    p = payload or {}
    r = wa_auto.resend_failed(db, str(p.get("number_id") or ""), dry=bool(p.get("dry")))
    items = r.pop("items")
    notes = sorted({f"{i['status']}: {i['why']}" for i in items if i["why"]})[:8]
    return ("PLAN (nothing sent): " if p.get("dry") else "Resent: ") + _json.dumps(r) + (" | " + "; ".join(notes)
                                                                                         if notes else "")


@handler("spread_backlog", tx=False)
def spread_backlog(db, payload) -> str:
    """Admin, once after a break: re-plan everyone's overdue calls over the coming working days.
    payload {"dry": true} only reports the plan."""
    import json as _json
    from .domain import backlog
    r = backlog.spread(db, dry=bool((payload or {}).get("dry")), per_day=int((payload or {}).get("per_day") or 40),
                       rebalance=bool((payload or {}).get("rebalance")),
                       user_ids=(payload or {}).get("users"))
    return ("PLAN (nothing changed): " if (payload or {}).get("dry") else "Re-planned: ") + _json.dumps(
        {u: {k: v for k, v in x.items() if k != "per_day"} for u, x in r.items()})


@handler("batch_resume", tx=False)
def batch_resume(db, payload) -> str:
    from .domain import broadcast as BC
    from .domain import inbox as I
    BC.purge_uploads(db)
    started = BC.start_due(db)
    return ((started + "; ") if started else "") + I.resume_batches(db)


@handler("sla_sweep")
def sla_sweep(db, payload) -> str:
    """Alert assignees about overdue tasks once; escalate to team leads after 24 h overdue — once."""
    now = now_iso()
    alerted = escalated = 0
    leads = db.all("SELECT id FROM users WHERE is_active = 1 AND role IN ('team_lead', 'super_admin')")
    limit = to_iso(now_utc() - timedelta(hours=ESCALATE_AFTER_HOURS))
    # only the tasks that still need an alert or an escalation (one query, not one per overdue task)
    overdue = db.all(
        "SELECT t.*, u.full_name AS assignee_name, "
        "EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = t.id AND e.event = 'overdue_alerted') AS was_alerted, "
        "EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = t.id AND e.event = 'escalated') AS was_escalated "
        "FROM tasks t JOIN users u ON u.id = t.assignee_id WHERE t.status = 'open' AND t.due_at IS NOT NULL AND "
        "t.due_at < ? AND (NOT EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = t.id AND e.event = "
        "'overdue_alerted') OR (t.due_at < ? AND NOT EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = t.id "
        "AND e.event = 'escalated')))", (now, limit))
    link = lambda t: f"/tasks/{t['id']}"  # noqa: E731
    for t in overdue:
        events = {e for e, done in (("overdue_alerted", t["was_alerted"]), ("escalated", t["was_escalated"])) if done}
        if "overdue_alerted" not in events:
            T.notify(db, t["assignee_id"], "overdue", f"Overdue: {t['title']}", link(t))
            db.insert("task_events", {"task_id": t["id"], "event": "overdue_alerted", "at": now})
            alerted += 1
        if t["due_at"] < limit and "escalated" not in events:
            for lead in leads:
                if lead["id"] != t["assignee_id"]:
                    T.notify(db, lead["id"], "escalation",
                             f"Escalation: '{t['title']}' ({t['assignee_name']}) is over 24 h overdue", link(t))
            db.insert("task_events", {"task_id": t["id"], "event": "escalated", "at": now})
            escalated += 1
    # heads-up before a promised call-back / visit (not the planned first calls of an import — too many)
    soon = to_iso(now_utc() + timedelta(minutes=DUE_SOON_MINUTES))
    reminded = 0
    for t in db.all("SELECT t.* FROM tasks t WHERE t.status = 'open' AND t.assignee_id IS NOT NULL AND "
                    "t.task_type IN ('follow_up', 'call', 'visit') AND t.due_at IS NOT NULL AND t.due_at >= ? AND "
                    "t.due_at <= ? AND NOT EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = t.id AND "
                    "e.event = 'due_soon_alerted')", (now, soon)):
        from .timeutil import fmt_ist
        T.notify(db, t["assignee_id"], "due_soon", f"At {fmt_ist(t['due_at'], '%I:%M %p').lstrip('0')}: {t['title']}",
                 link(t))
        db.insert("task_events", {"task_id": t["id"], "event": "due_soon_alerted", "at": now})
        reminded += 1
    from .domain import work_proof
    nudges = work_proof.send_reminders(db)          # hourly status check + 7:30 PM screenshot reminder
    removed = work_proof.cleanup(db)                 # screenshots older than the retention period
    return (f"{alerted} overdue alerts, {escalated} escalations, {reminded} reminders, {nudges['status']} status "
            f"checks, {nudges['evening']} screenshot reminders, {removed} old screenshots removed")


@handler("form_chase", tx=False)
def form_chase(db, payload) -> str:
    """Chase personal form links not completed after 48 h (one task each) and expire old links (PRD §10.4)."""
    from .domain import forms
    return forms.chase_and_expire(db)


@handler("match_refresh")
def match_refresh(db, payload) -> str:
    """Incremental re-evaluation: only buyer/salon pairs whose inputs changed are recomputed (PRD §8.6).
    Slow on the hosted database, so it runs on its own thread: sheet checks, alerts and WhatsApp never wait for it."""
    from flask import current_app, has_app_context

    from . import background
    from .domain import matching
    if has_app_context() and not current_app.config.get("TESTING"):
        started = background.run(current_app._get_current_object(), "match_refresh",
                                 lambda bdb: matching.refresh_if_changed(bdb))
        return "re-matching in the background" if started else "re-matching is already running"
    st = matching.refresh_if_changed(db)
    if st.get("skipped"):
        return "nothing changed since the last re-match"
    return f"evaluated {st['evaluated']} ({st['new']} new), unchanged {st['unchanged']}"


@handler("webhook_retry")
def webhook_retry(db, payload) -> str:
    from .domain import inbox
    return inbox.retry_failed_events(db, int((payload or {}).get("reapply_days") or 0))


@handler("daily_digest")
def daily_digest(db, payload) -> str:
    from .domain import digests
    if not digests.due_now():
        return "not yet 08:00 IST"
    return digests.send_all(db)


@handler("stuck_sweep")
def stuck_sweep(db, payload) -> str:
    """Records that have not moved for longer than their stage usually takes (M8)."""
    from .domain import progress
    return progress.stuck_sweep(db)


@handler("learning_propose")
def learning_propose(db, payload) -> str:
    """Weekly: propose matching-weight changes from declined matches (the founder approves; M8)."""
    from .domain import learning
    made = learning.propose(db)
    if made:
        from .domain import tasks as T
        for a in db.all("SELECT id FROM users WHERE is_active = 1 AND role = 'super_admin'"):
            T.notify(db, a["id"], "learning", f"{len(made)} suggestion(s) to improve match scoring — please review",
                     "/reports/learning")
    return f"{len(made)} proposals"


@handler("lead_ads")
def lead_ads(db, payload) -> str:
    """New Facebook / Instagram lead ads → smart import (M9). Retried by the job runner if it fails."""
    from .domain import leadads
    done = [leadads.process(db, i)["status"] for i in payload.get("ids") or []]
    return f"{len(done)} lead(s): " + ", ".join(done)


@handler("sheet_watch")
def sheet_watch(db, payload) -> str:
    """Every 10 minutes: connected Google Sheets — new people become a preview, or come straight in (auto-import)."""
    from flask import current_app, has_app_context

    from . import background
    from .domain import connected_sheets
    if has_app_context():   # Google can take half a minute per sheet: never hold up the timer request
        started = background.run(current_app._get_current_object(), "sheet_watch",
                                 lambda bdb: connected_sheets.check_all(bdb))
        return "checking connected sheets in the background" if started else "a check is already running"
    return connected_sheets.check_all(db)


@handler("sheets_rebuild")
def sheets_rebuild(db, payload) -> str:
    """Once, started by an admin: the team's sheets as the source of truth (dry run first, then apply)."""
    from flask import current_app, has_app_context

    from . import background
    from .domain import rebuild
    actor = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (int(payload.get("actor_id") or 0),)) or db.one(
        "SELECT * FROM users WHERE role = 'super_admin' AND is_active = 1 ORDER BY id LIMIT 1")
    args = (actor, payload.get("urls") or [], payload.get("mode") or "dry", payload.get("remove_refs") or [])
    if has_app_context():   # minutes of work on a hosted database: never inside the timer request
        background.run(current_app._get_current_object(), "sheets_rebuild",
                       lambda bdb: rebuild.run(bdb, bdb.one("SELECT * FROM users WHERE id = ?", (actor["id"],)), *args[1:]))
        return f"sheets rebuild ({args[2]}) started in the background"
    return json.dumps(rebuild.run(db, *args))[:500]


@handler("area_retry")
def area_retry(db, payload) -> str:
    """Reports whose free area check did not arrive get another try."""
    from .domain import area_insights
    return area_insights.retry_missing(db)


@handler("lead_time_backfill")
def lead_time_backfill(db, payload) -> str:
    """Once: records imported before lead times were kept get the time from their sheet row."""
    from .domain import timeline
    return f"{timeline.backfill_lead_times(db)} lead times filled"


@handler("fix_side_duplicates")
def fix_side_duplicates(db, payload) -> str:
    """Once, started by an admin: people an import filed on both sides (e.g. salon owners also made buyers from a
    mixed call list) — the extra record is folded into the right one. dry=true only reports."""
    import json as _json

    from .domain import switch_side
    actor = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (int(payload.get("actor_id") or 0),)) or db.one(
        "SELECT * FROM users WHERE role = 'super_admin' AND is_active = 1 ORDER BY id LIMIT 1")
    res = switch_side.fix_side_duplicates(db, actor, payload.get("phones") or [], payload.get("keep") or "seller",
                                          dry=bool(payload.get("dry", True)), why=payload.get("why") or "same person")
    summary = (f"{'Would merge' if payload.get('dry', True) else 'Merged'} {len(res['merged'])}; kept both "
               f"{len(res['kept_both'])}; nothing to do {len(res['not_found'])}")
    if not payload.get("dry", True):
        for a in db.all("SELECT id FROM users WHERE is_active = 1 AND role = 'super_admin'"):
            T.notify(db, a["id"], "system", f"Duplicate clean-up: {summary}", "/admin/jobs")
    return summary + " · " + _json.dumps(res)[:3500]


@handler("merge_duplicates")
def merge_duplicates(db, payload) -> str:
    """Once, started by an admin: same person with two records on the same side - fold the extras in (dry first)."""
    import json as _json

    from .domain import switch_side
    actor = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (int(payload.get("actor_id") or 0),)) or db.one(
        "SELECT * FROM users WHERE role = 'super_admin' AND is_active = 1 ORDER BY id LIMIT 1")
    dry = bool(payload.get("dry", True))
    res = switch_side.merge_duplicates(db, actor, dry=dry)
    summary = (f"{'Would merge' if dry else 'Merged'} {len(res['merged'])} duplicate records of {res['people']} "
               f"people; left for review {len(res['left_for_review'])}")
    if not dry:
        for a in db.all("SELECT id FROM users WHERE is_active = 1 AND role = 'super_admin'"):
            T.notify(db, a["id"], "system", f"Duplicate clean-up: {summary}", "/admin/jobs")
    return summary + " · " + _json.dumps(res)[:3500]


@handler("noop")
def noop(db, payload) -> str:
    if payload.get("fail"):
        raise RuntimeError("requested failure")
    return "ok"
