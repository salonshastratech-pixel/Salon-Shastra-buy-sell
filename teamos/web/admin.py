"""Administration: users, grants, audit log, duplicate review, finance boundary."""
from flask import (Blueprint, abort, current_app, flash, g, make_response, redirect, render_template, request,
                   url_for)

from .. import audit
from ..db import get_db
from ..domain.errors import ValidationError
from ..permissions import CAPABILITIES, MATRIX_VERSION, ROLE_CAPABILITIES, ROLE_CHOICES, ROLE_LABELS, user_can

TEAM_LABELS = {"general": "Both", "seller": "Salon owners", "buyer": "Buyers & investors", "finance": "Finance",
               "admin": "Admin"}
from ..security import hash_password, require, revoke_user_sessions, validate_password_strength
from datetime import timedelta

from ..timeutil import now_iso, now_utc, parse_local_input, to_iso

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.route("/users")
@require("users.manage")
def users():
    db = get_db()
    rows = db.all("SELECT * FROM users ORDER BY is_active DESC, full_name")
    grants = db.all("SELECT gr.*, u.full_name AS granted_by_name FROM user_grants gr JOIN users u ON u.id = gr.granted_by "
                    "WHERE gr.revoked_at IS NULL ORDER BY gr.created_at DESC")
    return render_template("admin/users.html", rows=rows, grants=grants, CAPABILITIES=CAPABILITIES,
                           ROLE_CAPABILITIES=ROLE_CAPABILITIES, ROLE_LABELS=ROLE_LABELS, MATRIX_VERSION=MATRIX_VERSION,
                           ROLE_CHOICES=ROLE_CHOICES, TEAM_LABELS=TEAM_LABELS)


@bp.route("/users", methods=["POST"])
@require("users.manage")
def create_user():
    db = get_db()
    f = request.form
    # a separate field name so the browser does not auto-fill the admin's own saved login into this form
    email = (f.get("new_member_email") or f.get("email") or "").strip().lower()
    name = (f.get("full_name") or "").strip()
    role, team, pw = f.get("role"), f.get("team") or "general", f.get("password") or ""
    err = None
    if not email or "@" not in email or not name:
        err = "Name and a valid email are required."
    elif role not in ROLE_LABELS:
        err = "Choose a role."
    if role in ("finance", "super_admin"):          # an Admin / Finance person is not in the lead rotation
        team = "finance" if role == "finance" else "admin"
    if err:
        pass
    elif db.one("SELECT id FROM users WHERE email = ?", (email,)):
        err = f"{email} already belongs to " + (db.scalar("SELECT full_name FROM users WHERE email = ?", (email,)) or "a user") + \
            ". If you did not type it, your browser filled in a saved login — clear the field and type their email."
    else:
        err = validate_password_strength(pw)
    if err:
        flash(err, "error")
        return redirect(url_for("admin.users"))
    with db:
        uid = db.insert("users", {"email": email, "full_name": name, "password_hash": hash_password(pw), "role": role,
                                  "team": team, "is_active": 1, "must_change_password": 1,
                                  "created_at": now_iso()})
        audit.record(db, g.user["id"], "user.create", "user", uid, {"email": email, "role": role})
    msg = f"User {name} created. Share the temporary password securely."
    if (f.get("wa_number") or "").strip() or (f.get("number_id") or "").strip():
        from ..domain import inbox as I
        try:
            I.set_team_number(db, g.user, uid, f.get("wa_number"), f.get("number_id"))
            msg += " Their WhatsApp number is connected."
        except ValidationError as e:
            msg += " WhatsApp number not saved: " + " ".join(str(v) for v in e.errors.values())
    flash(msg, "ok")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:user_id>/active", methods=["POST"])
