"""My Day, Team Command Center, search, notifications, field dictionary."""
from flask import Blueprint, g, redirect, render_template, request, url_for

from ..db import get_db
from ..domain import progress as P
from ..domain import tasks as T
from ..domain.buyers import STAGE_LABELS as BUYER_STAGE_LABELS
from ..domain.sellers import STAGE_LABELS as SELLER_STAGE_LABELS
from ..permissions import user_can
from ..security import login_required, require, safe_next
from datetime import timedelta

from ..timeutil import ist_day_bounds, now_iso, now_utc, to_iso

bp = Blueprint("main", __name__)

# Shared screens list sellers and buyers together; stage codes like 'new' mean the same in both funnels.
STAGE_LABELS = {**SELLER_STAGE_LABELS, **BUYER_STAGE_LABELS, "moved": "Moved to the other side"}

TASK_SELECT = (
    "SELECT t.*, u.full_name AS assignee_name, o.ref_code, o.id AS opp_id, o.kind AS opp_kind, "
    "c.full_name AS contact_name, b.name AS salon_name, o.stage AS opp_stage, o.status AS opp_status, "
    "COALESCE(o.lead_created_at, o.created_at) AS lead_at, o.first_contact_at AS opp_first_contact_at "
    "FROM tasks t LEFT JOIN users u ON u.id = t.assignee_id "
    "LEFT JOIN opportunities o ON t.entity_type = 'opportunity' AND o.id = t.entity_id "
    "LEFT JOIN contacts c ON c.id = o.contact_id LEFT JOIN salon_businesses b ON b.id = o.business_id ")


def _sort(tasks):
    return sorted(tasks, key=lambda t: (t["due_at"] is None, T.PRIORITY_RANK.get(t["priority"], 9), t["due_at"] or ""))


@bp.route("/")
@login_required
def my_day():
    from ..domain import features as _FT
    if (_FT.is_on(get_db(), "simple_mode") and not request.args.get("view") and request.args.get("full") != "1"
            and user_can(get_db(), g.user, "crm.view")):
        return redirect(url_for("simple.index"))          # Simple mode: everyone starts on My leads
    view = request.args.get("view") or request.cookies.get("day_view") or "board"
    if view == "board":
        resp = _my_board()
    else:
        resp = _my_day_list()
    if request.args.get("view") in ("board", "list"):
        from flask import make_response
        resp = make_response(resp)
        resp.set_cookie("day_view", request.args["view"], max_age=365 * 86400, samesite="Lax")
    return resp


def _my_board():
    """Kanban: the person's work by when it is due. Team leads can open anyone's board."""
    from flask import abort
    from ..domain import board as BD
    from ..domain import dashboard as DB
    from ..domain import worklog as WL
    from ..domain import matching as MM
    db = get_db()
    who = request.args.get("who", type=int) or g.user["id"]
    if not BD.can_view(db, g.user, who):
        abort(403)
    person = db.one("SELECT id, full_name, role FROM users WHERE id = ?", (who,))
    if not person:
        abort(404)
    is_lead = g.user["role"] in BD.LEADS
    data = BD.board(db, who)
    colleagues = db.all("SELECT id, full_name FROM users WHERE is_active = 1 AND id <> ? AND role IN "
                        "('team_member', 'team_lead', 'super_admin') ORDER BY full_name", (g.user["id"],))
    notes = db.all("SELECT * FROM notifications WHERE user_id = ? AND read_at IS NULL ORDER BY created_at DESC LIMIT 8",
                   (g.user["id"],))
    people = db.all("SELECT id, full_name FROM users WHERE is_active = 1 AND role IN "
                    "('team_member', 'team_lead', 'super_admin') ORDER BY full_name")
    gave_open = db.scalar("SELECT COUNT(*) FROM tasks WHERE creator_id = ? AND assignee_id <> ? AND status = 'open' "
                          "AND task_type IN ('other', 'visit')", (g.user["id"], g.user["id"]))
    no_next = db.all("SELECT o.*, c.full_name AS contact_name, b.name AS salon_name FROM opportunities o "
                     "JOIN contacts c ON c.id = o.contact_id LEFT JOIN salon_businesses b ON b.id = o.business_id "
                     "WHERE o.primary_owner_id = ? AND o.status IN ('active','holding') AND NOT EXISTS "
                     "(SELECT 1 FROM tasks t WHERE t.entity_type = 'opportunity' AND t.entity_id = o.id "
                     "AND t.status = 'open')", (who,))
    from ..domain import saved_searches as SSR
    return render_template("my_board.html", b=data, person=person, own=who == g.user["id"], is_lead=is_lead,
                           no_next=no_next, STAGE_LABELS=STAGE_LABELS,
                           stuck=P.stuck(db, owner_id=who, limit=10) if g.user["role"] != "finance" else [],
                           saved_new=[s for s in SSR.mine(db, g.user["id"]) if s["new"]][:4]
                           if who == g.user["id"] else [],
                           team=BD.team_summary(db) if is_lead else [], targets=WL.progress(db, g.user)
                           if who == g.user["id"] else [], nums=DB.numbers(db, [who]), colleagues=colleagues,
                           alerts=notes, people=people, gave_open=gave_open, match_tiles=[t for t in MM.my_tiles(db, who) if t.get("count")]
                           if g.user["role"] != "finance" else [])


