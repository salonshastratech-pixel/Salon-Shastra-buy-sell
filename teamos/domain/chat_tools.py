"""Chat tools for the team: quick replies ("/seminar"), the person card beside the chat, and team-only notes.

* Quick replies: saved texts with {name} {seminar_when} {seminar_fee} {seminar_pay} {seminar_group_link} filled in
  for the person; type "/" in the reply box to pick one. Admins edit them on the Quick replies page.
* Person card: everything we hold for this number — seller/buyer, Academy, staff, service request — with stage,
  owner, the next task and the latest notes, each linking to its page.
* Team notes: written in the chat, shown only to the team (never sent), copied to the person's record, and
  "@Harika" alerts that team member."""
from __future__ import annotations

import re

from flask import url_for

from .. import messaging
from ..timeutil import now_iso
from . import tasks as T
from .errors import ValidationError

DEFAULTS = [
    ("seminar", "🙏 Hi {name}! Our live online masterclass is on *{seminar_when}* ({seminar_fee}).\n"
                "✅ Reserve your seat by registering here: {seminar_pay}\n"
                "👥 Join our masterclass WhatsApp group for all details: {seminar_group_link}"),
    ("pay", "Here is the secure payment link to reserve your seat: {seminar_pay}\nOnce paid, reply *PAID* and we "
            "confirm your seat. 🙏"),
    ("group", "👥 Please join our masterclass WhatsApp group for all updates: {seminar_group_link}"),
    ("telugu", "🙏 మీ సీటు రిజర్వ్ చేసుకోవడానికి ఈ లింక్ ద్వారా రిజిస్టర్ చేసుకోండి: {seminar_pay}\n"
               "పూర్తి వివరాల కోసం మా WhatsApp గ్రూప్‌లో జాయిన్ అవ్వండి: {seminar_group_link}"),
    ("call", "Hi {name}, I'll call you in 5 minutes. Please keep your phone free. 🙏"),
    ("busy", "Sorry {name}, I couldn't reach you on call. What time suits you today?"),
    ("thanks", "Thank you {name}! 🙏 Please feel free to message here anytime."),
]
SHORTCUT = re.compile(r"^[a-z0-9_]{2,20}$")


def ensure(db) -> None:
    if db.scalar("SELECT COUNT(*) FROM quick_replies"):
        return
    now = now_iso()
    for key, body in DEFAULTS:
        db.execute("INSERT INTO quick_replies (shortcut, body, created_at, updated_at) VALUES (?, ?, ?, ?)",
                   (key, body, now, now))


def all_replies(db) -> list[dict]:
    ensure(db)
    return db.all("SELECT * FROM quick_replies ORDER BY shortcut")


def for_chat(db, conv: dict) -> list[dict]:
    """The quick replies with this person's details filled in (empty placeholders left out)."""
    from . import academy as AC
    v = AC.seminar_vars(db)
    name = (conv.get("contact_name") or "").split(" ")[0] or "there"
    vals = {"name": name, **{k: v.get(k, "") for k in ("seminar_when", "seminar_fee", "seminar_pay",
                                                         "seminar_group_link")}}
    out = []
    for r in all_replies(db):
        text = messaging.render(r["body"], vals)
        out.append({"shortcut": r["shortcut"], "text": text})
    return out


def save(db, actor, rid: int | None, shortcut: str, body: str) -> None:
    shortcut = (shortcut or "").strip().lstrip("/").lower()
    if not SHORTCUT.match(shortcut):
        raise ValidationError({"shortcut": "Use 2–20 small letters or numbers, e.g. fee or location."})
    if not (body or "").strip():
        raise ValidationError({"body": "Write the reply text."})
    clash = db.scalar("SELECT id FROM quick_replies WHERE shortcut = ? AND id <> ?", (shortcut, rid or 0))
    if clash:
        raise ValidationError({"shortcut": f"/{shortcut} already exists."})
    now = now_iso()
    if rid:
        db.execute("UPDATE quick_replies SET shortcut = ?, body = ?, updated_at = ? WHERE id = ?",
                   (shortcut, body.strip(), now, rid))
    else:
        db.execute("INSERT INTO quick_replies (shortcut, body, created_by, created_at, updated_at) VALUES "
                   "(?, ?, ?, ?, ?)", (shortcut, body.strip(), actor["id"], now, now))


def delete(db, rid: int) -> None:
    db.execute("DELETE FROM quick_replies WHERE id = ?", (rid,))