@require("users.manage")
def toggle_active(user_id):
    db = get_db()
    u = db.one("SELECT * FROM users WHERE id = ?", (user_id,))
    if not u:
        abort(404)
    if u["id"] == g.user["id"]:
        flash("You cannot disable your own account.", "error")
        return redirect(url_for("admin.users"))
    new = 0 if u["is_active"] else 1
    with db:
        db.update("users", user_id, {"is_active": new})
        if not new:
            revoke_user_sessions(db, user_id)
        audit.record(db, g.user["id"], "user.enable" if new else "user.disable", "user", user_id)
    msg = f"{u['full_name']} {'enabled' if new else 'disabled — all sessions ended immediately'}."
    if not new:
        leads = db.scalar("SELECT COUNT(*) FROM opportunities WHERE primary_owner_id = ? AND status <> 'closed'",
                          (user_id,)) or 0
        tasks = db.scalar("SELECT COUNT(*) FROM tasks WHERE assignee_id = ? AND status = 'open'", (user_id,)) or 0
        if leads or tasks:
            msg += (f" They still hold {leads} open lead(s) and {tasks} open task(s) — give them to someone in "
                    "Team → Workload → Hand over, so nobody is left waiting for a call.")
    flash(msg, "ok")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:user_id>/name", methods=["POST"])
@require("users.manage")
def rename_user(user_id):
    """The name the team sees (Today page, owner on records, messages). Sign-in email and password do not change."""
    db = get_db()
    u = db.one("SELECT * FROM users WHERE id = ?", (user_id,))
    if not u:
        abort(404)
    name = " ".join((request.form.get("full_name") or "").split())[:80]
    if len(name) < 2:
        flash("Write the person's name.", "error")
    elif name != u["full_name"]:
        with db:
            db.update("users", user_id, {"full_name": name})
            audit.record(db, g.user["id"], "user.rename", "user", user_id, {"from": u["full_name"], "to": name})
        flash(f"Renamed {u['full_name']} to {name}.", "ok")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:user_id>/role", methods=["POST"])
@require("users.manage")
def change_role(user_id):
    db = get_db()
    role = request.form.get("role")
    if role not in ROLE_LABELS or user_id == g.user["id"]:
        flash("Invalid role change (you cannot change your own role).", "error")
        return redirect(url_for("admin.users"))
    with db:
        old = db.scalar("SELECT role FROM users WHERE id = ?", (user_id,))
        db.update("users", user_id, {"role": role})
        audit.record(db, g.user["id"], "user.role", "user", user_id, {"from": old, "to": role})
    flash("Role updated.", "ok")
    return redirect(url_for("admin.users"))


@bp.route("/grants", methods=["POST"])
@require("users.manage")
def grant():
    db = get_db()
    f = request.form
    cap = f.get("capability")
    reason = (f.get("reason") or "").strip()
    if cap not in CAPABILITIES or not reason or not (f.get("user_id") or "").isdigit():
        flash("Choose a user, capability and give a reason.", "error")
        return redirect(url_for("admin.users"))
    scope_id = int(f["scope_id"]) if (f.get("scope_id") or "").isdigit() else None
    with db:
        gid = db.insert("user_grants", {
            "user_id": int(f["user_id"]), "capability": cap, "scope_type": "opportunity" if scope_id else None,
            "scope_id": scope_id, "granted_by": g.user["id"], "reason": reason, "created_at": now_iso(),
            "expires_at": parse_local_input(f.get("expires_at"))})
        audit.record(db, g.user["id"], "grant.create", "user", int(f["user_id"]),
                     {"grant_id": gid, "capability": cap, "scope_id": scope_id})
    from ..permissions import forget_grants
    forget_grants()
    flash("Capability granted.", "ok")
    return redirect(url_for("admin.users"))


@bp.route("/grants/<int:grant_id>/revoke", methods=["POST"])
@require("users.manage")
def revoke(grant_id):
    db = get_db()
    with db:
        db.execute("UPDATE user_grants SET revoked_at = ? WHERE id = ?", (now_iso(), grant_id))
        audit.record(db, g.user["id"], "grant.revoke", "user_grant", grant_id)
    from ..permissions import forget_grants
    forget_grants()
    flash("Grant revoked.", "ok")
    return redirect(url_for("admin.users"))


@bp.route("/audit")
@require("audit.view")
def audit_log():
    db = get_db()
    outcome = request.args.get("outcome") or ""
    where, params = "", []
    if outcome in ("allowed", "denied", "failed"):
        where, params = "WHERE a.outcome = ?", [outcome]
    rows = db.all("SELECT a.*, u.full_name AS actor_name FROM audit_events a LEFT JOIN users u ON u.id = a.actor_id "
                  + where + " ORDER BY a.id DESC LIMIT 300", params)
    return render_template("admin/audit.html", rows=rows, outcome=outcome)


