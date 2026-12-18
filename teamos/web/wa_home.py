"""WhatsApp Home (/whatsapp): the one simple screen for everyone."""
from __future__ import annotations

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from ..db import get_db
from ..domain import wa_home as H
from ..domain import wa_switch as WS
from ..domain.errors import PermissionDenied
from ..security import require

bp = Blueprint("whatsapp", __name__, url_prefix="/whatsapp")


@bp.route("/")
@require("crm.view")
def home():
    return render_template("whatsapp/home.html", s=H.summary(get_db(), g.user, current_app.config))


@bp.route("/switch", methods=["POST"])
@require("settings.manage")
def switch():
    """One click: stop or start all outgoing WhatsApp."""
    stop = request.form.get("stop") == "1"
    try:
        WS.set_stopped(get_db(), g.user, stop, request.form.get("note"))
    except PermissionDenied:
        abort(403)
    flash("⛔ WhatsApp sending STOPPED. Nothing goes out until you press Start. Incoming messages still arrive."
          if stop else "✅ WhatsApp sending STARTED again.", "warn" if stop else "ok")
    back = request.form.get("back") or ""
    return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("whatsapp.home"))
