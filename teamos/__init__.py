"""Salon Shastra TeamOS — application factory."""
from __future__ import annotations

import os
import secrets
import time

from flask import Flask, g, render_template, request

import logging

from . import logging_setup, timeutil
from .db import close_db, get_db, migrate, open_standalone
from .domain import buyer_fields as BF
from .domain import form_templates as FT
from .domain import seller_fields as SF
from .domain.common import format_inr
from .domain.errors import PermissionDenied
from .permissions import CAPABILITIES, ROLE_LABELS
from .security import can, check_csrf, enforce_mfa, enforce_password_change, load_current_user, log_denied

__version__ = "0.13.0-m13"


def _bootstrap_admin(db) -> None:
    """Hosting without a server console (e.g. Render free): if the database has no active users yet and
    BOOTSTRAP_ADMIN_EMAIL / BOOTSTRAP_ADMIN_PASSWORD are set, create that super admin once. They must choose a new
    password at first sign-in (and set up the authenticator app). Does nothing once any user exists."""
    email = (os.environ.get("BOOTSTRAP_ADMIN_EMAIL") or "").strip().lower()
    pw = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD") or ""
    if not email or not pw or db.scalar("SELECT COUNT(*) FROM users WHERE is_active = 1"):
        return
    from .security import hash_password
    from .timeutil import now_iso
    db.insert("users", {"email": email, "full_name": os.environ.get("BOOTSTRAP_ADMIN_NAME") or "Founder",
                        "role": "super_admin", "team": "admin", "password_hash": hash_password(pw), "is_active": 1,
                        "must_change_password": 1, "created_at": now_iso()})
    logging.getLogger("teamos").warning("bootstrap super admin created", extra={"email": email})