@bp.route("/duplicates")
@require("duplicates.resolve")
def duplicates():
    db = get_db()
    rows = db.all(
        "SELECT d.*, a.full_name AS a_name, a.phone_normalized AS a_phone, b.full_name AS b_name, "
        "b.phone_normalized AS b_phone FROM duplicate_reviews d JOIN contacts a ON a.id = d.contact_id "
        "JOIN contacts b ON b.id = d.candidate_contact_id ORDER BY d.status = 'open' DESC, d.created_at DESC LIMIT 200")
    for r in rows:
        r["a_opps"] = db.all("SELECT id, ref_code, kind FROM opportunities WHERE contact_id = ?", (r["contact_id"],))
        r["b_opps"] = db.all("SELECT id, ref_code, kind FROM opportunities WHERE contact_id = ?",
                             (r["candidate_contact_id"],))
    return render_template("admin/duplicates.html", rows=rows)


@bp.route("/duplicates/<int:dup_id>", methods=["POST"])
@require("duplicates.resolve")
def resolve_duplicate(dup_id):
    db = get_db()
    status = request.form.get("status")
    rationale = (request.form.get("rationale") or "").strip()
    if status not in ("distinct", "same_person_linked") or not rationale:
        flash("Choose a resolution and give a rationale.", "error")
        return redirect(url_for("admin.duplicates"))
    with db:
        db.execute("UPDATE duplicate_reviews SET status = ?, rationale = ?, resolved_by = ?, resolved_at = ? WHERE id = ?",
                   (status, rationale, g.user["id"], now_iso(), dup_id))
        audit.record(db, g.user["id"], "duplicate.resolve", "duplicate_review", dup_id,
                     {"status": status, "rationale": rationale})
    flash("Recorded. No records were merged or deleted; merge tooling arrives with imports (Milestone 3).", "ok")
    return redirect(url_for("admin.duplicates"))


@bp.route("/finance")
@require("finance.view")
def finance():
    from ..domain import finance as FN
    db = get_db()
    return render_template("admin/finance.html", L=FN.ledger(db, g.user), FN=FN,
                           can_edit=user_can(db, g.user, "finance.edit"), today=now_iso()[:10])


@bp.route("/finance/<kind>", methods=["POST"])
@require("finance.view")
def finance_post(kind):
    from ..domain import finance as FN
    db = get_db()
    fns = {"agreement": FN.add_agreement, "invoice": FN.add_invoice, "receipt": FN.add_receipt,
           "expense": FN.add_expense}
    try:
        if kind == "earned":
            FN.mark_earned(db, g.user, int(request.form.get("agreement_id") or 0))
        elif kind in fns:
            fns[kind](db, g.user, request.form.to_dict())
        else:
            abort(404)
        flash("Saved to the finance ledger.", "ok")
    except ValidationError as e:
        flash(" ".join(str(v) for v in e.errors.values()), "error")
    return redirect(url_for("admin.finance"))


@bp.route("/users/<int:user_id>/reset-password", methods=["POST"])
@require("users.manage")
def reset_password(user_id):
    """Forgotten password: a one-time temporary password, shown once to the admin; it must be changed at sign-in."""
    import secrets
    db = get_db()
    u = db.one("SELECT * FROM users WHERE id = ?", (user_id,))
    if not u:
        abort(404)
    if u["id"] == g.user["id"]:
        flash("Use 'Change password' (click your name at the top) for your own account.", "error")
        return redirect(url_for("admin.users"))
    words = ["Salon", "Mirror", "Comb", "Studio", "Style", "Shine", "Trim", "Glow"]
    temp = secrets.choice(words) + secrets.choice(words).lower() + str(secrets.randbelow(9000) + 1000) + \
        secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ")
    with db:
        db.update("users", user_id, {"password_hash": hash_password(temp), "must_change_password": 1})
        revoke_user_sessions(db, user_id)
        audit.record(db, g.user["id"], "user.password_reset", "user", user_id)  # never the password itself
    flash(f"Temporary password for {u['full_name']}: {temp} — share it privately (e.g. by phone). "
          "They must choose their own when they sign in. It is not shown again.", "ok")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:user_id>/reset-mfa", methods=["POST"])
