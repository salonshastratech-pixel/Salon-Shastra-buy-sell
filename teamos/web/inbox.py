"""WhatsApp team inbox, batches, webhook endpoint, integrations/templates admin and reports (Milestone 7)."""
import json
import uuid

from flask import (Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, url_for)

from .. import audit, messaging
from ..db import get_db
from ..domain import broadcast as BC
from ..domain import smart as SMART
from ..domain import buyers as B
from ..domain import sellers as S
from ..domain import inbox as I
from ..domain import reports as R
from ..domain import tasks as I_T
from ..domain.errors import ValidationError
from ..permissions import user_can
from ..security import login_required, require
from ..timeutil import now_iso, parse_local_input
from .sellers import _active_users

bp = Blueprint("inbox", __name__, url_prefix="/inbox")
webhook = Blueprint("public_webhook", __name__, url_prefix="/webhooks")
reports_bp = Blueprint("reports", __name__, url_prefix="/reports")

CONV_SELECT = ("SELECT v.*, c.full_name AS contact_name, u.full_name AS assignee_name, lu.full_name AS last_by_name, "
               "(SELECT body FROM messages m WHERE m.conversation_id = v.id ORDER BY m.id DESC LIMIT 1) AS last_body "
               "FROM conversations v LEFT JOIN contacts c ON c.id = v.contact_id LEFT JOIN users u ON u.id = v.assigned_to "
               "LEFT JOIN users lu ON lu.id = v.last_outbound_by ")
QUEUES = {"mine": ("Assigned to me", "v.status = 'open' AND v.assigned_to = ?"),
          "unassigned": ("Unassigned", "v.status = 'open' AND v.assigned_to IS NULL AND v.contact_id IS NOT NULL"),
          "unmatched": ("Unknown numbers", "v.status = 'open' AND v.contact_id IS NULL"),
          "open": ("All open", "v.status = 'open'"), "closed": ("Closed", "v.status = 'closed'")}


def _v2(db) -> bool:
    """PRD v2 Phase 1: the 3-column inbox with the lead card (switch "inbox_workspace_v2", off by default)."""
    from ..domain import features as FT
    return FT.is_on(db, "inbox_workspace_v2")


def _due_cond() -> str:
    """Chats whose person has a call / task due by the end of today (India time)."""
    from datetime import datetime, time, timedelta
    from ..timeutil import IST, to_iso
    eod = to_iso(datetime.combine(datetime.now(IST).date(), time(23, 59, 59), IST))
    assert "'" not in eod
    open_ac = "('new','attempting','counselling','visit_booked','visited','slot_booked','on_hold')"
    open_st = "('new','attempting','screening','interview','approved','proposed','on_hold')"
    return ("v.status = 'open' AND (EXISTS (SELECT 1 FROM tasks t WHERE t.status = 'open' AND t.due_at <= '" + eod +
            "' AND ((t.entity_type = 'opportunity' AND t.entity_id IN (SELECT o.id FROM opportunities o JOIN contacts c "
            "ON c.id = o.contact_id WHERE c.phone_normalized = v.phone)) OR (t.entity_type = 'academy_lead' AND "
            "t.entity_id IN (SELECT a.id FROM academy_leads a WHERE a.phone_normalized = v.phone)) OR (t.entity_type = "
            "'staff_candidate' AND t.entity_id IN (SELECT s.id FROM staff_candidates s WHERE s.phone_normalized = "
            "v.phone)) OR (t.entity_type = 'inquiry' AND t.entity_id IN (SELECT i.id FROM inquiries i WHERE "
            "i.phone_normalized = v.phone)))) OR EXISTS (SELECT 1 FROM academy_leads a WHERE a.phone_normalized = "
            "v.phone AND a.stage IN " + open_ac + " AND a.next_follow_up_at <= '" + eod + "') OR EXISTS (SELECT 1 FROM "
            "staff_candidates s WHERE s.phone_normalized = v.phone AND s.stage IN " + open_st +
            " AND s.next_follow_up_at <= '" + eod + "'))")


def _tag_arg(db) -> int | None:
    """?tag=<id> — only chats of people with that tag (new inbox + tags switch)."""
    tag = request.args.get("tag", type=int)
    if not tag or not _v2(db):
        return None
    from ..domain import features as FT
    return tag if FT.is_on(db, "lead_buckets_tags") else None


def _queues(db) -> dict:
    if not _v2(db):
        return QUEUES
    return {"open": ("All open chats", "v.status = 'open'"),
            "mine": ("Assigned to me", "v.status = 'open' AND v.assigned_to = ?"),
            "unassigned": ("Nobody's yet", "v.status = 'open' AND v.assigned_to IS NULL"),
            "unread": ("Not read yet", "v.status = 'open' AND v.unread > 0"),
            "waiting": ("They wrote last — waiting for us", "v.status = 'open' AND v.last_inbound_at IS NOT NULL AND "
                        "(v.last_outbound_at IS NULL OR v.last_outbound_at < v.last_inbound_at)"),
            "due": ("A call or task is due today", _due_cond()),
            "closed": ("Resolved", "v.status = 'closed'")}


def _msg(e):
    return " ".join(str(v) for v in e.errors.values())


def _list_rows(db, q):
    """The chats, newest first — but anyone waiting 15+ minutes for an answer goes to the top, longest wait first."""
    from ..domain import chat_care as CC
    cond = _queues(db)[q][1]
    tag = _tag_arg(db)
    if tag:
        from ..domain import tags as TG
        cond = f"({cond}) AND " + TG.chat_phones_sql(tag)
    params = [g.user["id"]] if "?" in cond else []
    rows = [CC.decorate(r) for r in db.all(CONV_SELECT + f"WHERE {cond} ORDER BY v.unread DESC, v.last_message_at "
                                                         "DESC LIMIT 200", params)]
    waiting = sorted((r for r in rows if r["waiting_label"] and r["status"] == "open"), key=lambda r: -r["waiting_min"])
    return waiting + [r for r in rows if not (r["waiting_label"] and r["status"] == "open")]


def _queue():
    q = request.args.get("q", "mine")
    return q if q in _queues(get_db()) else "mine"