# -- the person card ------------------------------------------------------------------------------------------------
def person(db, conv: dict) -> list[dict]:
    """Every record for this number, newest first: kind, ref, title, stage, owner, link, next task, latest notes."""
    phone = conv["phone"]
    recs = []
    for o in db.all("SELECT o.id, o.kind, o.ref_code, o.stage, o.status, u.full_name AS owner FROM opportunities o "
                    "JOIN contacts c ON c.id = o.contact_id LEFT JOIN users u ON u.id = o.primary_owner_id WHERE "
                    "c.phone_normalized = ? OR c.alt_phone_normalized = ? ORDER BY o.id DESC LIMIT 5", (phone, phone)):
        recs.append({"etype": "opportunity", "id": o["id"], "kind": "Buyer" if o["kind"] == "buyer" else "Seller",
                     "ref": o["ref_code"], "stage": o["stage"], "owner": o["owner"],
                     "url": url_for("buyers.detail" if o["kind"] == "buyer" else "sellers.detail", opp_id=o["id"])})
    for a in db.all("SELECT l.id, l.ref_code, l.stage, c.name AS course, u.full_name AS owner FROM academy_leads l "
                    "LEFT JOIN academy_courses c ON c.id = l.course_id LEFT JOIN users u ON u.id = l.counsellor_id "
                    "WHERE l.phone_normalized = ? ORDER BY l.id DESC LIMIT 3", (phone,)):
        recs.append({"etype": "academy_lead", "id": a["id"], "kind": "Academy", "ref": a["ref_code"],
                     "stage": a["stage"], "owner": a["owner"], "what": a["course"],
                     "url": url_for("academy.lead", lead_id=a["id"])})
    for s in db.all("SELECT s.id, s.ref_code, s.stage, s.role_text, u.full_name AS owner FROM staff_candidates s "
                    "LEFT JOIN users u ON u.id = s.recruiter_id WHERE s.phone_normalized = ? OR s.alt_phone = ? "
                    "ORDER BY s.id DESC LIMIT 3", (phone, phone)):
        recs.append({"etype": "staff_candidate", "id": s["id"], "kind": "Job seeker", "ref": s["ref_code"],
                     "stage": s["stage"], "owner": s["owner"], "what": s["role_text"],
                     "url": url_for("staff.candidate", cid=s["id"])})
    for r in db.all("SELECT r.id, r.ref_code, r.kind, r.status, r.need, u.full_name AS owner FROM service_requests r "
                    "LEFT JOIN users u ON u.id = r.owner_id WHERE r.phone_normalized = ? ORDER BY r.id DESC LIMIT 3",
                    (phone,)):
        recs.append({"etype": "service_request", "id": r["id"], "kind": "Request · " + r["kind"].replace("_", " "),
                     "ref": r["ref_code"], "stage": r["status"], "owner": r["owner"], "what": r["need"],
                     "url": url_for("others.request_detail", rid=r["id"])})
    for rec in recs:
        rec["task"] = db.one("SELECT t.title, t.due_at, u.full_name AS who FROM tasks t LEFT JOIN users u ON u.id = "
                             "t.assignee_id WHERE t.entity_type = ? AND t.entity_id = ? AND t.status = 'open' ORDER BY "
                             "t.due_at LIMIT 1", (rec["etype"], rec["id"]))
        rec["notes"] = db.all("SELECT a.body, a.at, u.full_name AS who FROM activities a LEFT JOIN users u ON u.id = "
                              "a.actor_id WHERE a.entity_type = ? AND a.entity_id = ? AND a.kind IN ('note', 'call') "
                              "ORDER BY a.at DESC LIMIT 3", (rec["etype"], rec["id"]))
    return recs


# -- team notes -----------------------------------------------------------------------------------------------------
def team_note(db, actor, conv_id: int, text: str) -> None:
    text = (text or "").strip()
    if not text:
        raise ValidationError({"note": "Write the note."})
    conv = db.one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    if not conv:
        raise ValidationError({"note": "Chat not found."})
    now = now_iso()
    with db:
        db.insert("messages", {"conversation_id": conv_id, "direction": "out", "kind": "system", "status": "suppressed",
                               "provider": "internal", "body": f"📝 {actor['full_name']} (team only): {text[:1500]}",
                               "sent_by": actor["id"], "created_at": now})
        for rec in person(db, conv)[:1]:            # copied to the person's main record
            T.add_activity(db, actor["id"], rec["etype"], rec["id"], "note", f"WhatsApp team note: {text[:1500]}")
        for u in db.all("SELECT id, full_name FROM users WHERE is_active = 1 AND id <> ?", (actor["id"],)):
            first = (u["full_name"] or "").split(" ")[0]
            if first and re.search(r"@" + re.escape(first) + r"\b", text, re.I):
                T.notify(db, u["id"], "mention", f"💬 {actor['full_name']} mentioned you in a WhatsApp chat: "
                                                 f"{text[:120]}", f"/inbox/{conv_id}")