@require("users.manage")
def reset_mfa(user_id):
    """For a lost phone: clears the authenticator and signs the user out; they enrol again at next login."""
    db = get_db()
    u = db.one("SELECT * FROM users WHERE id = ?", (user_id,))
    if not u:
        abort(404)
    if u["id"] == g.user["id"]:
        flash("Ask another admin to reset your own two-step sign-in.", "error")
        return redirect(url_for("admin.users"))
    with db:
        db.execute("UPDATE users SET mfa_secret = NULL, mfa_enabled_at = NULL, mfa_last_step = NULL WHERE id = ?",
                   (user_id,))
        db.execute("UPDATE mfa_recovery_codes SET used_at = ? WHERE user_id = ? AND used_at IS NULL", (now_iso(), user_id))
        revoke_user_sessions(db, user_id)
        audit.record(db, g.user["id"], "user.mfa_reset", "user", user_id)
    flash(f"Two-step sign-in reset for {u['full_name']}. They'll set it up again at next login.", "ok")
    return redirect(url_for("admin.users"))


@bp.route("/jobs")
@require("settings.manage")
def jobs():
    db = get_db()
    rows = db.all("SELECT * FROM jobs ORDER BY id DESC LIMIT 100")
    counts = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")}
    return render_template("admin/jobs.html", rows=rows, counts=counts)


@bp.route("/integrations", methods=["GET", "POST"])
@require("settings.manage")
def integrations():
    """Honest integration status (UAT-48): never claims 'live' without verified credentials and approval."""
    return _integrations_page("admin/integrations.html")


@bp.route("/whatsapp", methods=["GET", "POST"])
@require("settings.manage")
def whatsapp():
    """Tools & admin → WhatsApp: everything about WhatsApp communication in one place."""
    return _integrations_page("admin/whatsapp.html")


