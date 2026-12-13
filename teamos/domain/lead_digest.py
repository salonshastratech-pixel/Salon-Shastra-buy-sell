"""New-lead lists on the team's own WhatsApp — on the free route.

WhatsApp lets the company number send a normal (free) message to someone only within 24 hours of that person
writing to it. So each team member sends *LEADS* to the company number (once a day is enough):
  * they get the list of their new leads right away — name, number, what they asked about, where they came from;
  * while that 24-hour window is open, a fresh list follows every 2 hours (9 am – 9 pm) whenever there are new leads;
  * when the window is about to close, the list says so ("reply LEADS to keep these coming");
  * when it has closed, nothing is sent on WhatsApp (no paid template) — TeamOS shows a reminder instead.
A team member's own messages to the company number never become leads and never get the customer auto-replies.

The leads are the "🆕 New lead" alerts TeamOS already raises for each person (salon owners, buyers, Academy and
seminar enquiries, job seekers, salon requests), so the list matches what they see in TeamOS."""
from __future__ import annotations

import re
from datetime import timedelta

from ..timeutil import IST, now_iso, now_utc, parse_iso, to_iso
from . import tasks as T

KEYWORDS = {"leads", "lead", "new leads", "my leads", "leads list", "lead list", "list"}
HOURS = (9, 22)                               # IST: automatic lists go out between 9 am and 9:59 pm
EVERY = timedelta(hours=2) - timedelta(minutes=5)  # at most one automatic list per person every 2 hours
WINDOW_H = 24                                  # WhatsApp's free reply window after the person's last message
SAFE_H = 23.5                                  # stop a little early — a message after 24 h would fail
WARN_H = 19                                    # from here on the list reminds them to reply LEADS
MAX_ITEMS = 20
APP_URL = "https://team.salonshastra.com"


def _digits(raw) -> str:
    return "".join(ch for ch in str(raw or "") if ch.isdigit())[-10:]


def team_member(db, phone: str) -> dict | None:
    """The active team member whose saved WhatsApp number this is (last 10 digits), if any."""
    d = _digits(phone)
    if len(d) != 10:
        return None
    for u in db.all("SELECT id, full_name, role, wa_number FROM users WHERE is_active = 1 AND wa_number IS NOT NULL "
                    "AND wa_number <> ''"):
        if _digits(u["wa_number"]) == d:
            return u
    return None


def _key(uid: int) -> str:
    return f"lead_digest_at:{uid}"


def last_sent(db, uid: int) -> str | None:
    return db.scalar("SELECT note FROM automation_settings WHERE key = ?", (_key(uid),))


def _mark(db, uid: int, at: str) -> None:
    if db.scalar("SELECT 1 FROM automation_settings WHERE key = ?", (_key(uid),)):
        db.execute("UPDATE automation_settings SET note = ?, updated_at = ? WHERE key = ?", (at, at, _key(uid)))
    else:
        db.insert("automation_settings", {"key": _key(uid), "enabled": 1, "note": at, "updated_at": at})


def _conv(db, phone_digits: str) -> dict | None:
    for c in db.all("SELECT * FROM conversations WHERE phone LIKE ? ORDER BY COALESCE(last_inbound_at, '') DESC",
                    ("%" + phone_digits,)):
        return c
    return None


def window_hours(db, user: dict) -> float | None:
    """Hours since this person last wrote to the company number (None = never / no chat)."""
    c = _conv(db, _digits(user.get("wa_number")))
    if not c or not c.get("last_inbound_at"):
        return None
    return (now_utc() - parse_iso(c["last_inbound_at"])).total_seconds() / 3600


TITLE = re.compile(r"^🆕 New lead: (?P<name>.*) — (?P<what>.*) \((?P<source>[^()]*)\)\. Call within")
LINKS = [(re.compile(r"^/(sellers|buyers)/(\d+)"), "opp"), (re.compile(r"^/academy/leads/(\d+)"), "academy"),
         (re.compile(r"^/others/requests/(\d+)"), "request"), (re.compile(r"^/staff/candidates/(\d+)"), "staff")]


