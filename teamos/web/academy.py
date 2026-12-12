"""Academy pages: the counsellor's call queue and dashboard, learners, one learner (script, call log, fees,
enrolment), courses & batches, and imports from Excel / Google Sheets."""
from __future__ import annotations

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from ..db import get_db
from ..domain import academy as A
from ..domain import academy_import as AI
from ..domain import broadcast as BC
from ..domain.errors import ValidationError
from ..permissions import user_can
from ..security import require

bp = Blueprint("academy", __name__, url_prefix="/academy")


def _msg(e):
    return " ".join(str(v) for v in e.errors.values()) if isinstance(e.errors, dict) else str(e.errors)


def _team(db):
    return db.all("SELECT id, full_name FROM users WHERE is_active = 1 AND role <> 'finance' ORDER BY full_name")


def _is_lead_admin(db):
    return user_can(db, g.user, "crm.assign")


@bp.route("/")
@require("crm.view")
def index():
    db = get_db()
    A.ensure_courses(db)
    who = request.args.get("who")
    everyone = who == "all" and _is_lead_admin(db)
    uid = None if everyone else (int(who) if who and who.isdigit() and _is_lead_admin(db) else g.user["id"])
    q = A.queue(db, uid)
    return render_template("academy/index.html", queue=q, d=A.dashboard(db, uid), everyone=everyone, uid=uid,
                           team=_team(db) if _is_lead_admin(db) else [], FUNNEL=A.FUNNEL, STAGES=A.STAGE_LABELS,
                           batches=A.batches(db))


@bp.route("/leads", methods=["GET", "POST"])
@require("crm.view")
def leads():
    db = get_db()
    if request.method == "POST":
        try:
            ids = [int(x) for x in request.form.getlist("lead_id") if x.isdigit()]
            n = A.assign(db, g.user, ids, int(request.form.get("counsellor_id") or 0))
            flash(f"{n} learner(s) given to the counsellor — their follow-ups moved too.", "ok")
        except ValidationError as e:
            flash(_msg(e), "error")
        return redirect(request.full_path)
    rows = A.search(db, request.args, g.user)
    return render_template("academy/leads.html", rows=rows, args=request.args, STAGES=A.STAGES,
                           courses=A.courses(db), team=_team(db), sources=A.sources(db), TEMPS=A.TEMPS,
                           can_assign=_is_lead_admin(db))


@bp.route("/new", methods=["GET", "POST"])
@require("crm.create")
def new():
    db = get_db()
    if request.method == "POST":
        try:
            lid = A.new_lead(db, g.user, request.form)
            flash("Learner added — the first call is on your list.", "ok")
            return redirect(url_for("academy.lead", lead_id=lid))
        except ValidationError as e:
            flash(_msg(e), "error")
    return render_template("academy/new.html", courses=A.courses(db), team=_team(db), PROFILES=A.PROFILES,
                           DECIDERS=A.DECIDERS, TEMPS=A.TEMPS, form=request.form)


@bp.route("/leads/<int:lead_id>", methods=["GET", "POST"])
@require("crm.view")
def lead(lead_id):
    db = get_db()
    ld = A.load(db, lead_id)
    if not ld:
        abort(404)
    if request.method == "POST":
        act = request.form.get("action")
        try:
            if act == "call":
                r = A.log_call(db, g.user, ld, request.form)
                flash("Call logged — next follow-up saved.", "ok")
                from ..domain import wa_auto as W
                W.tell(r.get("whatsapp") or {})
                nxt = A.queue(db, g.user["id"], limit=2)
                nxt = next((x for x in nxt if x["id"] != lead_id), None)
                if request.form.get("go_next") == "1" and nxt:
                    return redirect(url_for("academy.lead", lead_id=nxt["id"]) + "#call")
            elif act == "note":
                A.add_note(db, g.user, ld, request.form.get("body"))
                flash("Note added.", "ok")
            elif act == "payment":
                A.add_payment(db, g.user, ld, request.form)
                flash("Payment recorded.", "ok")
            elif act == "enrol":
                A.enrol(db, g.user, ld, request.form)
                flash("Enrolled — welcome message sent.", "ok")
            elif act == "assign":
                A.assign(db, g.user, [lead_id], int(request.form.get("counsellor_id") or 0))
                flash("Counsellor changed.", "ok")
        except ValidationError as e:
            flash(_msg(e), "error")
        return redirect(url_for("academy.lead", lead_id=lead_id) + "#" + (act or "top"))
    return render_template("academy/lead.html", ld=ld, sc=A.script(db, ld, g.user), tl=A.timeline(db, lead_id),
                           money=A.money_summary(db, lead_id), courses=A.courses(db), batches=A.batches(db),
                           OUTCOMES=A.OUTCOMES, STAGES=A.STAGES, PROFILES=A.PROFILES, DECIDERS=A.DECIDERS,
                           TEMPS=A.TEMPS, LOST=A.LOST_REASONS, MODES=A.MODES, team=_team(db),
                           can_assign=_is_lead_admin(db), suggested={o: A.suggest_stage(ld, o) for o, _ in A.OUTCOMES})