@bp.route("/board/move", methods=["POST"])
@login_required
def board_move():
    """Drag-and-drop (JSON) or the card's buttons (form): move a card to Today / Tomorrow / Later / Done."""
    from flask import flash, jsonify
    from ..domain import board as BD
    from ..domain.errors import PermissionDenied, ValidationError
    from ..timeutil import parse_local_input
    db = get_db()
    f = request.get_json(silent=True) or request.form
    wants_json = request.is_json
    try:
        res = BD.move(db, g.user, f.get("type") or "task", int(f.get("id") or 0), f.get("to") or "",
                      f.get("outcome"), f.get("next_title"), parse_local_input(f.get("next_due")))
        if wants_json:
            return jsonify(res)
        flash("Done. Nice work." if res["column"] == "done" else f"Moved to {res['column']}.", "ok")
    except ValidationError as e:
        msg = " ".join(str(v) for v in (e.errors.values() if isinstance(e.errors, dict) else [e.errors]))
        need_next = isinstance(e.errors, dict) and "next_title" in e.errors
        if wants_json:
            return jsonify({"ok": False, "error": msg, "need_next": need_next,
                            "need_outcome": isinstance(e.errors, dict) and "outcome" in e.errors}), 400
        flash(msg, "error")
    except PermissionDenied:
        if wants_json:
            return jsonify({"ok": False, "error": "You can't move someone else's card."}), 403
        flash("You can't move someone else's card.", "error")
    return redirect(safe_next(f.get("back") or "", url_for("main.my_day")))