def _integrations_page(template: str):
    from flask import current_app
    from .. import messaging
    from ..domain import inbox as I
    db = get_db()
    if request.method == "POST" and request.form.get("action") == "retry":
        flash(I.retry_failed_events(db), "ok")
        return redirect(request.path)
    from .. import integrations as IG
    act = request.form.get("action") if request.method == "POST" else None
    if act == "settings":
        try:
            changed = IG.save(db, g.user, {k: v for k, v in request.form.items() if k in IG.SETTINGS})
            flash(f"Saved: {', '.join(IG.SETTINGS[k][0] for k in changed)}." if changed else "Nothing changed.", "ok")
        except ValidationError as e:
            why = " ".join(str(v) for v in e.errors.values())
            audit.record(db, g.user["id"], "integration.settings_refused", None, None, {"why": why[:300]})
            flash(why, "error")
        return redirect(request.path + "#" + (request.form.get("connector") or ""))
    if act == "verify_token":
        try:
            IG.save(db, g.user, {"WHATSAPP_VERIFY_TOKEN": IG.new_verify_token()})
        except ValidationError as e:  # e.g. no encryption key on the server: say so instead of crashing
            flash(" ".join(str(v) for v in e.errors.values()), "error")
            return redirect(request.path + "#whatsapp")
        flash("A new webhook verify token was generated and saved (encrypted). Show it once below to copy into Meta.", "ok")
        return redirect(url_for("admin.whatsapp", show_token=1) + "#live")
    if act in ("go_live", "test_only"):
        try:
            if act == "go_live" and messaging.whatsapp_status(current_app.config)["missing"]:
                raise ValidationError({"live": "Fill in all WhatsApp settings first."})
            IG.set_live(db, g.user, act == "go_live", request.form.get("confirm"))
            flash("WhatsApp is LIVE — real customers will receive messages." if act == "go_live"
                  else "WhatsApp is back in test-only mode.", "ok")
        except ValidationError as e:
            flash(" ".join(str(v) for v in e.errors.values()), "error")
        return redirect(request.path + "#whatsapp")
    if act == "test_whatsapp":
        to = db.scalar("SELECT wa_number FROM users WHERE id = ?", (g.user["id"],)) or \
            (request.form.get("to") or "").strip()
        from ..domain.common import normalize_indian_mobile
        norm, _err = normalize_indian_mobile(to) if to else (None, None)
        if not norm:
            flash("Enter your own mobile number to receive the test.", "error")
        else:
            res = messaging.send_test(norm, current_app.config)       # real message to the admin's own phone
            audit.record(db, g.user["id"], "integration.whatsapp_test", None, None, {"status": res["status"]})
            flash(f"Test message to {norm}: {res['status'].replace('_', ' ')}"
                  + (f" — {res.get('detail')}" if res.get("detail") else ""),
                  "ok" if res["status"] != "failed" else "error")
        return redirect(request.path + "#whatsapp")
    if act == "wa_limit":
        try:
            messaging.set_manual_limit(db, g.user, request.form.get("tier") or None)
            flash("Daily WhatsApp limit saved — bulk sending now keeps to it.", "ok")
        except ValueError as e:
            flash(str(e), "error")
        return redirect(request.path + "#standing")
    if act == "utility_only":
        on = request.form.get("on") == "1"
        I.set_utility_only(db, g.user, on)
        flash("Utility messages only: ON — nothing Meta bills as marketing will be sent." if on
              else "Utility-only is OFF — marketing-priced templates can be sent again (with admin approval).", "ok")
        return redirect(request.path + "#costs")
    if act == "wa_discover":
        return _wa_discover(db)
    if act == "wa_pick":
        return _wa_pick(db)
    if act == "wa_connect":
        from ..domain import wa_health as H
        team = db.all("SELECT full_name, wa_phone_number_id FROM users WHERE is_active = 1 AND "
                      "wa_phone_number_id IS NOT NULL AND wa_phone_number_id <> ''")
        lines = messaging.connect_and_check(current_app.config, team=team)
        for label, _ok, detail in lines:
            if label == "_standing":
                messaging.save_standing(db, __import__("json").loads(detail))
        lines = [ln for ln in lines if ln[0] != "_standing"]
        H.save_check(db, lines)
        audit.record(db, g.user["id"], "integration.whatsapp_connect", None, None, {"ok": all(l[1] for l in lines)})
        for label, ok_, detail in lines:
            if ok_:
                flash(f"✅ {label}: {detail}", "ok")
            else:
                e = H.explain(detail)
                flash(f"⚠️ {label}: {e['title']}. {e['fix']} (Meta said: {detail[:160]})"
                      if e["title"] not in detail else f"⚠️ {label}: {detail}", "error")
        return redirect(request.path + "#steps")
    if request.method == "POST" and request.form.get("action") == "team_number":
        f = request.form
        try:
            I.set_team_number(db, g.user, int(f.get("user_id") or 0), f.get("wa_number"), f.get("number_id"))
            flash("WhatsApp number saved.", "ok")
        except ValidationError as e:
            flash(" ".join(str(v) for v in e.errors.values()), "error")
        return redirect(request.path + "#numbers")
    cfg = current_app.config
    from ..domain import wa_health as H
    events = db.all("SELECT * FROM webhook_events ORDER BY id DESC LIMIT 30")
    import os as _os
    from_server = {k for k in IG.SETTINGS if cfg.get(k) not in (None, "") or _os.environ.get(k)}
    shown_token = None
    if request.args.get("show_token") and "WHATSAPP_VERIFY_TOKEN" not in from_server:
        shown_token = IG.overlay(db).get("WHATSAPP_VERIFY_TOKEN")
    return render_template(template, wa=messaging.whatsapp_status(cfg),
                           email=messaging.email_provider(cfg), files_ok=bool(cfg.get("FILES_KEY")),
                           public_url=messaging.setting("PUBLIC_BASE_URL") or "", events=events,
                           CONNECTORS=IG.CONNECTORS, saved=IG.describe(db), from_server=from_server,
                           shown_token=shown_token, webhook_url=messaging.public_base(request) + "/webhooks/whatsapp",
                           failed=sum(1 for e in events if e["status"] == "failed"), WA_SETTINGS=messaging.WA_SETTINGS,
                           st=messaging.standing(db), can_set_limit=True, LIMITS=messaging.LIMIT_CHOICES,
                           TIER_LABEL=messaging.TIER_LABEL, secrets_unreadable=IG.secrets_unreadable(db),
                           key_problem=__import__("teamos.files", fromlist=["key_problem"]).key_problem(),
                           ck=H.checklist(db, cfg), team_status=H.team_numbers(db), discovered=_discovered(db),
                           utility_only=I.utility_only(db),
                           team=db.all("SELECT id, full_name, role, wa_number, wa_phone_number_id FROM users WHERE "
                                       "is_active = 1 AND role <> 'finance' ORDER BY full_name"))