def create_app(overrides: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        DATABASE_URL=os.environ.get("DATABASE_URL", "sqlite:///" + os.path.join(app.instance_path, "teamos.db")),
        SESSION_IDLE_MINUTES=int(os.environ.get("SESSION_IDLE_MINUTES", "240")),
        SESSION_ABSOLUTE_HOURS=int(os.environ.get("SESSION_ABSOLUTE_HOURS", "12")),
        COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "1") == "1",
        APP_ENV=os.environ.get("APP_ENV", "development"),
        # Whole request (a form may carry several documents); each file is still capped at 5 MB in files.py.
        MAX_CONTENT_LENGTH=16 * 1024 * 1024,
        # Fernet key for encrypting uploaded documents at rest. Without it, uploads are refused.
        FILES_KEY=os.environ.get("FILES_KEY"),
        PUBLIC_BASE_URL=os.environ.get("PUBLIC_BASE_URL", ""),
        QUIET_HOURS=os.environ.get("QUIET_HOURS", "21-8"),  # M10: no bulk WhatsApp 9 pm – 8 am IST
        # WhatsApp Cloud API — all four + WHATSAPP_LIVE_APPROVED=1 are needed before anything goes to real customers.
        WHATSAPP_PHONE_NUMBER_ID=os.environ.get("WHATSAPP_PHONE_NUMBER_ID"),
        WHATSAPP_ACCESS_TOKEN=os.environ.get("WHATSAPP_ACCESS_TOKEN"),
        WHATSAPP_APP_SECRET=os.environ.get("WHATSAPP_APP_SECRET"),
        WHATSAPP_VERIFY_TOKEN=os.environ.get("WHATSAPP_VERIFY_TOKEN"),
        WHATSAPP_LIVE_APPROVED=os.environ.get("WHATSAPP_LIVE_APPROVED"),
        # Roles that must use an authenticator app. Anyone may opt in; disabling for a role needs an env change.
        MFA_REQUIRED_ROLES=os.environ.get("MFA_REQUIRED_ROLES", "super_admin,finance"),
        # Brand: logo self-hosted at static/brand/logo.png when present, else the official website file.
        BRAND_LOGO_URL=os.environ.get("BRAND_LOGO_URL", "https://www.salonshastra.com/images/logo.png"),
        BRAND_FONTS_URL=os.environ.get(
            "BRAND_FONTS_URL",
            "https://fonts.googleapis.com/css2?family=Montserrat:wght@400;500;600;700&family=Open+Sans:wght@400;600&display=swap"),
    )
    if overrides:
        app.config.update(overrides)

    with app.app_context():
        db = open_standalone(app.config["DATABASE_URL"])
        migrate(db)
        _bootstrap_admin(db)
        db.close()

    logging_setup.configure(os.environ.get("LOG_LEVEL", "INFO"))
    access_log = logging.getLogger("teamos.http")
    app.teardown_appcontext(close_db)

    @app.before_request
    def _before():
        g.request_started = time.monotonic()
        load_current_user()
        check_csrf()
        return enforce_mfa() or enforce_password_change()

    @app.after_request
    def _headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: https://www.salonshastra.com; "
            "style-src 'self' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; "
            "script-src 'self'; frame-ancestors 'none'")
        if request.endpoint == "static":
            # styles, script, logo, icons: kept by the browser. Their address carries a fingerprint of the file
            # (?v=…), so a new version after a deploy is fetched at once and an old one is never shown.
            resp.headers["Cache-Control"] = ("public, max-age=31536000, immutable" if request.args.get("v")
                                             else "public, max-age=3600")
        elif g.get("user"):
            resp.headers["Cache-Control"] = "no-store"
        _compress(resp)
        if request.endpoint != "static" and not app.config.get("TESTING"):
            access_log.info("request", extra={
                "method": request.method, "path": request.path, "status": resp.status_code,
                "ms": round((time.monotonic() - g.get("request_started", time.monotonic())) * 1000),
                "user_id": g.user["id"] if g.get("user") else None})
        return resp

    @app.url_defaults
    def _static_fingerprint(endpoint, values):
        if endpoint == "static" and "filename" in values and "v" not in values:
            v = _fingerprint(app.static_folder, values["filename"])
            if v:
                values["v"] = v

    @app.errorhandler(500)
    def _err500(e):
        logging.getLogger("teamos.http").exception("unhandled error", extra={"path": request.path})
        return render_template("error.html", code=500, title="Something went wrong",
                               message="The error has been logged. Please try again."), 500

    @app.errorhandler(PermissionDenied)
    def _perm(e):
        log_denied(e.capability)
        return render_template("error.html", code=403, title="Not permitted",
                               message="Your role does not include this action. It has been logged."), 403

    for code, title in ((400, "Request problem"), (403, "Not permitted"), (404, "Not found")):
        app.register_error_handler(code, _make_error_handler(code, title))

    # Jinja helpers ------------------------------------------------------------
    app.jinja_env.filters["inr"] = format_inr
    app.jinja_env.filters["ist"] = timeutil.fmt_ist
    app.jinja_env.filters["rel"] = timeutil.relative
    app.jinja_env.filters["tel"] = _tel_link
    app.jinja_env.filters["nice"] = _nice
    app.jinja_env.filters["wa_why"] = lambda d: __import__("teamos.domain.wa_health", fromlist=["explain"]).explain(d)["title"]

    def _source_detail(v):
        """Where a lead came from, readable: 'google-sheet-1BiG… · File · Tab' → 'Google Sheet: File › Tab'."""
        s = str(v or "").strip()
        if s.startswith("google-sheet-"):
            parts = [p.strip() for p in s.split("·")[1:] if p.strip()]
            return "Google Sheet" + (": " + " › ".join(parts) if parts else "")
        return s[:80]
    app.jinja_env.filters["source_detail"] = _source_detail

    def _tags(text):
        """A note as text, with @tags of team members highlighted (everything else escaped as usual)."""
        import re

        from markupsafe import Markup, escape
        s = str(escape(text or ""))
        if "@" not in s:
            return Markup(s)
        try:
            from .db import get_db
            keys = set()
            for u in get_db().all("SELECT full_name FROM users WHERE is_active = 1 AND role <> 'finance'"):
                parts = u["full_name"].split()
                if parts:
                    keys |= {parts[0].lower(), "".join(parts).lower()}
        except Exception:  # noqa: BLE001
            return Markup(s)
        return Markup(re.sub(r"@([A-Za-zऀ-౿][\w]*)",
                             lambda m: f'<span class="tag">@{m.group(1)}</span>' if m.group(1).lower() in keys
                             else m.group(0), s))
    app.jinja_env.filters["tags"] = _tags

    def _team_tags():
        if not g.get("user"):
            return []
        from .db import get_db
        rows = get_db().all("SELECT id, full_name, team, role FROM users WHERE is_active = 1 AND role <> 'finance' "
                            "ORDER BY full_name")
        firsts = [r["full_name"].split()[0].lower() for r in rows if r["full_name"].split()]
        out = []
        for r in rows:
            parts = r["full_name"].split()
            if not parts:
                continue
            handle = parts[0] if firsts.count(parts[0].lower()) == 1 else "".join(parts)
            side = {"seller": "Salon owners", "buyer": "Buyers & investors", "admin": "Admin"}.get(r["team"], "")
            out.append({"h": handle, "n": r["full_name"], "s": side, "me": r["id"] == g.user["id"]})
        return out
    app.jinja_env.globals["team_tags"] = _team_tags

    def _gcal_task(t):
        if not t or t.get("task_type") != "visit" or not t.get("due_at"):
            return None
        from .domain import appointments as AP
        ref = t.get("ref_code") or ""
        return AP.gcal_url(t["title"] + (f" · {ref}" if ref else ""), t["due_at"], AP.TASK_MINUTES.get("visit", 60),
                           "Salon Shastra TeamOS" + (f" — {ref}" if ref else ""), t.get("area") or "")
    app.jinja_env.globals["gcal_task"] = _gcal_task
    app.jinja_env.filters["first_name"] = lambda n: (str(n).split()[0] if n else "")
    app.jinja_env.filters["short_action"] = _short_action
    app.jinja_env.globals.update(
        can=can, SF=SF, BF=BF, FT=FT, opp_url=_opp_url, CALL_OUTCOME_LABELS=_call_labels(), AP=_appointments(), LMK=_lead_marks(), ROLE_LABELS=ROLE_LABELS, CAPABILITIES=CAPABILITIES, app_version=__version__, data_notice=os.environ.get("DATA_NOTICE") or "synthetic demo data",
        now_iso=timeutil.now_iso,
        SWITCH=_switch_side(), get_db_=get_db, staff_needs=_staff_needs,
        wa_problem=_wa_problem,
        _=lambda s: s,  # customer forms pass a translating `_`; everywhere else text is shown as written
        # A global (not context variable) so imported macros can read it.
        csrf_value=lambda: g.session["csrf_token"] if g.get("session") else "",
    )

    @app.context_processor
    def _ctx():
        local_logo = os.path.join(app.static_folder, "brand", "logo.png")
        ctx = {"ui_theme": "light" if request.cookies.get("teamos_theme") == "light" else "dark",
               "brand_logo": ("/static/brand/logo.png" if os.path.exists(local_logo) else app.config["BRAND_LOGO_URL"]),
               "brand_fonts": app.config["BRAND_FONTS_URL"],
               "current_user": g.get("user"), "csrf_token": (g.session["csrf_token"] if g.get("session") else ""),
               "app_env": app.config["APP_ENV"]}
        if g.get("user"):
            try:
                from .domain import wa_switch as _WS
                ctx["wa_switch"] = _WS.state(get_db())
            except Exception:  # noqa: BLE001 — the banner must never break a page
                ctx["wa_switch"] = None
            nav = _nav_counts(get_db(), g.user)
            ctx["unread_count"] = nav.pop("unread")
            ctx["nav_counts"] = nav
            from .domain import availability as _AV
            from .web import navigation as _NAV
            try:
                ctx.update(_NAV.context(get_db()))
                ctx["my_state"] = _AV.state(get_db(), g.user)
                ctx["WORK_STATUSES"] = _AV.STATUSES
            except Exception:  # noqa: BLE001 — navigation must never break a page
                current_app_logger = app.logger
                current_app_logger.exception("navigation context failed")
        return ctx

    from .web import (admin, auth, buyers, channels, deals, forms, improve, imports, inbox, main, matches, pilot, team, investor, ops,
                      others, proofs, public, records, sellers, tasks, workflow, wa_flows, academy, staff, wa_home, leads_hub, simple)
    for bp in (auth.bp, main.bp, sellers.bp, buyers.bp, tasks.bp, admin.bp, imports.bp, forms.bp, public.bp,
               matches.bp, deals.bp, deals.teaser_public, inbox.bp, inbox.webhook, inbox.reports_bp, improve.bp,
               channels.bp, channels.feed_bp, workflow.bp, workflow.public_bp, workflow.pwa_bp,
               pilot.bp, pilot.public_bp, team.bp, investor.bp, ops.bp, records.bp, others.bp, proofs.bp,
               wa_flows.bp, wa_flows.media_bp, academy.bp, staff.bp, wa_home.bp, leads_hub.bp, simple.bp):
        app.register_blueprint(bp)
    return app


