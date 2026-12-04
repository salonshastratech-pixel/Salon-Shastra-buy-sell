"""Staff (recruitment) pages: the recruiter's call queue and dashboard, candidates (with area search), one candidate
(what to ask, call log, profile and trainer ratings, matching openings, placements), openings from salons, the area
board, placements & fees, and imports from Excel / Google Sheets."""
from __future__ import annotations

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from ..db import get_db
from ..domain import broadcast as BC
from ..domain import geo
from ..domain import staff as S
from ..domain import staff_import as SI
from ..domain.errors import ValidationError
from ..permissions import user_can
from ..security import require
from . import imports_bg

bp = Blueprint("staff", __name__, url_prefix="/staff")


def _msg(e):
    return " ".join(str(v) for v in e.errors.values()) if isinstance(e.errors, dict) else str(e.errors)


def _team(db):
    return db.all("SELECT id, full_name FROM users WHERE is_active = 1 AND role <> 'finance' ORDER BY full_name")


def _admin(db):
    return user_can(db, g.user, "crm.assign")


COMMON = {"STAGES": S.STAGES, "STAGE_LABELS": S.STAGE_LABELS, "ROLES": S.ROLES, "ROLE_LABELS": S.ROLE_LABELS,
          "TEMPS": S.TEMPS, "OUTCOMES": S.OUTCOMES, "NOT_FIT": S.NOT_FIT_REASONS, "LEVELS": S.LEVELS,
          "PLACEMENT_STATUSES": S.PLACEMENT_STATUSES, "OPENING_STATUSES": S.OPENING_STATUSES, "FUNNEL": S.FUNNEL}


@bp.route("/")
@require("crm.view")
def index():
    db = get_db()
    who = request.args.get("who")
    everyone = who == "all" and _admin(db)
    uid = None if everyone else (int(who) if who and who.isdigit() and _admin(db) else g.user["id"])
    return render_template("staff/index.html", queue=S.queue(db, uid), d=S.dashboard(db, uid), everyone=everyone,
                           uid=uid, team=_team(db) if _admin(db) else [], openings=S.openings(db, "open")[:8], **COMMON)


@bp.route("/candidates", methods=["GET", "POST"])
@require("crm.view")
def candidates():
    db = get_db()
    if request.method == "POST":
        try:
            ids = [int(x) for x in request.form.getlist("cand_id") if x.isdigit()]
            n = S.assign(db, g.user, ids, int(request.form.get("recruiter_id") or 0))
            flash(f"{n} candidate(s) given to the recruiter — their follow-ups moved too.", "ok")
        except ValidationError as e:
            flash(_msg(e), "error")
        return redirect(request.full_path)
    rows = S.search(db, request.args)
    return render_template("staff/candidates.html", rows=rows, args=request.args, team=_team(db), sources=S.sources(db),
                           cities=S.cities(db), areas=geo.known_area_names(), can_assign=_admin(db), **COMMON)


@bp.route("/candidates/new", methods=["GET", "POST"])
@require("crm.create")
def new():
    db = get_db()
    if request.method == "POST":
        try:
            cid = S.new_candidate(db, g.user, request.form)
            flash("Candidate added — the first call is on your list.", "ok")
            return redirect(url_for("staff.candidate", cid=cid))
        except ValidationError as e:
            flash(_msg(e), "error")
    return render_template("staff/new.html", team=_team(db), form=request.form, areas=geo.known_area_names(), **COMMON)


@bp.route("/candidates/<int:cid>", methods=["GET", "POST"])
@require("crm.view")
def candidate(cid):
    db = get_db()
    c = S.load(db, cid)
    if not c:
        abort(404)
    if request.method == "POST":
        act = request.form.get("action")
        try:
            if act == "call":
                r = S.log_call(db, g.user, c, request.form)
                flash("Call logged — next follow-up saved.", "ok")
                from ..domain import wa_auto as W
                W.tell(r.get("whatsapp") or {})
                nxt = next((x for x in S.queue(db, g.user["id"], limit=2) if x["id"] != cid), None)
                if request.form.get("go_next") == "1" and nxt:
                    return redirect(url_for("staff.candidate", cid=nxt["id"]) + "#call")
            elif act == "profile":
                ch = S.update_profile(db, g.user, c, request.form)
                flash(f"Saved: {', '.join(x.replace('_', ' ') for x in ch)}." if ch else "Nothing changed.", "ok")
            elif act == "note":
                S.add_note(db, g.user, c, request.form.get("body"))
                flash("Note added.", "ok")
            elif act == "propose":
                oid = request.form.get("opening_id")
                S.propose(db, g.user, c, int(oid) if (oid or "").isdigit() else None, request.form.get("salon_name"))
                flash("Profile sent — track the salon's answer under Placements.", "ok")
            elif act == "placement":
                S.update_placement(db, g.user, int(request.form.get("placement_id") or 0), request.form)
                flash("Placement updated.", "ok")
            elif act == "assign":
                S.assign(db, g.user, [cid], int(request.form.get("recruiter_id") or 0))
                flash("Recruiter changed.", "ok")
        except ValidationError as e:
            flash(_msg(e), "error")
        return redirect(url_for("staff.candidate", cid=cid) + "#" + (act or "top"))
    return render_template("staff/candidate.html", c=c, sc=S.script(db, c, g.user), tl=S.timeline(db, cid),
                           matches=S.openings_for(db, c), places=S.placements(db, candidate_id=cid),
                           open_list=S.openings(db, "open"), team=_team(db), can_assign=_admin(db),
                           suggested={o: S.suggest_stage(c, o) for o, _ in S.OUTCOMES},
                           areas=geo.known_area_names(), **COMMON)