def _chat_ctx(db, conv_id: int) -> dict:
    """Everything the open chat needs (messages, records, owner, what may be sent)."""
    from ..domain import chat_care as CC
    conv = db.one(CONV_SELECT + "WHERE v.id = ?", (conv_id,))
    if not conv:
        abort(404)
    CC.decorate(conv)
    if conv["unread"] and conv["assigned_to"] in (None, g.user["id"]):
        db.update("conversations", conv_id, {"unread": 0})
        conv["unread"] = 0
    from ..domain.chat_view import shape
    msgs = shape(db.all("SELECT m.*, u.full_name AS by_name FROM messages m LEFT JOIN users u ON u.id = m.sent_by "
                        "WHERE conversation_id = ? ORDER BY m.id", (conv_id,)), db=db)
    links = db.all("SELECT o.id, o.ref_code, o.kind, o.stage, b.name AS salon_name FROM conversation_links l "
                   "JOIN opportunities o ON o.id = l.opportunity_id LEFT JOIN salon_businesses b ON b.id = o.business_id "
                   "WHERE l.conversation_id = ?", (conv_id,))
    if conv["contact_id"]:
        other = db.all("SELECT o.id, o.ref_code, o.kind, o.stage FROM opportunities o WHERE o.contact_id = ? AND o.id NOT IN "
                       "(SELECT opportunity_id FROM conversation_links WHERE conversation_id = ?)", (conv["contact_id"], conv_id))
    else:
        other = []
    I.ensure_templates(db)
    templates = I.usable_templates(db, messaging.whatsapp_status(current_app.config)["live"])
    for t in templates:
        t["fields"] = [p for p in messaging.placeholders(t["body"]) if p not in ("name", "sender")]
    blocks, warns = I.check_send(db, g.user, conv["contact_id"], "service") if conv["contact_id"] else (["unknown number — link it to a record first"], [])
    search = request.args.get("find", "").strip()
    found = []
    if search and not conv["contact_id"]:
        like = f"%{search.lower()}%"
        found = db.all("SELECT o.id, o.ref_code, o.kind, c.full_name, c.phone_normalized FROM opportunities o JOIN contacts c "
                       "ON c.id = o.contact_id WHERE lower(c.full_name) LIKE ? OR lower(o.ref_code) LIKE ? OR "
                       "c.phone_normalized LIKE ? LIMIT 10", (like, like, like))
    from ..domain import chat_tools as CT
    quick = CT.for_chat(db, conv)
    people = CT.person(db, conv)
    return dict(quick=quick, people=people, conv=conv, msgs=msgs, links=links, other=other, templates=templates, blocks=blocks, warns=warns,
                window_open=_window_open(conv), found=found, search=search, users=_active_users(db),
                reply_from=I.number_label(db, I.sender_number(db, g.user, conv, free_text=True)),
                template_from=I.number_label(db, I.sender_number(db, g.user)))


def _window_open(conv) -> bool:
    from datetime import timedelta
    from ..timeutil import now_utc, to_iso
    return bool(conv["last_inbound_at"] and conv["last_inbound_at"] >= to_iso(now_utc() - timedelta(hours=24)))


def _window_ends(conv) -> str | None:
    """When the free-reply window closes (for the live countdown)."""
    from datetime import timedelta
    from ..timeutil import parse_iso, to_iso
    if not _window_open(conv):
        return None
    return to_iso(parse_iso(conv["last_inbound_at"]) + timedelta(hours=24))


EVENT_KINDS = ("stage_change", "call", "assignment")


def _with_events(db, conv, msgs) -> list:
    """The person's record events (calls, stage changes, owner changes, hot / warm / cold) as small lines in the chat,
    in time order. They are shown only — never sent."""
    from ..domain import inbox_card as IC
    if not msgs:
        return msgs
    recs = IC._records(db, conv)
    if not recs:
        return msgs
    since = msgs[0]["created_at"]
    rows = []
    for r in recs:
        rows += db.all("SELECT a.kind, a.body, a.call_outcome, a.at, u.full_name AS who FROM activities a LEFT JOIN users u "
                       "ON u.id = a.actor_id WHERE a.entity_type = ? AND a.entity_id = ? AND a.at >= ? AND (a.kind IN "
                       "('stage_change', 'call', 'assignment') OR (a.kind = 'note' AND a.body LIKE 'Marked %')) "
                       "ORDER BY a.at LIMIT 50", (r["etype"], r["id"], since))
    if not rows:
        return msgs
    from ..domain import tasks as T
    ev = []
    for a in rows:
        icon = {"call": "📞", "stage_change": "➡️", "assignment": "👤"}.get(a["kind"], "🏷")
        what = (T.CALL_OUTCOME_LABELS.get(a["call_outcome"] or "", "") + " — " if a["kind"] == "call" and
                a["call_outcome"] else "") + (a["body"] or ("Call logged" if a["kind"] == "call" else ""))
        ev.append({"id": 0, "event": True, "kind": "system", "provider": "internal", "direction": "out",
                   "created_at": a["at"], "body": f"{icon} {a['who'] or 'TeamOS'}: {what[:200]}"})
    return sorted(msgs + ev, key=lambda m: m["created_at"])