@bp.route("/courses", methods=["GET", "POST"])
@require("crm.view")
def courses():
    db = get_db()
    if request.method == "POST":
        try:
            f = request.form
            if f.get("action") == "batch":
                A.save_batch(db, g.user, int(f["batch_id"]) if (f.get("batch_id") or "").isdigit() else None, f)
                flash("Batch saved.", "ok")
            else:
                A.save_course(db, g.user, int(f["course_id"]) if (f.get("course_id") or "").isdigit() else None, f)
                flash("Course saved.", "ok")
        except ValidationError as e:
            flash(_msg(e), "error")
        return redirect(url_for("academy.courses"))
    return render_template("academy/courses.html", courses=A.courses(db, active_only=False),
                           batches=A.batches(db, include_done=True), can_edit=user_can(db, g.user, "settings.manage"))


@bp.route("/batches/<int:batch_id>")
@require("crm.view")
def batch(batch_id):
    db = get_db()
    b = next((x for x in A.batches(db, include_done=True) if x["id"] == batch_id), None)
    if not b:
        abort(404)
    return render_template("academy/batch.html", b=b, roster=A.batch_roster(db, batch_id),
                           courses=A.courses(db, active_only=False), can_edit=user_can(db, g.user, "settings.manage"))


@bp.route("/import", methods=["GET", "POST"])
@require("crm.import")
def import_sheet():
    db = get_db()
    uid = request.values.get("uid")
    if request.method == "POST" and request.form.get("action") == "upload":
        try:
            f = request.files.get("file")
            uid = BC.upload(db, g.user, f.filename, f.read()) if f and f.filename else \
                BC.upload_link(db, g.user, request.form.get("link"))
            return redirect(url_for("academy.import_sheet", uid=uid))
        except ValidationError as e:
            return render_template("academy/import.html", error=_msg(e), up=None, plan=None, team=_team(db))
    up = BC.load_upload(db, int(uid)) if uid and str(uid).isdigit() else None
    counsellor = int(request.values.get("counsellor_id")) if (request.values.get("counsellor_id") or "").isdigit() \
        else g.user["id"]
    plan = AI.plan(db, up, counsellor) if up else None
    if request.method == "POST" and request.form.get("action") == "run" and up:
        try:
            from . import imports_bg
            rep = imports_bg.start("academy", AI.run, up, request.form.getlist("tab"), counsellor,
                                   url_for("academy.leads"))
            if rep is None:
                flash("Import started in the background — it's a big sheet. You'll get a notification when it's "
                      "done (usually a few minutes). You can keep working.", "ok")
                return redirect(url_for("academy.leads"))
            flash(f"Imported: {rep['created']:,} new learners, {rep['merged']:,} already there (details and remarks "
                  f"added), {rep['enrolled']:,} enrolments, {rep['payments']:,} payments; {rep['skipped']:,} rows "
                  "without a valid mobile skipped.", "ok")
            return redirect(url_for("academy.leads"))
        except ValidationError as e:
            flash(_msg(e), "error")
    return render_template("academy/import.html", up=up, plan=plan, team=_team(db), counsellor=counsellor, error=None)
