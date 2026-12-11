"""My board: each person's work as a simple kanban — New for you · Overdue · Today · Tomorrow · Later · Done today.

Cards come from three places so nothing is missed:
- tasks assigned to the person (salon owners, buyers & investors, others, matches …),
- Academy leads where they are the counsellor and a follow-up is set,
- Staff candidates where they are the recruiter and a follow-up is set.
Moving a card between Today / Tomorrow / Later changes its due date; moving a task to Done completes it (with a
one-line outcome, and a next step when the record would otherwise have none).
"""
from __future__ import annotations

from datetime import datetime, timedelta

from ..permissions import user_can
from ..timeutil import IST, ist_day_bounds, now_iso, now_utc, parse_iso, to_iso
from . import tasks as T
from .errors import PermissionDenied, ValidationError

COLUMNS = [("new", "New for you"), ("overdue", "Overdue"), ("today", "Today"), ("tomorrow", "Tomorrow"),
           ("later", "Later"), ("done", "Done today")]
MOVABLE = ("today", "tomorrow", "later", "done")
SHOW = 50          # cards drawn per column (the most urgent first); the rest are counted and linked

KIND = {"seller": ("Salon owner", "seller"), "buyer": ("Buyer / investor", "buyer"),
        "academy_lead": ("Academy", "academy"), "staff_candidate": ("Staff", "staff"), "inquiry": ("Other", "other"),
        None: ("Task", "task")}
ACADEMY_CLOSED = ("enrolled", "lost")
STAFF_CLOSED = ("placed", "not_fit")

TASK_SQL = (
    "SELECT t.id, t.title, t.task_type, t.priority, t.due_at, t.entity_type, t.entity_id, t.status, t.completed_at, "
    "t.outcome, t.assignee_id, o.kind AS opp_kind, o.ref_code, o.stage AS opp_stage, c.full_name AS contact_name, "
    "c.phone_normalized AS phone, c.do_not_contact, b.name AS salon_name, q.full_name AS inq_name, "
    "q.phone_normalized AS inq_phone, q.ref_code AS inq_ref "
    "FROM tasks t LEFT JOIN opportunities o ON t.entity_type = 'opportunity' AND o.id = t.entity_id "
    "LEFT JOIN contacts c ON c.id = o.contact_id LEFT JOIN salon_businesses b ON b.id = o.business_id "
    "LEFT JOIN inquiries q ON t.entity_type = 'inquiry' AND q.id = t.entity_id ")


def _bounds():
    """IST day edges as UTC ISO strings: start of today, start of tomorrow, start of the day after."""
    start, end = ist_day_bounds()
    d2 = to_iso(parse_iso(end) + timedelta(days=1))
    return start, end, d2


def column_for(due: str | None, now: str, end: str, d2: str) -> str:
    if not due:
        return "later"
    if due < now:
        return "overdue"
    if due < end:
        return "today"
    if due < d2:
        return "tomorrow"
    return "later"


def _task_card(t: dict) -> dict:
    if t["entity_type"] == "opportunity":
        kind = t["opp_kind"]
        name = t["salon_name"] or t["contact_name"]
        url = f"/{'sellers' if kind == 'seller' else 'buyers'}/{t['entity_id']}"
        sub = " · ".join(x for x in (t["ref_code"], t["contact_name"] if t["salon_name"] else None) if x)
        phone = None if t["do_not_contact"] else t["phone"]
    elif t["entity_type"] == "inquiry":
        kind, name, url, sub, phone = "inquiry", t["inq_name"], f"/others/{t['entity_id']}", t["inq_ref"], t["inq_phone"]
    else:
        kind, name, url, sub, phone = None, None, f"/tasks/{t['id']}", None, None
    label, tone = KIND.get(kind, KIND[None])
    return {"key": f"task-{t['id']}", "type": "task", "id": t["id"], "title": t["title"], "name": name,
            "sub": sub, "url": url, "task_url": f"/tasks/{t['id']}", "kind_label": label, "tone": tone,
            "due": t["due_at"], "priority": t["priority"], "phone": phone, "opp_id": t["entity_id"]
            if t["entity_type"] == "opportunity" else None, "entity": t["entity_type"], "eid": t["entity_id"],
            "outcome": t.get("outcome"), "done_at": t.get("completed_at"),
            "hot": t["priority"] in ("urgent", "high")}


def _follow_card(r: dict, ent: str) -> dict:
    label, tone = KIND[ent]
    url = f"/academy/{r['id']}" if ent == "academy_lead" else f"/staff/candidates/{r['id']}"
    what = r.get("course_name") or r.get("course_text") if ent == "academy_lead" else r.get("role_label")
    return {"key": f"{ent}-{r['id']}", "type": ent, "id": r["id"], "title": "Follow up" + (f" — {what}" if what
                                                                                             else ""),
            "name": r["full_name"], "sub": " · ".join(x for x in (r.get("ref_code"), r.get("stage_label")) if x),
            "url": url, "task_url": url + "#call", "kind_label": label, "tone": tone, "due": r["next_follow_up_at"],
            "priority": "high" if r.get("temperature") == "hot" else "normal", "phone": r.get("phone_normalized"),
            "opp_id": None, "entity": ent, "eid": r["id"], "hot": r.get("temperature") == "hot"}