def _panel(conv_id: int | None):
    """The inbox: chats on the left, the open conversation (whole chat + reply box) on the right."""
    db = get_db()
    q = _queue()
    ctx = _chat_ctx(db, conv_id) if conv_id else {"conv": None}
    if conv_id and "q" not in request.args:
        q = "open" if ctx["conv"]["status"] == "open" else "closed"     # the chat shows up in the list beside it
    queues = _queues(db)
    counts = {k: db.scalar("SELECT COUNT(*) FROM conversations v WHERE " + c, [g.user["id"]] if "?" in c else [])
              for k, (_l, c) in queues.items()}
    uncertain = db.all("SELECT m.*, v.phone, c.full_name AS contact_name FROM messages m JOIN conversations v ON v.id = "
                       "m.conversation_id LEFT JOIN contacts c ON c.id = v.contact_id WHERE m.status = 'uncertain' "
                       "ORDER BY m.id DESC")
    team_numbers = db.all("SELECT full_name, wa_phone_number_id FROM users WHERE wa_phone_number_id IS NOT NULL AND "
                          "is_active = 1 ORDER BY full_name")
    if _v2(db):
        from ..domain import inbox_card as IC
        extra = {}
        if ctx.get("conv"):
            from ..domain import buckets as BK
            from ..domain import tags as TG
            from ..domain import features as FT
            extra = {"card": IC.card(db, ctx["conv"]), "TEMPS": IC.TEMPS, "now_iso": now_iso(), "BUCKETS": BK.BUCKETS,
                     "all_tags": TG.all_tags(db) if FT.is_on(db, "lead_buckets_tags") else [],
                     "last_mid": ctx["msgs"][-1]["id"] if ctx["msgs"] else 0,
                     "window_ends": _window_ends(ctx["conv"])}
            ctx["msgs"] = _with_events(db, ctx["conv"], ctx["msgs"])
        from ..domain import features as FT
        tag_list = (db.all("SELECT id, name FROM tags ORDER BY lower(name)") if FT.is_on(db, "lead_buckets_tags")
                    else [])
        return render_template("inbox/workspace.html", rows=_list_rows(db, q), q=q, counts=counts, QUEUES=queues,
                               tag=_tag_arg(db), tag_list=tag_list,
                               uncertain=uncertain, team_numbers=team_numbers, STATUS=I.STATUS_LABELS,
                               wa=messaging.whatsapp_status(current_app.config), **ctx, **extra)
    return render_template("inbox/index.html", rows=_list_rows(db, q), q=q, counts=counts, QUEUES=QUEUES,
                           uncertain=uncertain, team_numbers=team_numbers, STATUS=I.STATUS_LABELS,
                           wa=messaging.whatsapp_status(current_app.config), **ctx)


@bp.route("/media/<int:mid>")
@require("crm.view")
def media(mid):
    """A photo / voice note / file a customer sent (kept encrypted; only signed-in team members can open it)."""
    from ..domain import wa_media_in as WM
    got = WM.read(get_db(), mid)
    if not got:
        abort(404)
    data, mime, name = got
    headers = {"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"}
    if not mime.startswith(("image/", "audio/", "video/")):
        headers["Content-Disposition"] = f'attachment; filename="{(name or "file").replace(chr(34), "")}"'
    return Response(data, mimetype=mime, headers=headers)


@bp.route("/quick-replies", methods=["GET", "POST"])
@require("crm.view")
def quick_replies():
    """Saved chat replies (type "/" in a chat). Everyone uses them; admins add, change and remove them."""
    from ..domain import chat_tools as CT
    db = get_db()
    admin = user_can(db, g.user, "settings.manage")
    if request.method == "POST":
        if not admin:
            abort(403)
        f = request.form
        try:
            if f.get("delete"):
                CT.delete(db, int(f["delete"]))
                flash("Removed.", "ok")
            else:
                CT.save(db, g.user, int(f.get("id") or 0) or None, f.get("shortcut"), f.get("body"))
                flash("Saved.", "ok")
        except ValidationError as e:
            flash(_msg(e), "error")
        return redirect(url_for("inbox.quick_replies"))
    return render_template("inbox/quick_replies.html", rows=CT.all_replies(db), admin=admin)


@bp.route("/approvals", methods=["GET", "POST"])
@require("settings.manage")
def approvals():
    """Marketing messages (Meta charges for them) waiting for an admin: send or drop, one by one or all."""
    db = get_db()
    if request.method == "POST":
        decision = request.form.get("decision")
        approve = decision in ("approve", "approve_all")
        ids = [int(x) for x in request.form.getlist("ids") if x.isdigit()]
        if decision == "approve_all":
            ids = [a["id"] for a in I.approvals(db)]
        if not ids:
            flash("Tick at least one message.", "warn")
        else:
            r = I.decide_approvals(db, g.user, ids, approve)
            flash(f"Sent {r['sent']}" + (f", failed {r['failed']}" if r["failed"] else "") if approve
                  else f"Dropped {r['rejected']}.", "ok" if not r["failed"] else "warn")
        return redirect(url_for("inbox.approvals"))
    return render_template("inbox/approvals.html", rows=I.approvals(db), done=I.approvals(db, "done"))


@bp.route("/")
@require("crm.view")
def index():
    return _panel(request.args.get("c", type=int))


@bp.route("/<int:conv_id>")
@require("crm.view")
def thread(conv_id):
    return _panel(conv_id)