DISCOVERED_KEY = "WHATSAPP_DISCOVERED"


def _discovered(db) -> list:
    import json as _json
    try:
        return _json.loads(db.scalar("SELECT value FROM integration_settings WHERE key = ?", (DISCOVERED_KEY,)) or "[]")
    except ValueError:
        return []


def _put_setting(db, key, value):
    from ..timeutil import now_iso
    ex = db.one("SELECT id FROM integration_settings WHERE key = ?", (key,))
    with db:
        if ex:
            db.update("integration_settings", ex["id"], {"value": value, "updated_by": g.user["id"],
                                                         "updated_at": now_iso()})
        else:
            db.insert("integration_settings", {"key": key, "value": value, "is_secret": 0,
                                               "updated_by": g.user["id"], "updated_at": now_iso()})


def _wa_discover(db):
    """Step 1 in one go: save the pasted token (if any), ask Meta which WhatsApp accounts and numbers it reaches,
    and fill in the IDs. With one company number nothing more is asked; with several the admin picks one."""
    import json as _json
    from flask import current_app
    from .. import integrations as IG
    from .. import messaging
    tok = (request.form.get("WHATSAPP_ACCESS_TOKEN") or "").strip()
    try:
        if tok:
            IG.save(db, g.user, {"WHATSAPP_ACCESS_TOKEN": tok})
            g.pop("_integration_overlay", None)
            audit.record(db, g.user["id"], "integration.whatsapp_token_saved", None, None, {"length": len(tok)})
    except ValidationError as e:
        why = " ".join(str(v) for v in e.errors.values())
        audit.record(db, g.user["id"], "integration.whatsapp_token_refused", None, None, {"why": why[:300]})
        flash(why, "error")
        return redirect(request.path + "#steps")
    token = tok or messaging._cfg("WHATSAPP_ACCESS_TOKEN", current_app.config)
    if not token:
        flash("Paste the access token first.", "error")
        return redirect(request.path + "#steps")
    found = messaging.discover(token)
    if not found["ok"] or not found["accounts"]:
        from ..domain import wa_health as H
        e = H.explain(found.get("error"))
        flash(f"⚠️ {e['title']}. {e['fix']} (Meta said: {(found.get('error') or '')[:160]})", "error")
        return redirect(request.path + "#steps")
    ti = found["token"]
    if ti["missing"]:
        flash(f"⚠️ The token is missing: {', '.join(ti['missing'])}. Make it again with both WhatsApp permissions.",
              "error")
    if ti["expires"] != "never":
        flash(f"⚠️ This token expires on {ti['expires']}. Use a system-user token with expiry “Never”.", "error")
    nums = [(a, n) for a in found["accounts"] for n in a["numbers"]]
    api = [(a, n) for a, n in nums if n.get("platform") == "CLOUD_API"]
    _put_setting(db, DISCOVERED_KEY, _json.dumps(found["accounts"]))
    if len(api) == 1 or len(nums) == 1:
        a, n = (api or nums)[0]
        _save_pick(db, a["id"], n["id"], n.get("number"))
        flash(f"✅ Found {n.get('number')} ({n.get('name') or a.get('name') or 'WhatsApp'}) — account and number IDs "
              "filled in. Next: press “Check connection”.", "ok")
    elif not nums:
        flash("⚠️ The WhatsApp account has no phone number on the Cloud API yet. Add it in WhatsApp Manager → Phone "
              "numbers.", "error")
    else:
        flash(f"Found {len(nums)} numbers — choose the company number below.", "ok")
    return redirect(request.path + "#steps")


