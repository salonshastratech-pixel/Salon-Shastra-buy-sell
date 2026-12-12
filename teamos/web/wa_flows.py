"""Tools & admin → WhatsApp flows: build the reply menus per category and upload the images, videos, audio and
documents they show. Plus the public address Meta fetches the media from."""
from __future__ import annotations

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from ..db import get_db
from ..domain import wa_flows as WF
from ..domain.errors import ValidationError
from ..security import require

bp = Blueprint("wa_flows", __name__, url_prefix="/admin/wa-flows")
media_bp = Blueprint("wa_media", __name__)


@bp.app_template_filter("wa_format")
def wa_format(text: str):
    """WhatsApp formatting in the preview: *bold*, _italic_, ~strike~ (everything else escaped)."""
    import re

    from markupsafe import Markup, escape
    t = str(escape(text or ""))
    t = re.sub(r"\*([^*\n]+)\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<![\w/])_([^_\n]+)_(?!\w)", r"<em>\1</em>", t)
    t = re.sub(r"~([^~\n]+)~", r"<s>\1</s>", t)
    return Markup(t)


def _msg(e):
    return " ".join(str(v) for v in e.errors.values()) if isinstance(e.errors, dict) else str(e.errors)


@bp.route("/", methods=["GET", "POST"])
@require("settings.manage")
def index():
    db = get_db()
    from ..domain import routing as RT
    if request.method == "POST" and request.form.get("action") == "routing":
        RT.save(db, g.user, request.form)
        flash("Saved — new WhatsApp leads now go to the people chosen.", "ok")
        return redirect(url_for("wa_flows.index") + "#routing")
    rows = WF.steps(db)
    by_flow = {k: [r for r in rows if r["flow"] == k] for k in WF.FLOWS}
    return render_template("wa_flows/index.html", by_flow=by_flow, FLOWS=WF.FLOWS, ACTIONS=WF.ACTIONS,
                           SAVE_FIELDS=WF.SAVE_FIELDS,
                           media_count=db.scalar("SELECT COUNT(*) FROM wa_media"), on=WF.enabled(db),
                           steps_by_key={r["key"]: r for r in rows}, sample=_sample(db), routing=RT.table(db),
                           team=db.all("SELECT id, full_name FROM users WHERE is_active = 1 AND role <> 'finance' "
                                       "ORDER BY full_name"))


def _sample(db):
    from ..domain import wa_auto as W
    me = g.user
    return {"name": "Ravi", "advisor": me["full_name"].split()[0], "phone": W.direct_number(db, me["id"]) or W.COMPANY_NUMBER}


@bp.route("/step/<int:step_id>", methods=["GET", "POST"])
@require("settings.manage")
def edit(step_id):
    db = get_db()
    s = next((r for r in WF.steps(db) if r["id"] == step_id), None)
    if not s:
        abort(404)
    if request.method == "POST":
        try:
            WF.save_step(db, g.user, step_id, request.form)
            flash("Saved — this is what prospects get from now on.", "ok")
            return redirect(url_for("wa_flows.index") + f"#step-{step_id}")
        except ValidationError as e:
            flash(_msg(e), "error")
    return render_template("wa_flows/edit.html", s=s, steps=WF.steps(db), media=WF.media_list(db), ACTIONS=WF.ACTIONS,
                           SAVE_FIELDS=WF.SAVE_FIELDS,
                           CATEGORIES={"seller": "Salon owner", "buyer": "Investor / buyer", "academy": "Academy",
                                       "job": "Job seeker"}, sample=_sample(db))


@bp.route("/media", methods=["GET", "POST"])
@require("settings.manage")
def media():
    db = get_db()
    if request.method == "POST":
        try:
            if request.form.get("action") == "brand":
                r = WF.install_brand_images(db, g.user, replace=request.form.get("replace") == "1")
                flash(f"Salon Shastra pictures added to {len(r['added'])} auto-replies"
                      + (f"; {len(r['kept'])} kept their own picture" if r["kept"] else "") + ".", "ok")
            elif request.form.get("action") == "delete":
                WF.delete_media(db, g.user, int(request.form.get("media_id") or 0))
                flash("Removed.", "ok")
            else:
                f = request.files.get("file")
                WF.upload(db, g.user, f.read() if f else b"", f.filename if f else "", request.form.get("title"))
                flash("Uploaded — now pick it in a step.", "ok")
        except ValidationError as e:
            flash(_msg(e), "error")
        return redirect(url_for("wa_flows.media"))
    brand = [{"key": k, "file": __import__("os").path.basename(p), "title": (WF.step(db, k) or {}).get("title") or k}
             for k, p in WF.brand_images().items()]
    return render_template("wa_flows/media.html", media=WF.media_list(db), LIMITS=WF.LIMITS, brand=brand)


@bp.route("/smart", methods=["GET", "POST"])
@require("settings.manage")
def smart():
    """Free smart replies: sample sentences per intent, a tester, and the messages it did not understand."""
    from ..domain import wa_intents as WI
    db = get_db()
    WI.ensure(db)
    tried = None
    if request.method == "POST":
        f = request.form
        try:
            if f.get("action") == "try":
                it, score, sample = WI.match(db, f.get("text") or "")
                tried = {"text": f.get("text") or "", "intent": it, "score": score, "sample": sample}
            elif f.get("action") == "ad_add":
                WI.add_ad_route(db, g.user, f.get("pattern"), f.get("category"))
                flash("Saved — prospects from that ad see that vertical's options straight away.", "ok")
                return redirect(url_for("wa_flows.smart") + "#ads")
            elif f.get("action") == "ad_remove":
                WI.remove_ad_route(db, g.user, int(f.get("route_id") or 0))
                return redirect(url_for("wa_flows.smart") + "#ads")
            elif f.get("action") == "teach":
                WI.teach(db, g.user, int(f.get("log_id") or 0), int(f.get("intent_id") or 0))
                flash("Learned — messages like this are understood from now on.", "ok")
                return redirect(url_for("wa_flows.smart") + "#unmatched")
            else:
                iid = WI.save(db, g.user, int(f["intent_id"]) if (f.get("intent_id") or "").isdigit() else None, f)
                flash("Saved.", "ok")
                return redirect(url_for("wa_flows.smart") + f"#intent-{iid}")
        except ValidationError as e:
            flash(_msg(e), "error")
    return render_template("wa_flows/smart.html", items=WI.intents(db, active_only=False), ACTIONS=WF.ACTIONS,
                           CATEGORIES={"seller": "Salon owner", "buyer": "Investor / buyer", "academy": "Academy",
                                       "job": "Job seeker"}, steps=WF.steps(db), unmatched=WI.unmatched(db),
                           stats=WI.stats(db), tried=tried, threshold=WI.THRESHOLD, routes=WI.ad_routes(db))


@media_bp.route("/wa/m/<path:name>")
def public_media(name):
    """The file Meta downloads when it delivers a flow message (and the admin's preview). Unguessable address."""
    token = name.split(".", 1)[0]
    m = WF.media_bytes(get_db(), token)
    if not m:
        abort(404)
    resp = Response(m["bytes"], mimetype=m["mime"])
    resp.headers["Cache-Control"] = "public, max-age=604800"
    resp.headers["Content-Disposition"] = f'inline; filename="{m["filename"]}"'
    resp.headers["X-Robots-Tag"] = "noindex"
    return resp