def _my_day_list():
    db = get_db()
    now = now_iso()
    day_start, day_end = ist_day_bounds()
    mine = db.all(TASK_SELECT + "WHERE t.status = 'open' AND t.assignee_id = ?", (g.user["id"],))
    for t in mine:
        t["why"] = T.priority_reason(t, now, day_end)
    side = g.user.get("team") if g.user.get("team") in ("seller", "buyer") else None   # their priority side

    def first_mine(rows):
        """Their own side (and tasks not about a lead) first; the other side after, still theirs to do."""
        return ([t for t in rows if not side or t.get("opp_kind") in (None, side)],
                [t for t in rows if side and t.get("opp_kind") not in (None, side)])
    overdue, overdue_other = first_mine(_sort([t for t in mine if t["due_at"] and t["due_at"] < now]))
    today, today_other = first_mine(_sort([t for t in mine if t["due_at"] and now <= t["due_at"] < day_end]))
    upcoming = _sort([t for t in mine if not t["due_at"] or t["due_at"] >= day_end])
    upcoming = (first_mine(upcoming)[0] + first_mine(upcoming)[1])[:15]
    # team members first (the suggested person for a lead is the one on its side, else the first team member)
    colleagues = db.all("SELECT id, full_name, team FROM users WHERE is_active = 1 AND id <> ? AND role IN "
                        "('team_member', 'team_lead', 'super_admin') ORDER BY CASE WHEN role = 'super_admin' THEN 1 "
                        "ELSE 0 END, full_name", (g.user["id"],))
    people = db.all("SELECT id, full_name FROM users WHERE is_active = 1 AND role IN "
                    "('team_member', 'team_lead', 'super_admin') ORDER BY full_name")
    passed_to_me = db.all(
        "SELECT a.body, a.at, u.full_name AS actor_name, o.id, o.kind, o.ref_code, c.full_name AS contact_name, "
        "b.name AS salon_name FROM activities a JOIN opportunities o ON o.id = a.entity_id "
        "JOIN contacts c ON c.id = o.contact_id LEFT JOIN salon_businesses b ON b.id = o.business_id "
        "LEFT JOIN users u ON u.id = a.actor_id WHERE a.entity_type = 'opportunity' AND a.kind = 'assignment' "
        "AND a.at >= ? AND a.actor_id <> ? AND o.primary_owner_id = ? AND o.status <> 'closed' "
        "ORDER BY a.at DESC LIMIT 10", (to_iso(now_utc() - timedelta(days=3)), g.user["id"], g.user["id"]))
    gave_open = db.scalar("SELECT COUNT(*) FROM tasks WHERE creator_id = ? AND assignee_id <> ? AND status = 'open' "
                          "AND task_type IN ('other', 'visit')", (g.user["id"], g.user["id"]))
    done_today = db.all(TASK_SELECT + "WHERE t.status = 'done' AND t.completed_by = ? AND t.completed_at >= ? "
                        "ORDER BY t.completed_at DESC", (g.user["id"], day_start))
    calls_today = db.scalar("SELECT COUNT(*) FROM activities WHERE actor_id = ? AND kind = 'call' AND at >= ?",
                            (g.user["id"], day_start))
    conversations = db.scalar("SELECT COUNT(*) FROM activities WHERE actor_id = ? AND kind = 'call' AND at >= ? "
                              "AND call_outcome IN ('connected','callback_requested')", (g.user["id"], day_start))
    no_next = db.all("SELECT o.*, c.full_name AS contact_name, b.name AS salon_name FROM opportunities o "
                     "JOIN contacts c ON c.id = o.contact_id LEFT JOIN salon_businesses b ON b.id = o.business_id "
                     "WHERE o.primary_owner_id = ? AND o.status IN ('active','holding') AND NOT EXISTS "
                     "(SELECT 1 FROM tasks t WHERE t.entity_type = 'opportunity' AND t.entity_id = o.id "
                     "AND t.status = 'open')", (g.user["id"],))
    notes = db.all("SELECT * FROM notifications WHERE user_id = ? AND read_at IS NULL ORDER BY created_at DESC LIMIT 8",
                   (g.user["id"],))
    from ..domain import matching as MM
    forms_waiting = db.scalar("SELECT COUNT(*) FROM form_submissions s JOIN opportunities o ON o.id = s.opportunity_id "
                              "WHERE s.status = 'submitted' AND o.primary_owner_id = ?", (g.user["id"],))
    from ..domain import saved_searches as SSR
    saved_new = [s for s in SSR.mine(db, g.user["id"]) if s["new"]][:4]
    from ..domain import worklog as WL
    targets = WL.progress(db, g.user)
    from ..domain import dashboard as DB
    me = [g.user["id"]]
    is_lead = g.user["role"] in ("super_admin", "team_lead")
    leads = DB.new_leads(db, DB.team_ids(db) if is_lead else me, 8)
    if side:
        leads.sort(key=lambda r: r["kind"] != side)       # stable: own side first, newest first within each
    return render_template("my_day.html", targets=targets, nums=DB.numbers(db, me),
                           new_leads=leads, leads_all=is_lead, side=side, overdue_other=overdue_other,
                           today_other=today_other, colleagues=colleagues, people=people, passed_to_me=passed_to_me,
                           gave_open=gave_open,
                           feed=DB.feed(db, me, 10),
                           team_rows=DB.team_rows(db) if is_lead else [],
                           team_nums=DB.numbers(db, DB.team_ids(db)) if is_lead else None, saved_new=saved_new, overdue=overdue, today=today, upcoming=upcoming, done_today=done_today,
                           calls_today=calls_today, conversations=conversations, no_next=no_next,
                           notifications=notes, STAGE_LABELS=STAGE_LABELS,
                           match_tiles=MM.my_tiles(db, g.user["id"]) if g.user["role"] != "finance" else [],
                           forms_waiting=forms_waiting,
                           stuck=P.stuck(db, owner_id=g.user["id"], limit=10) if g.user["role"] != "finance" else [],
                           unread_convs=db.scalar("SELECT COUNT(*) FROM conversations WHERE unread > 0 AND status = 'open' "
                                                  "AND (assigned_to = ? OR (assigned_to IS NULL AND ? = 1))",
                                                  (g.user["id"], 1 if g.user["role"] in ("super_admin", "team_lead") else 0)))