def _tel_link(phone) -> str:
    """tel: link for tap-to-call on phones (Indian 10-digit numbers get +91)."""
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if len(digits) == 10:
        digits = "91" + digits
    return "tel:+" + digits if digits else "#"


def _nav_counts(db, user) -> dict:
    """Small numbers next to menu items: what is waiting for this person right now. One trip to the database
    (each separate count was a round trip on every page)."""
    lead = 1 if user["role"] in ("super_admin", "team_lead") else 0
    row = db.one(
        "SELECT (SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL) AS unread, "
        "(SELECT COUNT(*) FROM tasks WHERE status = 'open' AND assignee_id = ? AND due_at IS NOT NULL "
        "AND due_at < ?) AS tasks, "
        "(SELECT COUNT(*) FROM conversations WHERE unread > 0 AND status = 'open' AND "
        "(assigned_to = ? OR (assigned_to IS NULL AND ? = 1))) AS whatsapp, "
        "(SELECT COUNT(*) FROM form_submissions s JOIN opportunities o ON o.id = s.opportunity_id "
        "WHERE s.status = 'submitted' AND (o.primary_owner_id = ? OR ? = 1)) AS forms",
        (user["id"], user["id"], timeutil.now_iso(), user["id"], lead, user["id"], lead)) or {}
    return {k: row.get(k) or 0 for k in ("unread", "tasks", "whatsapp", "forms")}