def _new_for_you(db, uid: int, since: str) -> list[dict]:
    """Things that arrived for the person and aren't a dated task yet: chats waiting, forms to review, records
    passed to them. Each is one card that opens where the work is."""
    out = []
    unread = db.scalar("SELECT COUNT(*) FROM conversations WHERE status = 'open' AND unread > 0 AND assigned_to = ?",
                       (uid,)) or 0
    if unread:
        out.append({"key": "chats", "type": "link", "title": f"{unread} WhatsApp chat{'s' if unread > 1 else ''} "
                    "waiting for your reply", "name": None, "sub": "Replies are free for 24 hours", "url":
                    "/inbox/?q=mine", "kind_label": "WhatsApp", "tone": "wa", "hot": True})
    forms = db.scalar("SELECT COUNT(*) FROM form_submissions s JOIN opportunities o ON o.id = s.opportunity_id "
                      "WHERE s.status = 'submitted' AND o.primary_owner_id = ?", (uid,)) or 0
    if forms:
        out.append({"key": "forms", "type": "link", "title": f"{forms} filled form{'s' if forms > 1 else ''} to "
                    "review", "sub": "Check the answers and move the lead on", "url": "/forms/", "kind_label": "Forms",
                    "tone": "task", "hot": False, "name": None})
    for p in db.all(
            "SELECT o.id, o.kind, o.ref_code, c.full_name AS contact_name, b.name AS salon_name, a.at, "
            "u.full_name AS by_name FROM activities a JOIN opportunities o ON o.id = a.entity_id "
            "JOIN contacts c ON c.id = o.contact_id LEFT JOIN salon_businesses b ON b.id = o.business_id "
            "LEFT JOIN users u ON u.id = a.actor_id WHERE a.entity_type = 'opportunity' AND a.kind = 'assignment' "
            "AND a.at >= ? AND a.actor_id <> ? AND o.primary_owner_id = ? AND o.status <> 'closed' "
            "ORDER BY a.at DESC LIMIT 8", (since, uid, uid)):
        label, tone = KIND.get(p["kind"], KIND[None])
        out.append({"key": f"passed-{p['id']}", "type": "link", "title": f"Passed to you by {p['by_name'] or 'a '
                    'colleague'}", "name": p["salon_name"] or p["contact_name"], "sub": p["ref_code"],
                    "url": f"/{'sellers' if p['kind'] == 'seller' else 'buyers'}/{p['id']}", "kind_label": label,
                    "tone": tone, "hot": False, "due": p["at"]})
    return out


def _safe(db, sql, p):
    try:
        return db.all(sql, p)
    except Exception:  # noqa: BLE001 — a module not migrated yet never breaks the board
        return []


def board(db, uid: int) -> dict:
    now = now_iso()
    start, end, d2 = _bounds()
    cols = {k: [] for k, _ in COLUMNS}
    for t in db.all(TASK_SQL + "WHERE t.status = 'open' AND t.assignee_id = ?", (uid,)):
        c = _task_card(t)
        cols[column_for(t["due_at"], now, end, d2)].append(c)
    from . import academy as A
    from . import staff as ST
    for r in _safe(db, "SELECT l.*, co.name AS course_name FROM academy_leads l LEFT JOIN academy_courses co ON "
                       "co.id = l.course_id WHERE l.counsellor_id = ? AND l.stage NOT IN (?, ?) AND "
                       "l.next_follow_up_at IS NOT NULL", (uid, *ACADEMY_CLOSED)):
        r["stage_label"] = A.STAGE_LABELS.get(r["stage"], r["stage"])
        cols[column_for(r["next_follow_up_at"], now, end, d2)].append(_follow_card(r, "academy_lead"))
    for r in _safe(db, "SELECT * FROM staff_candidates WHERE recruiter_id = ? AND stage NOT IN (?, ?) AND "
                       "next_follow_up_at IS NOT NULL", (uid, *STAFF_CLOSED)):
        r["stage_label"] = ST.STAGE_LABELS.get(r["stage"], r["stage"])
        r["role_label"] = dict(ST.ROLES).get(r.get("role")) or r.get("role_text") or r.get("role")
        cols[column_for(r["next_follow_up_at"], now, end, d2)].append(_follow_card(r, "staff_candidate"))
    rank = {"urgent": 0, "high": 1, "normal": 2, "low": 3}
    for k in ("overdue", "today", "tomorrow", "later"):
        cols[k].sort(key=lambda c: (not c["hot"], rank.get(c["priority"], 2), c["due"] or "9999"))
    cols["new"] = _new_for_you(db, uid, to_iso(now_utc() - timedelta(days=3)))
    cols["done"] = [_task_card(t) for t in db.all(TASK_SQL + "WHERE t.status = 'done' AND t.completed_by = ? AND "
                                                    "t.completed_at >= ? ORDER BY t.completed_at DESC LIMIT 30",
                                                    (uid, start))]
    counts = {k: len(v) for k, v in cols.items()}
    return {"columns": [{"key": k, "label": lbl, "cards": cols[k][:SHOW], "more": max(counts[k] - SHOW, 0)}
                        for k, lbl in COLUMNS], "counts": counts}