@bp.route("/team")
@require("crm.view")
def team_board():
    db = get_db()
    now = now_iso()
    day_start, day_end = ist_day_bounds()
    open_tasks = db.all(TASK_SELECT + "WHERE t.status = 'open'")
    who = request.args.get("who")
    shown = open_tasks if not who else [t for t in open_tasks if str(t["assignee_id"]) == who]
    for t in shown:
        t["why"] = T.priority_reason(t, now, day_end)
    overdue = _sort([t for t in shown if t["due_at"] and t["due_at"] < now])
    due_today = _sort([t for t in shown if t["due_at"] and now <= t["due_at"] < day_end])
    later = _sort([t for t in shown if not t["due_at"] or t["due_at"] >= day_end])
    exceptions = db.all("SELECT o.*, c.full_name AS contact_name, b.name AS salon_name, u.full_name AS owner_name "
                        "FROM opportunities o JOIN contacts c ON c.id = o.contact_id "
                        "LEFT JOIN salon_businesses b ON b.id = o.business_id LEFT JOIN users u ON u.id = o.primary_owner_id "
                        "WHERE o.status IN ('active','holding') AND NOT EXISTS (SELECT 1 FROM tasks t WHERE "
                        "t.entity_type = 'opportunity' AND t.entity_id = o.id AND t.status = 'open')")
    unowned = db.all("SELECT o.*, c.full_name AS contact_name, b.name AS salon_name FROM opportunities o "
                     "JOIN contacts c ON c.id = o.contact_id LEFT JOIN salon_businesses b ON b.id = o.business_id "
                     "WHERE o.status = 'active' AND o.primary_owner_id IS NULL")
    review_queue = db.all("SELECT o.id, o.ref_code, b.name AS salon_name, l.approval_state FROM seller_listings l "
                          "JOIN opportunities o ON o.id = l.opportunity_id JOIN salon_businesses b ON b.id = l.business_id "
                          "WHERE l.approval_state IN ('in_review','re_review_required') ORDER BY l.updated_at")
    buyer_queue = db.all("SELECT o.id, o.ref_code, c.full_name AS contact_name, m.funding_status, "
                         "m.criteria_reviewed_version, m.data_version FROM buyer_mandates m "
                         "JOIN opportunities o ON o.id = m.opportunity_id JOIN contacts c ON c.id = o.contact_id "
                         "WHERE o.status = 'active' AND (m.funding_status = 'evidence_requested' OR "
                         "(m.criteria_reviewed_version IS NOT NULL AND m.criteria_reviewed_version <> m.data_version) "
                         "OR o.stage IN ('form_received','funding_review')) ORDER BY o.updated_at")
    dup_open = db.scalar("SELECT COUNT(*) FROM duplicate_reviews WHERE status = 'open'")
    from ..domain import matching as MM
    allq = MM.queue_counts(db)
    match_counts = {k: allq[k] for k in ("new", "info", "near", "consent", "ready", "stale")}
    top_matches = MM.attach_open_tasks(db, db.all(MM.CAND_SELECT_LIGHT + "WHERE " + MM.ACTIVE_WHERE + " AND mc.suppressed = 0 "
                                                  "AND mc.outcome IN ('ready','near') ORDER BY mc.rank_score DESC LIMIT 5"))
    return render_template("team.html", overdue=overdue, due_today=due_today, later=later,
                           exceptions=exceptions, unowned=unowned, review_queue=review_queue, buyer_queue=buyer_queue, dup_open=dup_open,
                           match_counts=match_counts, top_matches=top_matches, MQ=MM.QUEUES,
                           workload=P.workload(db), stuck=P.stuck(db, limit=40),
                           who=who, STAGE_LABELS=STAGE_LABELS,
                           people=db.all("SELECT id, full_name FROM users WHERE is_active = 1 AND role IN "
                                         "('team_member', 'team_lead', 'super_admin') ORDER BY full_name"),
                           gave_open=db.scalar("SELECT COUNT(*) FROM tasks WHERE creator_id = ? AND assignee_id <> ? "
                                               "AND status = 'open' AND task_type IN ('other', 'visit')",
                                               (g.user["id"], g.user["id"])))