@bp.route("/openings", methods=["GET", "POST"])
@require("crm.view")
def openings():
    db = get_db()
    if request.method == "POST":
        try:
            oid = S.save_opening(db, g.user, None, request.form)
            flash("Opening saved — the best-matching candidates are listed.", "ok")
            return redirect(url_for("staff.opening", oid=oid))
        except ValidationError as e:
            flash(_msg(e), "error")
    status = request.args.get("status", "open")
    opp_id = request.args.get("opportunity_id")
    opp = db.one("SELECT o.id, o.kind, o.ref_code, c.full_name, b.name AS salon, COALESCE(b.locality, c.locality) AS "
                 "locality, COALESCE(b.city, c.city) AS city FROM opportunities o JOIN contacts c ON c.id = "
                 "o.contact_id LEFT JOIN salon_businesses b ON b.id = o.business_id WHERE o.id = ?",
                 (int(opp_id),)) if (opp_id or "").isdigit() else None
    rows = S.openings(db, status if status != "all" else None)
    return render_template("staff/openings.html", rows=rows, status=status, opp=opp, team=_team(db),
                           areas=geo.known_area_names(), form=request.form, **COMMON)


@bp.route("/openings/<int:oid>", methods=["GET", "POST"])
@require("crm.view")
def opening(oid):
    db = get_db()
    op = S.opening(db, oid)
    if not op:
        abort(404)
    if request.method == "POST":
        act = request.form.get("action")
        try:
            if act == "edit":
                S.save_opening(db, g.user, oid, request.form)
                flash("Opening saved.", "ok")
            elif act == "propose":
                for x in request.form.getlist("cand_id"):
                    if x.isdigit():
                        S.propose(db, g.user, S.load(db, int(x)), oid)
                flash("Profiles sent — follow the salon's answer below.", "ok")
            elif act == "placement":
                S.update_placement(db, g.user, int(request.form.get("placement_id") or 0), request.form)
                flash("Placement updated.", "ok")
        except ValidationError as e:
            flash(_msg(e), "error")
        return redirect(url_for("staff.opening", oid=oid))
    return render_template("staff/opening.html", op=op, matches=S.matches_for_opening(db, op),
                           places=S.placements(db, opening_id=oid), team=_team(db), areas=geo.known_area_names(),
                           **COMMON)


@bp.route("/placements")
@require("crm.view")
def placements():
    db = get_db()
    rows = S.placements(db)
    return render_template("staff/placements.html", rows=rows, d=S.dashboard(db), **COMMON)


@bp.route("/areas")
@require("crm.view")
def areas():
    """The area board: where the people are, where the jobs are, and the gaps."""
    db = get_db()
    board = {}
    for r in db.all("SELECT COALESCE(area, city) AS place, role, COUNT(*) AS n, SUM(approved) AS ready FROM "
                    "staff_candidates WHERE stage NOT IN ('not_fit', 'placed') AND COALESCE(area, city) IS NOT NULL "
                    "GROUP BY COALESCE(area, city), role"):
        b = board.setdefault(r["place"], {"place": r["place"], "people": 0, "ready": 0, "roles": {}, "jobs": 0,
                                          "job_roles": {}})
        b["people"] += r["n"]
        b["ready"] += r["ready"] or 0
        b["roles"][S.ROLE_LABELS.get(r["role"] or "", "Not known")] = r["n"]
    for o in S.openings(db, "open"):
        place = o["area"] or o["city"] or "Unknown"
        b = board.setdefault(place, {"place": place, "people": 0, "ready": 0, "roles": {}, "jobs": 0, "job_roles": {}})
        b["jobs"] += o["headcount"]
        b["job_roles"][o["role_label"]] = b["job_roles"].get(o["role_label"], 0) + o["headcount"]
        near = S.matches_for_opening(db, o, limit=50)
        b.setdefault("near_ready", 0)
        b["near_ready"] += len([m for m in near if m["km"] is not None and m["km"] <= 10])
    rows = sorted(board.values(), key=lambda b: (-b["jobs"], -b["people"]))
    return render_template("staff/areas.html", rows=rows[:150], **COMMON)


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
            return redirect(url_for("staff.import_sheet", uid=uid))
        except ValidationError as e:
            return render_template("staff/import.html", error=_msg(e), up=None, plan=None, team=_team(db))
    up = BC.load_upload(db, int(uid)) if uid and str(uid).isdigit() else None
    owner = int(request.values.get("recruiter_id")) if (request.values.get("recruiter_id") or "").isdigit() \
        else g.user["id"]
    plan = SI.plan(db, up, owner) if up else None
    if request.method == "POST" and request.form.get("action") == "run" and up:
        tabs = request.form.getlist("tab")
        try:
            rep = imports_bg.start("staff", SI.run, up, tabs, owner, url_for("staff.candidates"))
            if rep is None:
                flash("Import started in the background — it's a big sheet. You'll get a notification when it's done "
                      "(usually a few minutes). You can keep working.", "ok")
            else:
                flash(f"Imported: {rep['created']:,} new candidates, {rep['merged']:,} already there (details and "
                      f"remarks added), {rep['placed']:,} placements, {rep['tasks']:,} follow-ups on the call list; "
                      f"{rep['skipped']:,} rows without a valid mobile skipped.", "ok")
            return redirect(url_for("staff.candidates"))
        except ValidationError as e:
            flash(_msg(e), "error")
    return render_template("staff/import.html", up=up, plan=plan, team=_team(db), owner=owner, error=None)
