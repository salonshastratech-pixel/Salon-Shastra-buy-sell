"""Simple mode screens: My leads (one list), the lead page, Add lead and Groups. Switch "simple_mode"."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .. import messaging
from ..db import get_db
from ..domain import features as FT
from ..domain import simple as SM
from ..domain import tags as TG
from ..domain.errors import PermissionDenied, ValidationError
from ..permissions import user_can
from ..security import login_required, require

bp = Blueprint("simple", __name__, url_prefix="/my")


def _on(db):
    if not FT.is_on(db, "simple_mode"):
        abort(404)


def _err(e):
    errs = e.errors if isinstance(e.errors, dict) else {"x": e.errors}
    return " ".join(str(v).split("|")[0] for v in errs.values())


def _team(db):
    return db.all("SELECT id, full_name FROM users WHERE is_active = 1 AND role <> 'finance' ORDER BY full_name")


@bp.route("/")
@require("crm.view")
def index():
    db = get_db()
    _on(db)
    rows, counts = SM.leads(db, g.user, request.args)
    admin = user_can(db, g.user, "users.manage")
    return render_template("simple/list.html", rows=rows, counts=counts, f=request.args, SM=SM,
                           view=request.args.get("view") or "today",
                           who=request.args.get("who") or ("all" if admin else "me"),
                           team=_team(db), admin=admin, tags=TG.all_tags(db),
                           can_assign=admin)       # bulk "give to" is for the admin; the list stays clean for callers


@bp.route("/<typ>/<int:rid>")
@require("crm.view")
def lead(typ, rid):
    db = get_db()
    _on(db)
    ld = SM.load(db, typ, rid)
    if not ld:
        abort(404)
    conv = db.one("SELECT id FROM conversations WHERE phone = ? ORDER BY last_message_at DESC LIMIT 1",
                  (ld["phone"],)) if ld.get("phone") else None
    tasks = db.all("SELECT id, title, due_at FROM tasks WHERE entity_type = ? AND entity_id = ? AND status = 'open' "
                   "ORDER BY due_at LIMIT 3", (ld["etype"], rid))
    return render_template("simple/lead.html", ld=ld, SM=SM, conv=conv, ask_consent=SM.consent_needed(db, ld), tasks=tasks, facts=SM.facts(db, ld),
                           history=SM.history(db, ld), tags=TG.of(db, ld["etype"], rid), all_tags=TG.all_tags(db),
                           team=_team(db), admin=user_can(db, g.user, "users.manage"),
                           can_assign=user_can(db, g.user, "crm.assign"),
                           can_sort=ld["type"] == "inquiry" and ld["status"] in ("new", "warm", "hot"))


def _back(typ, rid):
    return redirect(url_for("simple.lead", typ=typ, rid=rid))


@bp.route("/<typ>/<int:rid>/do", methods=["POST"])
@login_required
def act(typ, rid):
    db = get_db()
    _on(db)
    if typ not in SM.TYPES:
        abort(404)
    f = request.form
    a = f.get("a")
    try:
        if a == "call":
            res = SM.log_call(db, g.user, typ, rid, f.get("outcome") or "", f.get("note") or "",
                              SM.when_to_input(f.get("when"), f.get("when_at")), f.get("interested") == "1",
                              f.get("next_title"), agreed=f.get("contact_ok") == "1")
            flash("Saved. ✔", "ok")
            from ..domain import wa_auto as W
            W.tell(res)
            if f.get("go_next") == "1":
                return redirect(url_for("simple.index", view="today"))
        elif a == "note":
            SM.add_note(db, g.user, typ, rid, f.get("note") or "")
            flash("Note saved. ✔", "ok")
        elif a == "status":
            SM.set_status(db, g.user, typ, rid, f.get("status") or "", f.get("reason") or "")
            flash("Saved. ✔", "ok")
        elif a == "tag_add":
            t = TG.add(db, g.user, SM.TYPES[typ][0], rid, f.get("tag") or "")
            flash(f"Added to group #{t['name']}.", "ok")
        elif a == "tag_remove":
            TG.remove(db, g.user, SM.TYPES[typ][0], rid, f.get("tag_id", type=int) or 0)
            flash("Removed from the group.", "ok")
        elif a == "form":
            return redirect(SM.form_link(db, g.user, typ, rid, messaging.public_base(request)))
        elif a == "owner":
            n = SM.assign(db, g.user, [(typ, rid)], f.get("owner_id", type=int) or 0)
            flash("Assigned." if n else "Nothing changed.", "ok")
        elif a == "sort":
            from ..domain import inquiries as Q
            from ..domain import lead_sort as LS
            inq = Q.load(db, rid)
            if typ != "inquiry" or not inq:
                abort(404)
            link = LS.sort(db, g.user, inq, f.get("to") or "", f.get("note") or "")
            flash("Moved. Keep working them here.", "ok")
            return redirect(SM.simple_url_for_link(link) or link)
        else:
            abort(400)
    except PermissionDenied:
        abort(403)
    except ValidationError as e:
        flash(_err(e), "error")
    return _back(typ, rid)


@bp.route("/assign", methods=["POST"])
@require("crm.assign")
def assign_many():
    db = get_db()
    _on(db)
    picks = []
    for p in request.form.getlist("pick"):
        t, _s, i = p.partition(":")
        if t in SM.TYPES and i.isdigit():
            picks.append((t, int(i)))
    try:
        n = SM.assign(db, g.user, picks, request.form.get("owner_id", type=int) or 0)
        flash(f"Assigned {n} lead{'s' if n != 1 else ''}.", "ok")
    except ValidationError as e:
        flash(_err(e), "error")
    return redirect(request.form.get("back") or url_for("simple.index"))


@bp.route("/add", methods=["GET", "POST"])
@require("crm.create")
def add():
    db = get_db()
    _on(db)
    if request.method == "POST":
        f = request.form
        try:
            return redirect(SM.add_lead(db, g.user, f.get("name"), f.get("phone"), f.get("who") or "", f.get("note") or ""))
        except ValidationError as e:
            errs = e.errors if isinstance(e.errors, dict) else {}
            dup = next((str(v).split("|", 1)[1] for v in errs.values() if "|" in str(v)), None)
            flash(_err(e), "error")
            if dup:
                return redirect(dup)
            return render_template("simple/add.html", f=f)
    return render_template("simple/add.html", f=request.args)


@bp.route("/groups")
@require("crm.view")
def groups():
    db = get_db()
    _on(db)
    return render_template("simple/groups.html", tags=TG.all_tags(db))