@bp.route("/search")
@require("crm.view")
def search():
    q = (request.args.get("q") or "").strip()
    results = []
    if len(q) >= 2:
        db = get_db()
        digits = "".join(ch for ch in q if ch.isdigit())
        like = f"%{q.lower()}%"
        params = [like, like, like, like, like]
        phone_clause = ""
        if len(digits) >= 4:
            phone_clause = " OR c.phone_normalized LIKE ? OR c.alt_phone_normalized LIKE ?"
            params += [f"%{digits[-10:]}%", f"%{digits[-10:]}%"]
        results = db.all(
            "SELECT o.id, o.ref_code, o.kind, o.stage, o.status, c.full_name AS contact_name, c.phone_normalized, "
            "b.name AS salon_name, COALESCE(b.locality, c.locality) AS locality, COALESCE(b.city, c.city) AS city, "
            "u.full_name AS owner_name FROM opportunities o "
            "JOIN contacts c ON c.id = o.contact_id LEFT JOIN salon_businesses b ON b.id = o.business_id "
            "LEFT JOIN users u ON u.id = o.primary_owner_id WHERE lower(c.full_name) LIKE ? OR lower(b.name) LIKE ? "
            "OR lower(b.locality) LIKE ? OR lower(o.ref_code) LIKE ? OR lower(b.city) LIKE ?" + phone_clause +
            " ORDER BY o.updated_at DESC LIMIT 50", params)
        # Academy learners and Staff candidates too: name, mobile, area, ref
        from ..domain import academy as AC
        from ..domain import staff as ST
        dl = f"%{digits[-10:]}%" if len(digits) >= 4 else "~nomatch~"
        people = db.all("SELECT 'academy' AS kind, id, ref_code, full_name, phone_normalized, city AS place, stage FROM "
                        "academy_leads WHERE LOWER(full_name) LIKE ? OR LOWER(COALESCE(ref_code, '')) LIKE ? OR "
                        "phone_normalized LIKE ? UNION ALL SELECT 'staff', id, ref_code, full_name, phone_normalized, "
                        "COALESCE(area, current_location, city), stage FROM staff_candidates WHERE LOWER(full_name) LIKE ? "
                        "OR LOWER(COALESCE(ref_code, '')) LIKE ? OR phone_normalized LIKE ? OR LOWER(COALESCE(area, "
                        "current_location, '')) LIKE ? LIMIT 60", (like, like, dl, like, like, dl, like))
        for p in people:
            p["stage_label"] = (AC.STAGE_LABELS if p["kind"] == "academy" else ST.STAGE_LABELS).get(p["stage"], p["stage"])
    else:
        people = []
    return render_template("search.html", q=q, results=results, people=people, STAGE_LABELS=STAGE_LABELS)


@bp.route("/notifications/read", methods=["POST"])
@login_required
def notifications_read():
    get_db().execute("UPDATE notifications SET read_at = ? WHERE user_id = ? AND read_at IS NULL",
                     (now_iso(), g.user["id"]))
    return redirect(safe_next(request.referrer, url_for("main.my_day")))


@bp.route("/dictionary")
@require("crm.view")
def dictionary():
    return render_template("dictionary.html")


@bp.route("/planned/<module>")
@login_required
def planned(module):
    shipped = {"buyers": "buyers.index", "forms": "forms.inbox", "match": "matches.desk", "deals": "deals.index",
               "inbox": "inbox.index", "reports": "reports.index"}
    if module in shipped:
        return redirect(url_for(shipped[module]))
    names = {"match": ("Match Desk", "Milestone 5"),
             "forms": ("Forms & Data Requests", "Milestone 4"), "inbox": ("WhatsApp Team Inbox", "Milestone 7"),
             "deals": ("Deals / Workrooms", "Milestone 6"), "reports": ("Reports", "Milestone 7")}
    if module not in names:
        return redirect(url_for("main.my_day"))
    return render_template("planned.html", name=names[module][0], milestone=names[module][1])