@bp.route("/<int:conv_id>/export")
@require("crm.view")
def export_one(conv_id):
    """Download this chat: ?fmt=txt (like WhatsApp's own export) or ?fmt=csv (opens in Excel)."""
    from ..domain import chat_export as CX
    db = get_db()
    if not db.one("SELECT id FROM conversations WHERE id = ?", (conv_id,)):
        abort(404)
    fmt = "csv" if request.args.get("fmt") == "csv" else "txt"
    body, mime, name = CX.one(db, g.user, conv_id, fmt)
    return Response(body, mimetype=mime + "; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@bp.route("/export")
@require("users.manage")
def export_all():
    """Admin: every chat with messages between two dates, as one Excel sheet (.csv) or a .zip of chats."""
    from ..domain import chat_export as CX
    db = get_db()
    fmt = request.args.get("fmt")
    if fmt not in ("csv", "zip"):
        from datetime import datetime, timedelta

        from ..timeutil import IST
        today = datetime.now(IST).date()
        return render_template("inbox/export.html", d_from=(today - timedelta(days=30)).isoformat(),
                               d_to=today.isoformat())
    body, mime, name, n = CX.all_chats(db, g.user, request.args.get("from"), request.args.get("to"), fmt,
                                       request.args.get("notes") != "0")
    return Response(body, mimetype=mime, headers={"Content-Disposition": f'attachment; filename="{name}"',
                                                  "Cache-Control": "no-store"})


@bp.route("/<int:conv_id>/bot", methods=["POST"])
@require("crm.view")
def bot_toggle(conv_id):
    """Switch the automatic replies back on for this chat (or pause them by hand)."""
    from ..domain import chat_care as CC
    db = get_db()
    if not db.one("SELECT id FROM conversations WHERE id = ?", (conv_id,)):
        abort(404)
    if request.form.get("do") == "pause":
        CC.pause_bot(db, conv_id, g.user["id"])
        flash("Automatic replies paused for this chat.", "ok")
    else:
        CC.resume_bot(db, conv_id)
        flash("Automatic replies are back on for this chat.", "ok")
    return redirect(url_for("inbox.thread", conv_id=conv_id))


@bp.route("/list")
@require("crm.view")
def chat_list():
    """Live refresh of the chat list (HTML items + the unread total)."""
    from flask import jsonify
    db = get_db()
    q = _queue()
    conv = {"id": request.args.get("c", type=int)}
    html = render_template("inbox/_list.html", rows=_list_rows(db, q), q=q, conv=conv)
    return jsonify({"html": html, "unread": db.scalar("SELECT COALESCE(SUM(unread), 0) FROM conversations WHERE "
                                                      "status = 'open'")})


@bp.route("/<int:conv_id>/poll")
@require("crm.view")
def poll(conv_id):
    """New messages (and status changes) in the open chat since the last one the page has."""
    from flask import jsonify
    db = get_db()
    conv = db.one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    if not conv:
        abort(404)
    after = request.args.get("after", 0, type=int)
    from ..domain.chat_view import shape, tick
    new = db.all("SELECT m.*, u.full_name AS by_name FROM messages m LEFT JOIN users u ON u.id = m.sent_by "
                 "WHERE conversation_id = ? AND m.id > ? ORDER BY m.id", (conv_id, after))
    if new:          # the message before, so a tap on its buttons shows as a tap
        new = shape(new, db.one("SELECT * FROM messages WHERE conversation_id = ? AND id <= ? ORDER BY id DESC LIMIT 1",
                                (conv_id, after)), db=db)
    if new and conv["unread"] and conv["assigned_to"] in (None, g.user["id"]):
        db.update("conversations", conv_id, {"unread": 0})
    # delivery ticks of the recent outgoing messages change after they are shown
    recent = db.all("SELECT id, status FROM messages WHERE conversation_id = ? AND direction = 'out' AND id <= ? "
                    "ORDER BY id DESC LIMIT 20", (conv_id, after))
    html = render_template("inbox/_bubbles.html", msgs=new, STATUS=I.STATUS_LABELS,
                           prev_day=request.args.get("day", "")) if new else ""
    from ..timeutil import fmt_ist
    return jsonify({"html": html, "last": new[-1]["id"] if new else after,
                    "day": fmt_ist(new[-1]["created_at"], "%a %d %b %Y") if new else request.args.get("day", ""),
                    "status": {r["id"]: {"s": r["status"], "t": tick(r["status"])[0], "title": tick(r["status"])[1]}
                               for r in recent},
                    "window_open": _window_open(conv)})


def _back(conv_id):
    return redirect(url_for("inbox.thread", conv_id=conv_id))


def _opp_for(db, conv):
    return db.scalar("SELECT opportunity_id FROM conversation_links WHERE conversation_id = ? ORDER BY linked_at DESC "
                     "LIMIT 1", (conv["id"],))


@bp.route("/<int:conv_id>/card", methods=["POST"])
@login_required
def card_action(conv_id):
    """Lead card beside the chat (new inbox): log the call or set hot / warm / cold on the person's record."""
    from ..domain import inbox_card as IC
    from ..domain import wa_auto as W
    from ..domain.errors import PermissionDenied
    db = get_db()
    if not _v2(db):
        abort(404)
    conv = db.one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    if not conv:
        abort(404)
    f = request.form
    etype, rid = f.get("etype") or "", f.get("rid", type=int) or 0
    try:
        if f.get("do") == "call":
            res = IC.log_call(db, g.user, conv, etype, rid, f)
            flash("Call logged on the record.", "ok")
            W.tell(res)
        elif f.get("do") == "temp":
            IC.set_temp(db, g.user, conv, etype, rid, f.get("temp") or "")
            flash("Saved.", "ok")
        elif f.get("do") in ("tag_add", "tag_remove", "lost"):
            from ..domain import features as FT
            from ..domain import tags as TG
            if not FT.is_on(db, "lead_buckets_tags"):
                abort(404)
            if not IC.belongs(db, conv, etype, rid):
                raise ValidationError({"record": "That record isn't this person's."})
            if f.get("do") == "tag_add":
                t = TG.add(db, g.user, etype, rid, f.get("tag") or "")
                flash(f"Tagged: {t['name']}.", "ok")
            elif f.get("do") == "tag_remove":
                TG.remove(db, g.user, etype, rid, f.get("tag_id", type=int) or 0)
                flash("Tag removed.", "ok")
            else:
                IC.mark_lost(db, g.user, conv, etype, rid, f.get("reason") or "")
                flash("Marked lost.", "ok")
        else:
            abort(400)
    except PermissionDenied:
        abort(403)
    except ValidationError as e:
        flash(_msg(e) if isinstance(e.errors, dict) else str(e.errors), "error")
    return redirect(url_for("inbox.thread", conv_id=conv_id, q=f.get("q") or None) + "#lead-card")


@bp.route("/<int:conv_id>/send", methods=["POST"])
@require("crm.log_activity")
def send(conv_id):
    """Send from the chat. The inbox's reply box posts here in the background (JSON answer, the page stays put);
    without JavaScript it is a normal form post that comes back to the chat."""
    db = get_db()
    conv = db.one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    if not conv:
        abort(404)
    f = request.form
    note, level = _send(db, conv, f)
    if _wants_json():
        from flask import jsonify
        return jsonify({"ok": level == "ok", "message": note})
    flash(note, level)
    return _back(conv_id)


def _send(db, conv, f) -> tuple[str, str]:
    def said(m):
        return (f"Message {I.STATUS_LABELS[m['status']].lower()}." + (f" {m['detail']}" if m.get("detail") else ""),
                "error" if m["status"] in ("failed", "uncertain") else "ok")
    if not conv["contact_id"]:
        if f.get("mode") != "text":
            return "Link this number to a buyer or seller before sending a template.", "error"
        try:
            return said(I.reply_unmatched(db, g.user, conv["id"], f.get("text")))
        except ValidationError as e:
            return _msg(e), "error"
    try:
        if f.get("mode") == "text":
            m = I.send(db, g.user, contact_id=conv["contact_id"], opportunity_id=_opp_for(db, conv), text=f.get("text"),
                       acknowledge=f.get("acknowledge") == "1")
        else:
            name = db.scalar("SELECT full_name FROM contacts WHERE id = ?", (conv["contact_id"],)).split()[0]
            variables = {k[4:]: v for k, v in f.items() if k.startswith("var_")}
            m = I.send(db, g.user, contact_id=conv["contact_id"], opportunity_id=_opp_for(db, conv),
                       template_key=f.get("template_key"), variables={"name": name,
                                                                      "sender": g.user["full_name"].split()[0], **variables},
                       acknowledge=f.get("acknowledge") == "1")
        return said(m)
    except I.CollisionWarning as w:
        return w.message + " Tick 'send anyway' to confirm.", "error"
    except ValidationError as e:
        return _msg(e), "error"


def _wants_json() -> bool:
    return request.headers.get("X-Requested-With") == "fetch"


@bp.route("/<int:conv_id>/action", methods=["POST"])
@login_required
def action(conv_id):
    db = get_db()
    f = request.form
    try:
        a = f.get("action")
        if a == "assign":
            I.assign(db, g.user, conv_id, int(f.get("user_id") or 0) or None, f.get("note"))
        elif a == "link":
            I.link(db, g.user, conv_id, int(f.get("opportunity_id") or 0))
        elif a == "note":
            from ..domain import chat_tools as CT
            CT.team_note(db, g.user, conv_id, f.get("note"))
        elif a in ("close", "reopen"):
            I.set_status(db, g.user, conv_id, "closed" if a == "close" else "open")
        else:
            abort(400)
        flash("Done.", "ok")
    except ValidationError as e:
        flash(_msg(e), "error")
    return _back(conv_id)


@bp.route("/messages/<int:mid>/resolve", methods=["POST"])
@login_required
def resolve(mid):
    db = get_db()
    m = db.one("SELECT conversation_id FROM messages WHERE id = ?", (mid,))
    if not m:
        abort(404)
    try:
        I.resolve_uncertain(db, g.user, mid, request.form.get("outcome"))
        flash("Recorded. You can send again if it did not arrive.", "ok")
    except ValidationError as e:
        flash(_msg(e), "error")
    return _back(m["conversation_id"])


@bp.route("/start/<int:opp_id>", methods=["POST"])
@require("crm.view")
def start(opp_id):
    """Open (or create) the WhatsApp conversation for a buyer/seller record."""
    db = get_db()
    o = db.one("SELECT o.id, c.id AS contact_id, c.phone_normalized FROM opportunities o JOIN contacts c ON "
               "c.id = o.contact_id WHERE o.id = ?", (opp_id,))
    if not o or not o["phone_normalized"]:
        abort(404)
    with db:
        conv = I.conversation_for(db, o["phone_normalized"], o["contact_id"])
        db.execute("INSERT INTO conversation_links (conversation_id, opportunity_id, linked_by, linked_at) SELECT ?, ?, ?, ? "
                   "WHERE NOT EXISTS (SELECT 1 FROM conversation_links WHERE conversation_id = ? AND opportunity_id = ?)",
                   (conv["id"], opp_id, g.user["id"], now_iso(), conv["id"], opp_id))
    return _back(conv["id"])


@bp.route("/wa/<int:opp_id>", methods=["POST"])
@require("crm.log_activity")
def wa_open(opp_id):
    """One-click WhatsApp. With the WhatsApp Business API live, open the record's conversation in TeamOS; until then
    open WhatsApp itself (phone app or WhatsApp Web) with a ready greeting, and note it on the record."""
    from urllib.parse import quote
    db = get_db()
    o = db.one("SELECT o.id, o.kind, c.do_not_contact, c.full_name, c.phone_normalized FROM opportunities o "
               "JOIN contacts c ON c.id = o.contact_id WHERE o.id = ?", (opp_id,))
    if not o or not o["phone_normalized"]:
        abort(404)
    ep = "sellers.detail" if o["kind"] == "seller" else "buyers.detail"
    if o["do_not_contact"]:
        flash("This person asked not to be contacted.", "error")
        return redirect(url_for(ep, opp_id=opp_id))
    from ..domain import wa_health as H
    if request.form.get("via") != "phone" and H.usable(db, current_app.config):
        return start(opp_id)
    digits = "".join(ch for ch in o["phone_normalized"] if ch.isdigit())
    digits = "91" + digits if len(digits) == 10 else digits
    first = (o["full_name"] or "").split(" ")[0] or "Sir/Madam"
    me = (g.user.get("full_name") or "").split(" ")[0]
    text = f"Hello {first}, this is {me} from Salon Shastra." if me else f"Hello {first}, greetings from Salon Shastra."
    with db:
        I_T.add_activity(db, g.user["id"], "opportunity", opp_id, "note", "WhatsApp opened from TeamOS (personal WhatsApp)")
        from ..domain.timeline import mark_contacted
        mark_contacted(db, opp_id)
    return redirect(f"https://wa.me/{digits}?text={quote(text)}")


PHONE_ENTITIES = {"academy_lead": ("academy_leads", "academy.lead", "lead_id"),
                  "staff_candidate": ("staff_candidates", "staff.candidate", "cid"),
                  "inquiry": ("inquiries", "others.detail", "iid")}


@bp.route("/wa-phone", methods=["POST"])
@require("crm.log_activity")
def wa_phone():
    """One-click WhatsApp for any record with a mobile (Academy, Staff, Others): the TeamOS chat on the company
    number when it works, otherwise the team member's own WhatsApp with a ready greeting. Noted on the record."""
    from urllib.parse import quote

    from ..domain import tasks as T_
    from ..domain import wa_health as H
    db = get_db()
    ent, rid = request.form.get("entity"), int(request.form.get("id") or 0)
    if ent not in PHONE_ENTITIES:
        abort(404)
    table, ep, arg = PHONE_ENTITIES[ent]
    row = db.one(f"SELECT * FROM {table} WHERE id = ?", (rid,))
    phone = (row or {}).get("alt_phone") if ent == "inquiry" and (row or {}).get("alt_phone") else \
        (row or {}).get("phone_normalized")
    if not row or not phone:
        abort(404)
    if row.get("do_not_contact"):
        flash("This person asked not to be contacted.", "error")
        return redirect(url_for(ep, **{arg: rid}))
    if request.form.get("via") != "phone" and H.usable(db, current_app.config):
        with db:
            conv = I.conversation_for(db, phone, row.get("contact_id"))
            T_.add_activity(db, g.user["id"], ent, rid, "note", "WhatsApp chat opened in TeamOS (company number)")
        return _back(conv["id"])
    digits = "".join(ch for ch in phone if ch.isdigit())
    digits = "91" + digits if len(digits) == 10 else digits
    first = (row.get("full_name") or row.get("name") or "").split(" ")[0] or "Sir/Madam"
    me = (g.user.get("full_name") or "").split(" ")[0]
    text = f"Hello {first}, this is {me} from Salon Shastra." if me else f"Hello {first}, greetings from Salon Shastra."
    with db:
        T_.add_activity(db, g.user["id"], ent, rid, "note", "WhatsApp opened from TeamOS (own WhatsApp)")
    return redirect(f"https://wa.me/{digits}?text={quote(text)}")


@bp.route("/simulate", methods=["POST"])
@require("crm.view")
def simulate():
    """TEST-ONLY: pretend a customer sent a WhatsApp message (disabled when a live provider is configured)."""
    db = get_db()
    if messaging.whatsapp_status(current_app.config)["live"]:
        abort(404)
    phone = (request.form.get("phone") or "").strip()
    text = (request.form.get("text") or "").strip()
    if not phone or not text:
        flash("Enter a phone number and a message.", "error")
        return redirect(url_for("inbox.index"))
    m = I.record_inbound(db, phone, text, f"sim-{uuid.uuid4().hex[:16]}", provider="mock-whatsapp",
                         business_number_id=request.form.get("to_number") or None)
    flash("Simulated inbound message recorded (test only).", "ok")
    return _back(m["conversation_id"]) if m else redirect(url_for("inbox.index"))


# -- Batches -------------------------------------------------------------------------------------
@bp.route("/batches", methods=["GET", "POST"])
@require("crm.view")
def batches():
    db = get_db()
    I.ensure_templates(db)
    form, counted = {}, None
    if request.method == "GET" and request.args.get("prefill"):
        a = request.args
        form = {k: v for k, v in a.items()}
        for k in ("f_stages", "f_kinds", "f_statuses", "f_inq_statuses"):
            form[k] = a.getlist(k)
        counted = I.audience_count(db, "custom", {"kinds": a.getlist("f_kinds"), "statuses": a.getlist("f_statuses"),
                                                  "stages": a.getlist("f_stages"),
                                                  "inq_statuses": a.getlist("f_inq_statuses"),
                                                  "idle_days": a.get("f_idle_days")})
    if request.method == "POST":
        f = request.form
        form = {k: v for k, v in f.items()}
        for k in ("f_stages", "f_kinds", "f_statuses", "f_inq_statuses"):
            form[k] = f.getlist(k)
        filters = {"kind": f.get("f_kind"), "kinds": f.getlist("f_kinds"), "statuses": f.getlist("f_statuses"),
                   "inq_statuses": f.getlist("f_inq_statuses"), "status": f.get("f_status"),
                   "stages": f.getlist("f_stages"),
                   "city": f.get("f_city"), "locality": f.get("f_locality"), "source": f.get("f_source"),
                   "owner_id": f.get("f_owner_id"), "temperature": f.get("f_temperature"),
                   "idle_days": f.get("f_idle_days")}
        filters = {k: v for k, v in filters.items() if v}
        audience = f.get("audience") or "custom"
        if f.get("action") == "count":
            counted = I.audience_count(db, audience, filters) if audience in I.AUDIENCES else 0
        else:
            try:
                bid = I.create_batch(db, g.user, f.get("name"), f.get("template_key"), audience,
                                     {k[4:]: v for k, v in f.items() if k.startswith("var_") and v.strip()},
                                     filters if audience == "custom" else None)
                flash("Batch drafted — check who can receive it, then a reviewer approves it.", "ok")
                return redirect(url_for("inbox.batch", batch_id=bid))
            except ValidationError as e:
                flash(_msg(e), "error")
    rows = db.all("SELECT b.*, u.full_name AS by_name, a.full_name AS approver_name FROM batches b LEFT JOIN users u ON "
                  "u.id = b.created_by LEFT JOIN users a ON a.id = b.approved_by ORDER BY b.id DESC")
    stats = BC.list_stats(db, [r["id"] for r in rows[:50]])
    for r in rows:
        r["counts_d"] = json.loads(r["counts"]) if r["counts"] else None
        r["stats"] = stats.get(r["id"])
    templates = [t for t in I.usable_templates(db, messaging.whatsapp_status(current_app.config)["live"])
                 if I.batch_allowed(t)]
    for t in templates:
        t["fields"] = [p for p in messaging.placeholders(t["body"]) if p not in ("name", "sender")]
    stages = list(dict.fromkeys([(k, "Owner · " + v) for k, v in S.STAGE_LABELS.items()]
                                + [(k, "Buyer · " + v) for k, v in B.STAGE_LABELS.items()]))
    from ..domain import academy as AC
    from ..domain import inquiries as IQ
    from ..domain import staff as ST
    inq_statuses = list(dict.fromkeys([(k, ("Academy · " if kind == "academy" else "Job · ") + v)
                                       for kind, sts in IQ.STATUSES.items() for k, v in sts]))
    pick_groups = [("seller", "Salon owner stages", [("seller:" + k, v) for k, v in S.STAGES + S.HOLDING], "f_stages"),
                   ("buyer", "Investor / buyer stages", [("buyer:" + k, v) for k, v in B.STAGES + B.HOLDING],
                    "f_stages"),
                   ("academy", "Academy stages", [("academy:" + k, v) for k, v in AC.STAGES], "f_inq_statuses"),
                   ("job", "Staff candidate stages", [("job:" + k, v) for k, v in ST.STAGES], "f_inq_statuses")]
    return render_template("inbox/batches.html", rows=rows, templates=templates, AUDIENCES=I.AUDIENCES,
                           TYPES=BC.TYPES, OPP_STATUSES=BC.OPP_STATUSES, inq_statuses=inq_statuses,
                           pick_groups=pick_groups,
                           ideas=SMART.broadcast_ideas(db),
                           can_upload=user_can(db, g.user, "crm.assign"),
                           wa=messaging.whatsapp_status(current_app.config), form=form, counted=counted,
                           st=messaging.standing(db), stages=stages,
                           owners=db.all("SELECT id, full_name FROM users WHERE is_active = 1 AND role <> 'finance' "
                                         "ORDER BY full_name"),
                           sources=[r["source"] for r in db.all("SELECT DISTINCT source FROM opportunities WHERE "
                                                                "source IS NOT NULL ORDER BY source")])


@bp.route("/batches/count")
@require("crm.view")
def batch_count():
    """Live count while someone ticks types / stages on the bulk page."""
    a = request.args
    n = I.audience_count(get_db(), "custom", {"kinds": a.getlist("f_kinds"), "statuses": a.getlist("f_statuses"),
                                              "stages": a.getlist("f_stages"), "inq_statuses": a.getlist("f_inq_statuses"),
                                              "city": a.get("f_city"), "locality": a.get("f_locality"),
                                              "source": a.get("f_source"), "owner_id": a.get("f_owner_id"),
                                              "temperature": a.get("f_temperature"), "idle_days": a.get("f_idle_days")})
    from flask import jsonify
    return jsonify({"n": n})


@bp.route("/batches/upload", methods=["POST"])
@require("crm.assign")
def batch_upload():
    """Step 1 of a broadcast to a list: an Excel / CSV file or a Google Sheets link."""
    db = get_db()
    try:
        f = request.files.get("file")
        if f and f.filename:
            uid = BC.upload(db, g.user, f.filename, f.read())
        else:
            uid = BC.upload_link(db, g.user, request.form.get("link"))
        return redirect(url_for("inbox.batch_columns", uid=uid))
    except ValidationError as e:                   # shown inside the upload card, where the person is looking
        return redirect(url_for("inbox.batches", upload_error=_msg(e)[:300]) + "#upload")


@bp.route("/batches/upload/<int:uid>", methods=["GET", "POST"])
@require("crm.assign")
def batch_columns(uid):
    """Step 2: which tab, which column is the name / mobile, which column fills each blank of the template."""
    db = get_db()
    up = BC.load_upload(db, uid)
    if not up:
        flash("This upload has expired — upload the file again.", "error")
        return redirect(url_for("inbox.batches") + "#upload")
    if request.method == "POST":
        try:
            bid, rep = BC.create_from_upload(db, g.user, uid, request.form)
            flash(f"Batch drafted from {rep['rows']:,} rows: {rep['added']:,} people "
                  f"({rep['new_contacts']:,} new to TeamOS)"
                  + (f", {rep['invalid']:,} rows without a valid mobile" if rep["invalid"] else "")
                  + (f", {rep['duplicates']:,} repeated numbers" if rep["duplicates"] else "")
                  + (f", {rep['missing']:,} with an empty value (skipped)" if rep["missing"] else "") + ".", "ok")
            return redirect(url_for("inbox.batch", batch_id=bid))
        except ValidationError as e:
            flash(_msg(e), "error")
    tab = next((t for t in up["tabs"] if t["name"] == (request.values.get("tab") or "")), up["tabs"][0])
    live = messaging.whatsapp_status(current_app.config)["live"]
    templates = [t for t in I.usable_templates(db, live) if I.batch_allowed(t)]
    tkey = request.values.get("template_key") or (templates[0]["key"] if templates else "")
    t = next((x for x in templates if x["key"] == tkey), templates[0] if templates else None)
    return render_template("inbox/batch_columns.html", up=up, tab=tab, guess=BC.guess(tab["header"]),
                           templates=templates, t=t, blanks=BC.placeholders_to_fill(t) if t else [],
                           sample=tab["rows"][:5], form=request.form)


@bp.route("/batches/<int:batch_id>", methods=["GET", "POST"])
@require("crm.view")
def batch(batch_id):
    db = get_db()
    b = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    if not b:
        abort(404)
    if request.method == "POST":
        try:
            if request.form.get("action") == "approve":
                I.approve_batch(db, g.user, batch_id)
                flash("Batch approved. Eligibility is checked again for every person at the moment of sending.", "ok")
            elif request.form.get("action") == "send":
                c = I.send_batch(db, g.user, batch_id)
                if c.get("state") == "done":
                    flash(f"Batch sent: {c['sent']} sent, {c['suppressed']} skipped, {c['failed']} failed.", "ok")
                elif c.get("state") == "waiting":
                    flash(f"{c.get('sent', 0)} sent so far. {c.get('why')}", "warn")
                else:
                    flash("Sending started in the background — you can leave this page. Refresh to see progress.", "ok")
            elif request.form.get("action") == "test":
                BC.test_send(db, g.user, batch_id)
                flash("Test sent to your WhatsApp — check how it looks before sending to everyone.", "ok")
            elif request.form.get("action") == "schedule":
                when = parse_local_input(request.form.get("at"))
                if not when:
                    raise ValidationError({"at": "Choose the date and time to send."})
                BC.schedule(db, g.user, batch_id, when)
                flash("Scheduled — it starts by itself at that time (within 10 minutes).", "ok")
            elif request.form.get("action") == "unschedule":
                BC.schedule(db, g.user, batch_id, None)
                flash("Schedule cancelled — the batch is approved and waiting.", "ok")
            elif request.form.get("action") == "retarget":
                nid = BC.retarget(db, g.user, batch_id, request.form.get("segment"), request.form.get("template_key"),
                                  request.form.get("name"))
                flash("New draft batch made for that group — check it, then it is approved as usual.", "ok")
                return redirect(url_for("inbox.batch", batch_id=nid))
            elif request.form.get("action") == "cancel" and b["status"] in ("draft", "approved"):
                if b["created_by"] != g.user["id"] and not user_can(db, g.user, "crm.assign"):
                    abort(403)
                db.update("batches", batch_id, {"status": "cancelled", "updated_at": now_iso()})
                flash("Batch cancelled.", "ok")
        except ValidationError as e:
            flash(_msg(e), "error")
        return redirect(url_for("inbox.batch", batch_id=batch_id))
    t = I.template(db, b["template_key"])
    counts = json.loads(b["counts"]) if b["counts"] else {}
    started = b["status"] == "sent" or counts.get("state") in ("sending", "waiting", "done")
    show = request.args.get("show") if request.args.get("show") in BC.SEGMENTS else "all"
    live = messaging.whatsapp_status(current_app.config)["live"]
    return render_template("inbox/batch.html", b=b, t=t, rows=I.batch_preview(db, batch_id) if not started else [],
                           results=BC.results(db, batch_id, show) if started else [], show=show,
                           SEGMENTS=BC.SEGMENTS, seg=BC.segment_counts(db, batch_id) if started else {},
                           sample=BC.sample(db, batch_id) if not started else None,
                           retarget_templates=[x for x in I.usable_templates(db, live) if I.batch_allowed(x)],
                           my_number=db.scalar("SELECT wa_number FROM users WHERE id = ?", (g.user["id"],)),
                           aud=json.loads(b["audience"]), AUDIENCES=I.AUDIENCES,
                           s=I.batch_summary(db, batch_id), checks=BC.preflight(db, batch_id),
                           can_approve=user_can(db, g.user, "crm.assign"), wa=messaging.whatsapp_status(current_app.config),
                           counts=counts)


@bp.route("/batches/<int:batch_id>/results.csv")
@require("crm.assign")
def batch_csv(batch_id):
    db = get_db()
    b = db.one("SELECT name FROM batches WHERE id = ?", (batch_id,))
    if not b:
        abort(404)
    audit.record(db, g.user["id"], "batch.export", "batch", batch_id, {})
    return Response(BC.export_csv(db, batch_id), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=batch-{batch_id}-results.csv"})


# -- Webhook (provider → us). Public, but every POST must carry a valid signature. -------------------
@webhook.route("/cashfree", methods=["POST"])
def cashfree_webhook():
    """Cashfree says someone paid on the seminar payment form: the seat is confirmed by itself (signed calls only)."""
    from ..domain import cashfree as CF
    code, note = CF.handle(get_db(), request.get_data(), request.headers)
    return Response(note, status=code, mimetype="text/plain")


@webhook.route("/whatsapp", methods=["GET", "POST"])
def whatsapp():
    cfg = current_app.config
    if request.method == "GET":  # Meta's subscription handshake
        token = messaging._cfg("WHATSAPP_VERIFY_TOKEN", cfg)
        if token and request.args.get("hub.mode") == "subscribe" and request.args.get("hub.verify_token") == token:
            return Response(request.args.get("hub.challenge", ""), mimetype="text/plain")
        abort(403)
    secret = messaging._cfg("WHATSAPP_APP_SECRET", cfg)
    raw = request.get_data()
    if not messaging.verify_signature(secret, raw, request.headers.get("X-Hub-Signature-256")):
        abort(403)
    try:
        payload = json.loads(raw.decode() or "{}")
    except ValueError:
        abort(400)
    stats = I.ingest_webhook(get_db(), payload)
    return {"ok": True, **stats}


# -- Reports --------------------------------------------------------------------------------------
@reports_bp.route("/funnel")
@require("crm.view")
def funnel():
    """Where leads drop off, which sources bring the right people, and who converts best."""
    from ..domain import funnel as FN
    kind = "buyer" if request.args.get("kind") == "buyer" else "seller"
    period = request.args.get("period") if request.args.get("period") in dict(FN.PERIODS) else "month"
    return render_template("reports/funnel.html", f=FN.build(get_db(), kind, period), PERIODS=FN.PERIODS, zip=zip)


@reports_bp.route("/")
@require("crm.view")
def index():
    db = get_db()
    p = R.period_bounds(request.args.get("period", "today"), request.args.get("start"), request.args.get("end"))
    r = R.build(db, g.user, p)
    if request.args.get("format") == "csv":
        from .. import audit
        audit.record(db, g.user["id"], "report.export", None, None, {"period": p["key"], "start": p["start"]})
        return Response(R.to_csv(r), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=teamos-report-{p['start_date']}_{p['end_date']}.csv"})
    return render_template("reports/index.html", r=r, p=p, PERIODS=R.PERIODS)


# -- One-click follow-ups on a record (after a call, or any time) --------------------------------
@bp.app_context_processor
def _quick_messages_helper():
    def quick_messages(opp_id, outcome=None):
        from ..domain import quick_messages as Q
        if not g.get("user") or not user_can(get_db(), g.user, "crm.log_activity"):
            return {"items": [], "sending_from": ""}
        db = get_db()
        return {"items": Q.suggest(db, g.user, opp_id, outcome),
                "sending_from": I.number_label(db, I.sender_number(db, g.user)),
                "test_only": not messaging.whatsapp_status(current_app.config)["live"]}
    def smart_next(opp_id):
        from ..domain import smart as SM
        if not g.get("user") or not user_can(get_db(), g.user, "crm.view"):
            return []
        return SM.next_steps(get_db(), opp_id)

    def smart_for_me():
        from ..domain import smart as SM
        if not g.get("user"):
            return []
        return SM.for_user(get_db(), g.user["id"])
    return {"quick_messages": quick_messages, "smart_next": smart_next, "smart_for_me": smart_for_me}


@bp.route("/quick/<int:opp_id>", methods=["POST"])
@require("crm.log_activity")
def quick_send(opp_id):
    from ..domain import quick_messages as Q
    db = get_db()
    kind = db.scalar("SELECT kind FROM opportunities WHERE id = ?", (opp_id,))
    if not kind:
        abort(404)
    f = request.form
    outcome = f.get("outcome") or None
    try:
        r = Q.send(db, g.user, opp_id, f.get("sid"), outcome, acknowledge=f.get("acknowledge") == "1",
                   link_base=messaging.public_base(request))
        flash(f"WhatsApp sent: {r['label']} — {I.STATUS_LABELS.get(r['status'], r['status']).lower()}.", "ok")
        outcome = None  # done: show the normal record page again
    except I.CollisionWarning as w:
        flash(w.message + " Tick 'send anyway' to confirm.", "error")
    except ValidationError as e:
        flash(_msg(e), "error")
    ep = "sellers.detail" if kind == "seller" else "buyers.detail"
    return redirect(url_for(ep, opp_id=opp_id, after_call=outcome) + "#quick")