def team_summary(db) -> list[dict]:
    """For team leads: one line per person — overdue, today, done today — to open their board."""
    now = now_iso()
    start, end, _ = _bounds()
    rows = db.all("SELECT u.id, u.full_name, u.role, "
                  "(SELECT COUNT(*) FROM tasks t WHERE t.assignee_id = u.id AND t.status = 'open' AND t.due_at < ?) "
                  "AS overdue, (SELECT COUNT(*) FROM tasks t WHERE t.assignee_id = u.id AND t.status = 'open' AND "
                  "t.due_at >= ? AND t.due_at < ?) AS today, (SELECT COUNT(*) FROM tasks t WHERE t.completed_by = "
                  "u.id AND t.status = 'done' AND t.completed_at >= ?) AS done FROM users u WHERE u.is_active = 1 "
                  "AND u.role IN ('team_member', 'team_lead', 'super_admin') ORDER BY u.full_name",
                  (now, now, end, start))
    return rows


LEADS = ("super_admin", "team_lead")


def can_view(db, viewer: dict, uid: int) -> bool:
    """Your own board always; team leads and admins can open anyone's."""
    return uid == viewer["id"] or viewer.get("role") in LEADS


def _when(to: str) -> str:
    """The due time a card gets when dropped in a column: keeps it simple and predictable for the team."""
    today = datetime.now(IST)
    if to == "today":
        t = today + timedelta(hours=1)
        if t.date() != today.date():
            t = today.replace(hour=23, minute=0)
        return to_iso(t.replace(second=0, microsecond=0))
    days = 1 if to == "tomorrow" else 3
    t = (today + timedelta(days=days)).replace(hour=10, minute=30, second=0, microsecond=0)
    return to_iso(t)


def move(db, actor: dict, card_type: str, cid: int, to: str, outcome: str | None = None,
         next_title: str | None = None, next_due: str | None = None) -> dict:
    """Drag-and-drop on the board. Returns {ok, column, due}."""
    from .. import audit
    if to not in MOVABLE:
        raise ValidationError({"to": "That column can't take cards."})
    if card_type == "task":
        task = db.one("SELECT * FROM tasks WHERE id = ?", (cid,))
        if not task or task["status"] != "open":
            raise ValidationError({"task": "This task is already closed — reload the board."})
        if not T.can_act_on_task(db, actor, task):
            raise PermissionDenied("task.update_others")
        if to == "done":
            T.complete_task(db, actor, cid, outcome or "", next_title, next_due)
            return {"ok": True, "column": "done", "due": None}
        due = _when(to)
        with db:
            db.update("tasks", cid, {"due_at": due, "updated_at": now_iso()})
            T._task_event(db, cid, "rescheduled", actor["id"], f"moved to {to} on the board")
            T.refresh_next_action(db, task["entity_type"], task["entity_id"])
        return {"ok": True, "column": to, "due": due}
    if card_type in ("academy_lead", "staff_candidate"):
        if to == "done":
            raise ValidationError({"to": "Log the call on the record — it sets the next follow-up."})
        table, owner = ("academy_leads", "counsellor_id") if card_type == "academy_lead" else \
            ("staff_candidates", "recruiter_id")
        row = db.one(f"SELECT * FROM {table} WHERE id = ?", (cid,))
        if not row:
            raise ValidationError({"card": "Not found — reload the board."})
        if row[owner] != actor["id"] and not user_can(db, actor, "crm.assign"):
            raise PermissionDenied("crm.assign")
        due = _when(to)
        with db:
            db.update(table, cid, {"next_follow_up_at": due, "updated_at": now_iso()})
            T.add_activity(db, actor["id"], card_type, cid, "note",
                           f"Follow-up moved to {to} ({parse_iso(due).astimezone(IST).strftime('%a %d %b, %I:%M %p')})")
        audit.record(db, actor["id"], "board.move", card_type, cid, {"to": to})
        return {"ok": True, "column": to, "due": due}
    raise ValidationError({"card": "This card can't be moved."})