LEGAL_UPDATED = "28 November 2026"


def _legal(template):
    """Public pages (no sign-in): the privacy policy and how to delete your data — linked from Meta's app settings,
    the sign-in page and every customer form."""
    from flask import make_response
    resp = make_response(render_template(template, updated=LEGAL_UPDATED, lang="en", LANGS=None, _=lambda s: s))
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@bp.route("/privacy")
def privacy():
    return _legal("public/privacy.html")


@bp.route("/data-deletion")
def data_deletion():
    return _legal("public/data_deletion.html")


@bp.route("/m/<tok>")
def offer_deck(tok):
    """The investor's personal link to the Franchise & Partnership Models: noted on their record, then the PDF."""
    from flask import current_app, send_from_directory

    from ..domain import offer as OF
    oid = OF.opp_from_token(tok)
    if oid:
        try:
            OF.mark_opened(get_db(), oid)
        except Exception:  # noqa: BLE001 — the investor always gets the deck
            pass
    resp = send_from_directory(current_app.static_folder, OF.DECK_FILE, mimetype="application/pdf",
                               download_name=OF.DECK_NAME, as_attachment=False)
    resp.headers["Cache-Control"] = "private, max-age=300"
    resp.headers["X-Robots-Tag"] = "noindex"
    return resp


@bp.route("/franchise-models")
def franchise_models():
    """The same deck without tracking - for WhatsApp groups, ads and the website."""
    return redirect(url_for("static", filename="brand/salon-shastra-franchise-models.pdf"))


@bp.route("/healthz")
def healthz():
    """Uptime check for monitoring. Reveals no business data."""
    from flask import jsonify
    import time as _t
    db = get_db()
    try:
        db.execute("SELECT 1").fetchone()
        t0 = _t.perf_counter()
        for _ in range(3):
            db.execute("SELECT 1").fetchone()   # straight to the database (not the per-page memory)
        db_ms = round((_t.perf_counter() - t0) * 1000 / 3, 1)   # one round trip to the database
        version = db.scalar("SELECT max(version) FROM schema_migrations")
        dead = db.scalar("SELECT COUNT(*) FROM jobs WHERE status = 'dead'")
        stale = db.scalar("SELECT COUNT(*) FROM jobs WHERE status = 'queued' AND run_after < ?",
                          (to_iso(now_utc() - timedelta(minutes=30)),))
    except Exception:  # noqa: BLE001
        return jsonify({"status": "error", "db": "unreachable"}), 503
    # 200 whenever the app and its database answer: a job backlog (e.g. the outside scheduler stopped calling
    # /internal/tick) shows as "degraded" in the body, but must never fail Render's health check — that would stop
    # every deploy, including the one that fixes it.
    return jsonify({"status": "ok" if stale == 0 else "degraded", "db": "ok", "schema": version,
                    "jobs_dead": dead, "jobs_backlog_30m": stale, "db_ms": db_ms, "where": _where(), "files_key": _files_key_state(db)}), 200


def _files_key_state(db) -> str:
    """ok / missing / invalid / old-secrets — whether saved secrets can be opened. Never the key itself."""
    try:
        from .. import files
        from .. import integrations as IG
        prob = files.key_problem()
        if prob:
            import hashlib
            k = files._clean_key()
            # why, plus a 6-character fingerprint to compare with the intended key (cannot be turned back into it)
            try:
                files._fernet()
                err = ""
            except Exception as e:  # noqa: BLE001 — the library's own words (never contain the key)
                err = f"; error {type(e).__name__}: {str(e)[:120]}"
            return f"invalid ({prob}; length {len(k)}; fp {hashlib.sha256(k.encode()).hexdigest()[:6]}{err})"
        if not files.uploads_enabled():
            return "missing"
        return "old-secrets" if IG.secrets_unreadable(db) else "ok"
    except Exception:  # noqa: BLE001
        return "error"


_WHERE: list = []