def _make_error_handler(code, title):
    def handler(e):
        msg = getattr(e, "description", "") if code == 400 else ""
        return render_template("error.html", code=code, title=title, message=msg), code
    return handler


def _wa_problem():
    """The account-wide WhatsApp problem (API blocked, token expired …) for banners, or None. Once per request."""
    if "_wa_problem" not in g:
        try:
            from .domain import wa_health
            g._wa_problem = wa_health.problem(get_db())
        except Exception:  # noqa: BLE001 — a banner never breaks a page
            g._wa_problem = None
    return g._wa_problem


def _staff_needs(opp_id) -> list:
    from .db import get_db
    from .domain import staff as ST
    try:
        return ST.openings(get_db(), None, opp_id)
    except Exception:  # noqa: BLE001 — a card never breaks the page
        return []


def _opp_url(kind: str | None, opp_id, **kw) -> str:
    """Link to an opportunity's own screen (sellers and buyers live in separate modules)."""
    from flask import url_for
    if not opp_id:
        return "#"
    return url_for("buyers.detail" if kind == "buyer" else "sellers.detail", opp_id=opp_id, **kw)


def _call_labels() -> dict:
    from .domain.tasks import CALL_OUTCOME_LABELS
    return CALL_OUTCOME_LABELS


def _appointments():
    from .domain import appointments
    return appointments


def _lead_marks():
    from .domain import lead_marks
    return lead_marks


def _nice(text) -> str:
    """Names typed all in lower case in the sheets ("morning kisses salon") shown properly ("Morning Kisses Salon").
    Anything with capitals already is left exactly as typed."""
    s = str(text or "")
    return s.title() if s and s == s.lower() and any(ch.isalpha() for ch in s) else s


def _short_action(text, *names) -> str:
    """'First call: Anji (morning kisses salon)' → 'First call' on a row that already shows Anji and the salon."""
    t = str(text or "")
    low = t.lower()
    if ":" in t and any(n and str(n).lower() in low for n in names):
        return t.split(":")[0]
    return t


def _switch_side():
    from .domain import switch_side
    return switch_side


_FINGERPRINTS: dict = {}
_COMPRESSIBLE = ("text/html", "text/css", "text/plain", "text/csv", "application/javascript", "text/javascript",
                 "application/json", "application/manifest+json", "image/svg+xml")


def _fingerprint(folder: str, filename: str) -> str | None:
    """Short hash of a static file's content (computed once per file and process)."""
    if filename not in _FINGERPRINTS:
        import hashlib
        path = os.path.join(folder, filename)
        try:
            with open(path, "rb") as fh:
                _FINGERPRINTS[filename] = hashlib.sha1(fh.read()).hexdigest()[:10]
        except OSError:
            _FINGERPRINTS[filename] = None
    return _FINGERPRINTS[filename]


def _compress(resp) -> None:
    """Gzip pages, styles and scripts (a lead list goes from ~150 KB to ~15 KB on the wire)."""
    if resp.status_code != 200 or "Content-Encoding" in resp.headers or (resp.is_streamed and not resp.direct_passthrough):
        return
    if "gzip" not in (request.headers.get("Accept-Encoding") or "").lower():
        return
    if (resp.mimetype or "") not in _COMPRESSIBLE:
        return
    resp.direct_passthrough = False          # static files are sent as a file stream; read them to compress
    data = resp.get_data()
    if len(data) < 1024:
        return
    import gzip
    resp.set_data(gzip.compress(data, compresslevel=6))
    resp.headers["Content-Encoding"] = "gzip"
    resp.headers["Content-Length"] = str(len(resp.get_data()))
    vary = resp.headers.get("Vary")
    resp.headers["Vary"] = (vary + ", Accept-Encoding") if vary and "accept-encoding" not in vary.lower() else (
        vary or "Accept-Encoding")