def _save_pick(db, waba, pid, number):
    from .. import integrations as IG
    vals = {"WHATSAPP_BUSINESS_ACCOUNT_ID": str(waba), "WHATSAPP_PHONE_NUMBER_ID": str(pid)}
    if number:
        digits = "".join(ch for ch in number if ch.isdigit() or ch == "+")
        vals["WHATSAPP_DISPLAY_NUMBER"] = digits if digits.startswith("+") else "+" + digits
    IG.save(db, g.user, {k: v for k, v in vals.items() if k in IG.SETTINGS})
    g.pop("_integration_overlay", None)


def _wa_pick(db):
    import json as _json
    raw = db.scalar("SELECT value FROM integration_settings WHERE key = ?", (DISCOVERED_KEY,)) or "[]"
    waba, pid = request.form.get("waba"), request.form.get("pid")
    for a in _json.loads(raw):
        for n in a["numbers"]:
            if a["id"] == waba and n["id"] == pid:
                try:
                    _save_pick(db, waba, pid, n.get("number"))
                    flash(f"✅ {n.get('number')} is now the company number. Next: press “Check connection”.", "ok")
                except ValidationError as e:
                    flash(" ".join(str(v) for v in e.errors.values()), "error")
                return redirect(request.path + "#steps")
    flash("That number isn't in the list any more — press “Find my numbers” again.", "error")
    return redirect(request.path + "#steps")


@bp.route("/templates", methods=["GET", "POST"])
@require("settings.manage")
def templates():
    from .. import messaging
    from ..domain import inbox as I
    db = get_db()
    I.ensure_templates(db)
    from .. import meta_templates as MT
    if request.method == "POST" and request.form.get("action") == "meta_submit":
        # Meta takes a few seconds per template - more than one page request may last - so it runs in the background
        # and the admin gets an alert with the result.
        from .. import background
        from ..domain import tasks as T
        uid = g.user["id"]

        def go(bdb):
            try:
                r = MT.submit_all(bdb, uid, current_app.config)
                msg = (f"Templates sent to Meta for approval: {len(r['submitted'])}"
                       + (f"; already in Meta: {r['already']}" if r["already"] else "")
                       + (f"; refused: " + "; ".join(f"{n} ({w})" for n, w in r["failed"]) if r["failed"] else "")
                       + ". Press Check with Meta once they are approved.")
            except Exception as e:  # noqa: BLE001
                msg = f"Sending templates to Meta stopped: {str(e)[:160]}"
            T.notify(bdb, uid, "system", msg[:480], "/admin/templates")
        if background.run(current_app._get_current_object(), "meta_submit", go):
            flash("Sending the templates to Meta now — it takes about a minute. You'll get an alert (🔔) with the "
                  "result; then press Check with Meta.", "ok")
        else:
            flash("Templates are already being sent to Meta — wait for the alert.", "ok")
        return redirect(url_for("admin.templates"))
    if request.method == "POST" and request.form.get("action") == "meta_check":
        try:
            c = MT.cross_check(db, g.user["id"], MT.fetch_meta_templates(current_app.config))
            flash(f"Checked with Meta: {c['approved']} approved and matching, {c['mismatch']} with different wording, "
                  f"{c['pending']} pending, {c['rejected']} rejected/paused, {c['missing']} not in Meta.", "ok")
        except ValueError as e:
            flash(str(e), "error")
        except Exception as e:  # network / Meta error: nothing changes
            flash(f"Could not reach Meta: {type(e).__name__}. Nothing was changed.", "error")
        return redirect(url_for("admin.templates"))
    if request.method == "POST":
        f = request.form
        try:
            I.save_template(db, g.user, f.get("key"), f.get("name"), f.get("category"), f.get("body"), f.get("status"),
                            f.get("provider_name"))
            flash("Template saved.", "ok")
        except ValidationError as e:
            flash(" ".join(str(v) for v in e.errors.values()), "error")
        return redirect(url_for("admin.templates"))
    rows = db.all("SELECT * FROM message_templates ORDER BY category, name")
    for r in rows:
        r["fields"] = messaging.placeholders(r["body"])
        r["meta_text"], r["meta_vars"] = MT.to_meta(r["body"])
        r["lint"] = MT.lint(r["key"], r["body"], r["meta_category"])
        r["live_ready"] = r["status"] == "provider_approved" and r["meta_status"] == "APPROVED" and not r["meta_issue"]
    replies = sum(1 for r in rows if r["meta_category"] == "REPLY")
    return render_template("admin/templates.html", rows=rows, edit=request.args.get("edit"), SAMPLES=MT.SAMPLES,
                           ready=sum(1 for r in rows if r["live_ready"]), replies=replies,
                           last_check=db.scalar("SELECT MAX(meta_checked_at) FROM message_templates"),
                           can_check=bool(messaging._cfg("WHATSAPP_BUSINESS_ACCOUNT_ID", current_app.config)
                                          and messaging._cfg("WHATSAPP_ACCESS_TOKEN", current_app.config)))