def _where() -> str:
    """The Cloudflare data centre this app machine reaches the internet from (looked up once, for speed checks)."""
    if not _WHERE:
        import os
        import urllib.request
        val = "local"
        if os.environ.get("DATABASE_URL", "").startswith("postgres"):
            try:
                with urllib.request.urlopen("https://www.cloudflare.com/cdn-cgi/trace", timeout=3) as r:
                    kv = dict(x.split("=", 1) for x in r.read().decode().splitlines() if "=" in x)
                val = f"{kv.get('colo', '?')} ({kv.get('loc', '?')})"
            except Exception:  # noqa: BLE001
                val = "unknown"
        _WHERE.append(val)
    return _WHERE[0]


@bp.route("/me/digest", methods=["POST"])
@login_required
def digest_toggle():
    on = 1 if request.form.get("on") == "1" else 0
    get_db().execute("UPDATE users SET digest_opt_in = ? WHERE id = ?", (on, g.user["id"]))
    from flask import flash
    flash("Morning e-mail summary " + ("on." if on else "off."), "ok")
    return redirect(url_for("main.my_day"))


@bp.route("/me/digest/preview")
@login_required
def digest_preview():
    from ..domain import digests
    subject, body = digests.build(get_db(), g.user)
    return render_template("digest_preview.html", subject=subject, body=body)


# -- Push notifications (phone / computer alerts) ---------------------------------------------------------------------
@bp.route("/me/notifications", methods=["GET", "POST"])
@login_required
def notification_settings():
    from flask import flash

    from ..domain import push as PU
    db = get_db()
    if request.method == "POST":
        PU.save_prefs(db, g.user["id"], request.form.getlist("on"))
        flash("Saved. You'll be alerted only for what is ticked.", "ok")
        return redirect(url_for("main.notification_settings"))
    is_admin = user_can(db, g.user, "users.manage")      # team screenshots alert is only for admins
    cats = [c for c in PU.CATEGORIES if is_admin or c[0] != "team_work"]
    return render_template("me_notifications.html", prefs=PU.prefs(db, g.user["id"]), cats=cats,
                           devices=PU.devices(db, g.user["id"]))


@bp.route("/me/push/key")
@login_required
def push_key():
    from flask import jsonify

    from ..domain import push as PU
    return jsonify({"key": PU.keys(get_db())[1]})


@bp.route("/me/push/subscribe", methods=["POST"])
@login_required
def push_subscribe():
    from flask import jsonify

    from ..domain import push as PU
    data = request.get_json(silent=True) or {}
    try:
        PU.subscribe(get_db(), g.user["id"], data.get("subscription") or {}, data.get("device") or "")
    except ValueError:
        return jsonify({"ok": False}), 400
    return jsonify({"ok": True})


@bp.route("/me/push/unsubscribe", methods=["POST"])
@login_required
def push_unsubscribe():
    from flask import jsonify

    from ..domain import push as PU
    data = request.get_json(silent=True) or {}
    endpoint = data.get("endpoint") or request.form.get("endpoint")
    PU.unsubscribe(get_db(), g.user["id"], endpoint or None)
    if request.is_json:
        return jsonify({"ok": True})
    from flask import flash
    flash("Alerts switched off on " + ("that device." if endpoint else "all your devices."), "ok")
    return redirect(url_for("main.notification_settings"))


@bp.route("/me/push/test", methods=["POST"])
@login_required
def push_test():
    from flask import flash

    from ..domain import push as PU
    db = get_db()
    db.insert("notifications", {"user_id": g.user["id"], "kind": "push_test", "created_at": now_iso(),
                                "title": "Test alert: notifications are working on this device.",
                                "link": url_for("main.notification_settings")})   # sent below, at once
    n = PU.send_now(db, g.user["id"], force=True)
    flash(f"Test sent to {n} device{'s' if n != 1 else ''}. It should arrive within a few seconds." if n else
          "No device took the test. Press “Turn on alerts on this device” first.", "ok" if n else "warn")
    return redirect(url_for("main.notification_settings"))


@bp.route("/me/push/latest")
@login_required
def push_latest():
    """Asked by the phone when a push wakes it: what to show. (The push itself carries no data.)"""
    from flask import jsonify

    from ..domain import push as PU
    return jsonify(PU.latest(get_db(), g.user["id"]))
