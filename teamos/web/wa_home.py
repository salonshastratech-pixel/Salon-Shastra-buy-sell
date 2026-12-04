"""WhatsApp Home (/whatsapp): the one simple screen for everyone."""
from __future__ import annotations

from flask import Blueprint, current_app, g, render_template

from ..db import get_db
from ..domain import wa_home as H
from ..security import require

bp = Blueprint("whatsapp", __name__, url_prefix="/whatsapp")


@bp.route("/")
@require("crm.view")
def home():
    return render_template("whatsapp/home.html", s=H.summary(get_db(), g.user, current_app.config))