@bp.route("/outbox")
@require("settings.manage")
def outbox():
    from flask import current_app
    from .. import messaging
    db = get_db()
    rows = db.all("SELECT e.*, u.full_name FROM email_outbox e LEFT JOIN users u ON u.id = e.user_id "
                  "ORDER BY e.id DESC LIMIT 50")
    return render_template("admin/outbox.html", rows=rows, provider=messaging.email_provider(current_app.config))


# -- One-time database move (MOVE_TARGET_URL → copy → point DATABASE_URL at it) -------------------------------------
def _host(url: str | None) -> str | None:
    """Only the server name of a database address — never the user name or password."""
    import re as _re
    m = _re.search(r"@([^/:?]+)", url or "")
    return m.group(1) if m else None


def _no_password(url: str) -> str:
    import re as _re
    return _re.sub(r"://([^:@/]+):[^@]*@", lambda m: "://" + m.group(1) + "@", url or "")


def _move_status(db) -> dict:
    import json as _json
    row = db.one("SELECT note FROM automation_settings WHERE key = 'dbmove'")
    try:
        return _json.loads(row["note"]) if row and row["note"] else {}
    except ValueError:
        return {}


def _save_move_status(db, status: dict) -> None:
    import json as _json
    db.execute("DELETE FROM automation_settings WHERE key = 'dbmove'")
    db.insert("automation_settings", {"key": "dbmove", "enabled": 0, "note": _json.dumps(status),
                                      "updated_at": now_iso()})


def _run_move(db, target_url):
    from ..db import Database
    from ..dbmove import copy
    _save_move_status(db, {"state": "copying", "at": now_iso()})
    target = None
    try:
        target = Database(target_url)  # inside try: a bad address must show as failed, not "copying" forever
        res = copy(db, target)
        _save_move_status(db, {"state": "done" if not res["mismatch"] else "mismatch", "at": now_iso(),
                               "tables": res["tables"], "rows": res["rows"], "mismatch": res["mismatch"]})
    except Exception as e:  # noqa: BLE001 — shown on the page; the old database is untouched
        _save_move_status(db, {"state": "failed", "at": now_iso(), "error": str(e)[:400]})
    finally:
        if target is not None:
            target.close()


@bp.route("/database-move", methods=["GET", "POST"])
@require("settings.manage")
def database_move():
    import os
    from .. import background
    db = get_db()
    target = os.environ.get("MOVE_TARGET_URL", "")
    current = current_app.config["DATABASE_URL"]
    if request.method == "POST":
        if not target:
            flash("Add MOVE_TARGET_URL in Render first (the new database address).", "error")
        elif _no_password(target) == _no_password(current):
            flash("The new address points at the database already in use. Nothing to copy.", "error")
        else:
            audit.record(db, g.user["id"], "database.move_copy", "database", None, {"to": _host(target)})
            background.run(current_app._get_current_object(), "dbmove", _run_move, target)
            flash("Copying started — this page updates by itself. Please ask the team not to edit records "
                  "for a few minutes.", "ok")
        return redirect(url_for("admin.database_move"))
    st = _move_status(db)
    if st.get("state") == "copying" and (st.get("at") or "") < to_iso(now_utc() - timedelta(minutes=15)):
        st = {"state": "failed", "error": "the copy did not finish (the server may have restarted)"}  # allow retry
    from ..dbmove import counts
    resp = make_response(render_template("admin/dbmove.html", current_host=_host(current), target_host=_host(target),
                                         status=st, counts=counts(db) if st.get("state") != "copying" else {}))
    if st.get("state") == "copying":
        resp.headers["Refresh"] = "4"
    return resp