def _record(db, link: str) -> dict:
    """Phone and a little detail for the lead behind an alert link."""
    for rx, kind in LINKS:
        m = rx.match(link or "")
        if not m:
            continue
        rid = int(m.groups()[-1])
        if kind == "opp":
            r = db.one("SELECT c.full_name AS name, c.phone_normalized AS phone, o.source_detail AS detail FROM "
                       "opportunities o JOIN contacts c ON c.id = o.contact_id WHERE o.id = ?", (rid,))
        elif kind == "academy":
            r = db.one("SELECT l.full_name AS name, l.phone_normalized AS phone, COALESCE(c.name, l.course_text) AS "
                       "course, l.source_detail AS detail FROM academy_leads l LEFT JOIN academy_courses c ON "
                       "c.id = l.course_id WHERE l.id = ?", (rid,))
        elif kind == "request":
            r = db.one("SELECT full_name AS name, phone_normalized AS phone, need AS course, source_detail AS detail "
                       "FROM service_requests WHERE id = ?", (rid,))
        else:
            r = db.one("SELECT full_name AS name, phone_normalized AS phone, role_text AS course, source_detail AS "
                       "detail FROM staff_candidates WHERE id = ?", (rid,))
        return dict(r) if r else {}
    return {}


def _said(db, phone: str | None, since: str) -> str | None:
    """The first thing the person wrote on WhatsApp (around when they became a lead)."""
    d = _digits(phone)
    if len(d) != 10:
        return None
    c = _conv(db, d)
    if not c:
        return None
    body = db.scalar("SELECT body FROM messages WHERE conversation_id = ? AND direction = 'in' AND created_at >= ? "
                     "ORDER BY id LIMIT 1", (c["id"], since)) or db.scalar(
        "SELECT body FROM messages WHERE conversation_id = ? AND direction = 'in' ORDER BY id DESC LIMIT 1", (c["id"],))
    body = re.sub(r"\s+", " ", (body or "")).strip()
    return (body[:90] + "…") if len(body) > 90 else (body or None)


def _pretty_phone(p) -> str:
    d = _digits(p)
    return f"+91 {d[:5]} {d[5:]}" if len(d) == 10 else (p or "number not given")


def new_leads(db, uid: int, since: str) -> list[dict]:
    rows = db.all("SELECT title, link, created_at FROM notifications WHERE user_id = ? AND kind = 'new_lead' AND "
                  "created_at > ? ORDER BY created_at, id", (uid, since))
    out = []
    for r in rows:
        m = TITLE.match(r["title"] or "")
        rec = _record(db, r["link"])
        what = (m.group("what") if m else "new enquiry")
        if rec.get("course") and rec["course"].lower() not in what.lower():
            what += f" — {rec['course']}"
        out.append({"name": rec.get("name") or (m.group("name") if m else "New lead"),
                    "phone": rec.get("phone"), "what": what,
                    "source": (m.group("source") if m else None) or "TeamOS",
                    "said": _said(db, rec.get("phone"), to_iso(parse_iso(r["created_at"]) - timedelta(days=1))),
                    "link": r["link"], "at": r["created_at"]})
    return out


def _since_label(iso: str) -> str:
    t = parse_iso(iso).astimezone(IST)
    today = now_utc().astimezone(IST).date()
    clock = t.strftime("%I:%M %p").lstrip("0").lower()
    return clock if t.date() == today else t.strftime("%d %b, ") + clock


def message(user: dict, leads: list[dict], since: str, hours_open: float | None, asked: bool) -> str:
    first = ((user.get("full_name") or "").split() or ["there"])[0]
    if not leads:
        body = f"Hi {first} 👋 No new leads for you since {_since_label(since)}."
    else:
        n = len(leads)
        lines = [f"🆕 *{n} new lead{'s' if n > 1 else ''} for you, {first}* (since {_since_label(since)})", ""]
        for i, x in enumerate(leads[:MAX_ITEMS], 1):
            lines.append(f"{i}. *{x['name']}* · {_pretty_phone(x['phone'])}")
            lines.append(f"   {x['what'][:1].upper() + x['what'][1:]} · {x['source']}")
            if x.get("said"):
                lines.append(f"   Said: “{x['said']}”")
            if x.get("link"):
                lines.append(f"   {APP_URL}{x['link']}")
            lines.append("")
        if n > MAX_ITEMS:
            lines.append(f"…and {n - MAX_ITEMS} more in TeamOS: {APP_URL}/")
            lines.append("")
        lines.append("Please call each one soon. 📞")
        body = "\n".join(lines).rstrip()
    if asked:
        body += "\n\nNext list comes by itself every 2 hours (9 am – 9 pm) while this chat is open."
    elif hours_open is not None and hours_open >= WARN_H:
        body += "\n\n⚠️ Reply *LEADS* to keep getting these lists on WhatsApp."
    else:
        body += "\n\nReply *LEADS* anytime for the latest list."
    return body[:4000]


