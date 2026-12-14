"""Others: job and academy inquiries (people who call for a job, or for training courses)."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from ..db import get_db
from ..domain import inquiries as Q
from ..domain.errors import PermissionDenied, ValidationError
from ..security import require

bp = Blueprint("others", __name__, url_prefix="/others")


def _links():
    """The two forms anyone can fill: shared in ads, WhatsApp groups, the website, or sent to one person."""
    from .. import messaging
    base = messaging.public_base(request)
    return {"academy": f"{base}/f/academy", "job": f"{base}/f/job"}


def _team(db):
    return db.all("SELECT id, full_name FROM users WHERE is_active = 1 AND role <> 'finance' ORDER BY full_name")


@bp.route("/")
@require("crm.view")
def index():
    db = get_db()
    rows, total = Q.search(db, request.args)
    return render_template("others/index.html", rows=rows, total=total, f=request.args, Q=Q, counts=Q.counts(db),
                           users=_team(db), links=_links())


@bp.route("/new", methods=["GET", "POST"])
@require("crm.create")
def new():
    db = get_db()
    kind = request.values.get("kind") if request.values.get("kind") in Q.KINDS else "job"
    errors, form = {}, request.form
    if request.method == "POST":
        try:
            iid = Q.create(db, g.user, kind, request.form)
        except ValidationError as e:
            errors = e.errors if isinstance(e.errors, dict) else {"form": str(e.errors)}
        except PermissionDenied:
            abort(403)
        else:
            flash(f"{Q.KINDS[kind]} saved.", "ok")
            if request.form.get("another"):
                return redirect(url_for("others.new", kind=kind))
            return redirect(url_for("others.detail", iid=iid))
    answers = Q._answers_from(kind, request.form) if request.method == "POST" else {}
    return render_template("others/new.html", kind=kind, errors=errors, form=form, answers=answers, Q=Q,
                           users=_team(db))


@bp.route("/<int:iid>", methods=["GET", "POST"])
@require("crm.view")
def detail(iid):
    db = get_db()
    inq = Q.load(db, iid)
    if not inq:
        abort(404)
    errors = {}
    if request.method == "POST":
        try:
            if request.form.get("action") == "edit":
                Q.update(db, g.user, inq, request.form)
                flash("Details saved.", "ok")
            else:
                Q.log(db, g.user, inq, request.form)
                flash("Saved.", "ok")
            return redirect(url_for("others.detail", iid=iid))
        except ValidationError as e:
            errors = e.errors if isinstance(e.errors, dict) else {"form": str(e.errors)}
            flash(" ".join(str(v) for v in errors.values()), "error")
        except PermissionDenied:
            abort(403)
    return render_template("others/detail.html", inq=inq, Q=Q, errors=errors, history=Q.history(db, iid),
                           tasks=Q.open_tasks(db, iid), users=_team(db), edit=request.args.get("edit"), links=_links())


@bp.route("/<int:iid>/sort", methods=["POST"])
@require("crm.create")
def sort(iid):
    """After the call: this new lead is a salon owner / buyer / job seeker / academy student — made there, with
    everything known so far; the lead is marked "Sorted" and links to it."""
    from ..domain import lead_sort as LS
    db = get_db()
    inq = Q.load(db, iid)
    if not inq:
        abort(404)
    try:
        link = LS.sort(db, g.user, inq, request.form.get("to") or "", request.form.get("note") or "")
    except ValidationError as e:
        flash(" ".join(str(v) for v in e.errors.values()) if isinstance(e.errors, dict) else str(e.errors), "error")
        return redirect(url_for("others.detail", iid=iid))
    flash(f"Sorted as {LS.SORT_TO[request.form.get('to')]} — opened their new record.", "ok")
    return redirect(link)


@bp.route("/<int:iid>/send-form", methods=["POST"])
@require("crm.log_activity")
def send_form(iid):
    """'Send the form' on an inquiry: WhatsApp opens to this person with the form link, ready to send. What they fill
    comes straight into this inquiry (same mobile number)."""
    from urllib.parse import quote

    from ..domain import tasks as T
    db = get_db()
    inq = Q.load(db, iid)
    if not inq:
        abort(404)
    if inq["kind"] not in _links():
        abort(404)
    url = _links()[inq["kind"]]
    text = Q.form_message(inq, url, g.user["full_name"].split()[0])
    T.add_activity(db, g.user["id"], "inquiry", iid, "note",
                   f"Sent the {Q.PUBLIC_META[inq['kind']]['label']} form on WhatsApp")
    digits = "".join(ch for ch in (inq.get("alt_phone") or inq.get("phone_normalized") or "") if ch.isdigit())
    return redirect(f"https://wa.me/{digits}?text={quote(text)}" if digits else f"https://wa.me/?text={quote(text)}")


# -- service requests from WhatsApp: salons that need staff, salon help, ChairPe, anything else -----------------
@bp.route("/requests")
@require("crm.view")
def requests_list():
    from ..domain import requests as RQ
    db = get_db()
    return render_template("others/requests.html", rows=RQ.search(db, request.args), f=request.args, RQ=RQ,
                           counts=RQ.counts(db), users=_team(db))


@bp.route("/requests/<int:rid>", methods=["GET", "POST"])
@require("crm.view")
def request_detail(rid):
    from ..domain import requests as RQ
    db = get_db()
    r = RQ.load(db, rid)
    if not r:
        abort(404)
    if request.method == "POST":
        try:
            RQ.update(db, g.user, rid, request.form)
            flash("Saved.", "ok")
        except ValidationError as e:
            flash(" ".join(str(v) for v in e.errors.values()) if isinstance(e.errors, dict) else str(e.errors), "error")
        except PermissionDenied:
            abort(403)
        return redirect(url_for("others.request_detail", rid=rid))
    conv = db.one("SELECT id FROM conversations WHERE phone = ?", (r["phone_normalized"],)) if r["phone_normalized"] \
        else None
    tasks = db.all("SELECT t.*, u.full_name AS assignee_name FROM tasks t LEFT JOIN users u ON u.id = t.assignee_id "
                   "WHERE t.entity_type = ? AND t.entity_id = ? AND t.status = 'open' ORDER BY t.due_at",
                   (RQ.ENTITY, rid))
    return render_template("others/request.html", r=r, RQ=RQ, history=RQ.timeline(db, rid), users=_team(db),
                           conv=conv, tasks=tasks)