def _live(db) -> bool:
    from . import inbox as I
    from .wa_auto import live_or_rehearsal
    return live_or_rehearsal(I._config())


def _send(db, conv: dict, body: str) -> dict:
    from .. import messaging
    from . import inbox as I
    from .wa_flows import send_raw
    prov = messaging.provider(I._config())
    res = send_raw(prov, conv["phone"], {"type": "text", "text": {"body": body, "preview_url": False}},
                   conv.get("business_number_id"))
    now = now_iso()
    db.insert("messages", {"conversation_id": conv["id"], "direction": "out", "kind": "text",
                           "template_key": "team:lead_digest", "body": body, "status": res["status"],
                           "provider": prov.name, "provider_message_id": res.get("provider_message_id"),
                           "error": res.get("detail") if res["status"] == "failed" else None,
                           "created_at": now, "status_at": now, "from_number_id": conv.get("business_number_id")})
    db.update("conversations", conv["id"], {"last_message_at": now, "last_outbound_at": now, "updated_at": now,
                                            "unread": 0, "status": "closed"})
    return res


def _start(db, uid: int) -> str:
    """Where the list starts: the last list sent, else the start of today (IST)."""
    from ..timeutil import ist_day_bounds
    return last_sent(db, uid) or ist_day_bounds()[0]


def on_team_message(db, user: dict, conv_id: int, text: str) -> str:
    """A team member wrote to the company number: keep the chat out of the customer queue; LEADS → the list now."""
    db.update("conversations", conv_id, {"status": "closed", "unread": 0, "assigned_to": None})
    db.execute("DELETE FROM notifications WHERE kind = 'message' AND link = ?", (f"/inbox/{conv_id}",))
    word = re.sub(r"[^a-z ]", "", (text or "").lower()).strip()
    conv = db.one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    if not _live(db):
        return "whatsapp not live"
    if word in KEYWORDS:
        since = _start(db, user["id"])
        leads = new_leads(db, user["id"], since)
        _send(db, conv, message(user, leads, since, 0, asked=True))
        _mark(db, user["id"], now_iso())
        return f"sent {len(leads)}"
    _send(db, conv, f"Hi {((user.get('full_name') or '').split() or ['there'])[0]} 👋 This is TeamOS. Send *LEADS* "
                    "to get the list of your new leads here (free). After that a fresh list comes every 2 hours "
                    "while this chat is open.")
    return "help sent"


def run(db, at=None) -> str:
    """The 2-hourly job: a list to everyone with new leads whose free window is open; a TeamOS reminder otherwise."""
    local = (at or now_utc()).astimezone(IST)
    if not HOURS[0] <= local.hour < HOURS[1]:
        return "not the time"
    if not _live(db):
        return "whatsapp not live"
    sent, nudged = 0, 0
    for u in db.all("SELECT id, full_name, role, wa_number FROM users WHERE is_active = 1 AND wa_number IS NOT NULL "
                    "AND wa_number <> '' ORDER BY id"):
        prev = last_sent(db, u["id"])
        if prev and now_utc() - parse_iso(prev) < EVERY:
            continue
        since = _start(db, u["id"])
        leads = new_leads(db, u["id"], since)
        if not leads:
            continue
        h = window_hours(db, u)
        if h is not None and h < SAFE_H:
            conv = _conv(db, _digits(u["wa_number"]))
            res = _send(db, conv, message(u, leads, since, h, asked=False))
            if res.get("status") != "failed":
                _mark(db, u["id"], now_iso())
                sent += 1
            continue
        from ..timeutil import ist_day_bounds
        if not db.scalar("SELECT 1 FROM notifications WHERE user_id = ? AND kind = 'lead_digest_off' AND "
                         "created_at >= ?", (u["id"], ist_day_bounds()[0])):
            T.notify(db, u["id"], "lead_digest_off", f"📲 {len(leads)} new leads are waiting — send LEADS to the company "
                     "WhatsApp number to get them on WhatsApp (free)", "/")
            nudged += 1
    return f"{sent} lists sent, {nudged} reminders"
