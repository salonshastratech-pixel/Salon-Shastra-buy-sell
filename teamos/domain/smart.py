"""Smart suggestions: what to do next, worked out from what TeamOS already knows.

* For a record: the next best step (reply to their WhatsApp, call now — they just opened the deck, review the form
  they sent, try another time after three missed calls, ask for what is still missing…).
* For a person's day: the same, across their records — the ones that matter most first.
* For bulk WhatsApp: whom to send what, from the statuses (people on hold for a month, forms not filled, academy and
  job inquiries waiting…), each with a one-click, pre-filled draft.
Everything is a suggestion; nothing is sent or changed by itself here.
"""
from __future__ import annotations

from datetime import timedelta

from ..timeutil import now_utc, relative, to_iso

NO_ANSWER = ("no_answer", "busy", "switched_off")


def _ago(days: float) -> str:
    return to_iso(now_utc() - timedelta(days=days))


def _link(opp) -> str:
    return f"/{'buyers' if opp['kind'] == 'buyer' else 'sellers'}/{opp['id']}"


# -- one record ------------------------------------------------------------------------------------------
def next_steps(db, opp_id: int, limit: int = 4) -> list[dict]:
    """[{icon, text, href, level}] — level 1 = do it now, 2 = today, 3 = when you can."""
    opp = db.one("SELECT o.*, c.phone_normalized, c.full_name AS contact_name FROM opportunities o JOIN contacts c ON "
                 "c.id = o.contact_id WHERE o.id = ?", (opp_id,))
    if not opp or opp["status"] == "closed":
        return []
    out = []
    conv = db.one("SELECT * FROM conversations WHERE phone = ?", (opp["phone_normalized"],)) \
        if opp["phone_normalized"] else None
    if conv and conv["last_inbound_at"] and conv["last_inbound_at"] >= _ago(3) and \
            (conv["last_outbound_at"] or "") < conv["last_inbound_at"]:
        out.append({"icon": "💬", "level": 1, "href": f"/inbox/{conv['id']}",
                    "text": f"They wrote on WhatsApp {relative(conv['last_inbound_at'])} and are waiting — reply"})
    opened = db.scalar("SELECT MAX(at) FROM activities WHERE entity_type = 'opportunity' AND entity_id = ? AND body LIKE "
                       "'Opened the %'", (opp_id,))
    last_call = db.scalar("SELECT MAX(at) FROM activities WHERE entity_type = 'opportunity' AND entity_id = ? AND "
                          "kind = 'call'", (opp_id,))
    if opened and opened >= _ago(2) and (last_call or "") < opened:
        out.append({"icon": "🔥", "level": 1, "href": _link(opp) + "#call",
                    "text": f"Opened the Franchise & Partnership Models {relative(opened)} — call now while it's fresh"})
    form = db.one("SELECT * FROM form_invitations WHERE opportunity_id = ? AND template_key IN ('seller_deep', "
                  "'buyer_deep') ORDER BY id DESC LIMIT 1", (opp_id,))
    if form and form["status"] == "submitted" and opp["stage"] in ("new", "contact_attempted", "connected",
                                                                     "basic_qualified", "requirements_captured",
                                                                     "form_sent"):
        out.append({"icon": "📋", "level": 1, "href": _link(opp) + "#forms",
                    "text": "Their detailed form is in — review it and move them to “Form received”"})
    elif form and form["status"] in ("sent", "opened", "started") and form["created_at"] <= _ago(3):
        out.append({"icon": "📝", "level": 2, "href": _link(opp) + "#call",
                    "text": f"Form sent {relative(form['created_at'])} and not finished"
                            + (" (they started it)" if form["status"] == "started" else "")
                            + " — call and help them fill it"})
    calls = [r["call_outcome"] for r in db.all("SELECT call_outcome FROM activities WHERE entity_type = 'opportunity' AND "
                                          "entity_id = ? AND kind = 'call' ORDER BY at DESC LIMIT 3", (opp_id,))]
    if len(calls) == 3 and all(c in NO_ANSWER for c in calls):
        out.append({"icon": "☎️", "level": 2, "href": _link(opp) + "#call",
                    "text": "3 missed calls in a row — try another time of day, or send a WhatsApp first"})
    last = opp["last_contact_at"]
    if opp["status"] == "active" and last and last <= _ago(7):
        out.append({"icon": "⏳", "level": 2, "href": _link(opp) + "#call",
                    "text": f"No contact for {(now_utc() - _parse(last)).days} days — a quick call keeps them warm"})
    missing = _missing(db, opp)
    if missing and opp["stage"] not in ("new", "contact_attempted"):
        out.append({"icon": "❓", "level": 3, "href": _link(opp),
                    "text": "Still unknown: " + ", ".join(missing) + " — ask on the next call (or tap "
                            + ("“Share requirements”" if opp["kind"] == "buyer" else "“Share salon details”")
                            + " in WhatsApp)"})
    overdue = db.one("SELECT title, due_at FROM tasks WHERE entity_type = 'opportunity' AND entity_id = ? AND "
                     "status = 'open' AND due_at < ? ORDER BY due_at LIMIT 1", (opp_id, _ago(0)))
    if overdue:
        out.append({"icon": "⏰", "level": 1, "href": _link(opp) + "#tasks",
                    "text": f"Overdue since {relative(overdue['due_at'])}: {overdue['title']}"})
    if opp["status"] == "active" and calls and calls[0] == "connected" and not db.scalar(
            "SELECT COUNT(*) FROM contact_consents WHERE contact_id = ? AND purpose = 'marketing' AND granted = 1",
            (opp["contact_id"],)):
        out.append({"icon": "📣", "level": 3, "href": _link(opp) + "#call",
                    "text": "Ask if they'd like new opportunities on WhatsApp — tick it on the call form"})
    out.sort(key=lambda x: x["level"])
    return out[:limit]


def _parse(iso):
    from datetime import datetime
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _missing(db, opp) -> list[str]:
    if opp["kind"] == "buyer":
        m = db.one("SELECT * FROM buyer_mandates WHERE opportunity_id = ?", (opp["id"],))
        if not m:
            return []
        out = []
        if not m.get("all_in_max"):
            out.append("budget")
        if not m.get("purchase_window"):
            out.append("when they want to start")
        if not db.scalar("SELECT COUNT(*) FROM buyer_localities WHERE mandate_id = ? AND kind = 'preferred'", (m["id"],)):
            out.append("preferred areas")
        return out
    lst = db.one("SELECT * FROM seller_listings WHERE opportunity_id = ?", (opp["id"],))
    if not lst:
        return []
    out = []
    if not lst.get("asking_price") and lst.get("sale_purpose") != "seek_help":
        out.append("expected price")
    if not lst.get("sale_timeline"):
        out.append("timeline")
    if not lst.get("avg_monthly_sales"):
        out.append("monthly sales")
    return out


# -- a person's day ------------------------------------------------------------------------------------------
def for_user(db, user_id: int, limit: int = 8) -> list[dict]:
    """The most useful next steps across this person's open records."""
    out = []
    for r in db.all("SELECT c.id AS conv_id, c.last_inbound_at, ct.full_name, o.id, o.kind FROM conversations c JOIN "
                    "contacts ct ON ct.phone_normalized = c.phone JOIN opportunities o ON o.contact_id = ct.id WHERE "
                    "o.primary_owner_id = ? AND o.status <> 'closed' AND c.last_inbound_at >= ? AND "
                    "COALESCE(c.last_outbound_at, '') < c.last_inbound_at ORDER BY c.last_inbound_at DESC LIMIT 10",
                    (user_id, _ago(3))):
        out.append({"icon": "💬", "level": 1, "href": f"/inbox/{r['conv_id']}",
                    "text": f"{r['full_name']} wrote on WhatsApp {relative(r['last_inbound_at'])} — reply"})
    for r in db.all("SELECT o.id, o.kind, c.full_name, MAX(a.at) AS opened FROM activities a JOIN opportunities o ON "
                    "o.id = a.entity_id JOIN contacts c ON c.id = o.contact_id WHERE a.entity_type = 'opportunity' AND "
                    "a.body LIKE 'Opened the %' AND a.at >= ? AND o.primary_owner_id = ? GROUP BY o.id, o.kind, "
                    "c.full_name", (_ago(2), user_id)):
        called = db.scalar("SELECT MAX(at) FROM activities WHERE entity_type = 'opportunity' AND entity_id = ? AND "
                           "kind = 'call'", (r["id"],))
        if (called or "") < r["opened"]:
            out.append({"icon": "🔥", "level": 1, "href": _link(r) + "#call",
                        "text": f"{r['full_name']} opened the Franchise models {relative(r['opened'])} — call now"})
    for r in db.all("SELECT o.id, o.kind, c.full_name FROM form_invitations f JOIN opportunities o ON o.id = "
                    "f.opportunity_id JOIN contacts c ON c.id = o.contact_id WHERE f.status = 'submitted' AND "
                    "o.primary_owner_id = ? AND o.status <> 'closed' AND o.stage IN ('new', 'contact_attempted', "
                    "'connected', 'basic_qualified', 'requirements_captured', 'form_sent') LIMIT 10", (user_id,)):
        out.append({"icon": "📋", "level": 1, "href": _link(r) + "#forms",
                    "text": f"{r['full_name']} sent their detailed form — review it"})
    out.sort(key=lambda x: x["level"])
    return out[:limit]


# -- bulk WhatsApp: whom to send what ------------------------------------------------------------------------
def broadcast_ideas(db) -> list[dict]:
    """Suggested group messages from the statuses — each with the filters and template to pre-fill a draft."""
    from . import inbox as I
    ideas = [
        {"title": "Investors on hold for a month", "template_key": "inactive_followup",
         "why": "On hold / exploring with no contact for 30+ days — a gentle check-in brings many back.",
         "filters": {"kinds": ["buyer"], "statuses": ["holding"], "idle_days": "30"}},
        {"title": "Salon owners in nurture for a month", "template_key": "inactive_followup",
         "why": "No contact for 30+ days — owners' plans change; a short check-in finds the ready ones.",
         "filters": {"kinds": ["seller"], "statuses": ["holding"], "idle_days": "30"}},
        {"title": "Forms sent but not filled", "template_key": "incomplete_form",
         "why": "Their personal form is waiting 3+ days — a reminder is the #1 way to get it filled.",
         "filters": {"kinds": ["seller", "buyer"], "stages": ["form_sent"], "idle_days": "3"}},
        {"title": "Academy learners waiting", "template_key": "academy_followup_direct",
         "why": "Academy learners still deciding with no contact for a week — new batches fill fast.",
         "filters": {"kinds": ["academy"], "inq_statuses": ["academy:new", "academy:attempting", "academy:counselling",
                                                             "academy:visited"], "idle_days": "7"}},
        {"title": "Staff candidates waiting", "template_key": "job_openings_direct",
         "why": "Candidates still looking, not contacted for a week — tell them about new salon openings.",
         "filters": {"kinds": ["job"], "inq_statuses": ["job:new", "job:attempting", "job:screening", "job:approved",
                                                         "job:on_hold"], "idle_days": "7"}},
        {"title": "Investors who asked for updates", "template_key": "franchise_invite",
         "why": "They agreed to receive opportunities — the franchise invite is your strongest message for them.",
         "filters": {"kinds": ["buyer"], "statuses": ["active", "holding"], "idle_days": "14"},
         "variables": {"area": "Hyderabad"}},
    ]
    from .. import messaging
    live = messaging.whatsapp_status(I._config())["live"]
    usable = {t["key"] for t in I.usable_templates(db, live)}
    out = []
    for idea in ideas:
        t = I.template(db, idea["template_key"])
        if not t or idea["template_key"] not in usable:
            continue
        n = I.audience_count(db, "custom", idea["filters"])
        if not n:
            continue
        marketing = t["category"] == "marketing" or t.get("meta_category") == "MARKETING"
        if marketing and I.utility_only(db):
            continue                     # utility messages only: no marketing ideas
        args = {"prefill": "1", "template_key": t["key"], "name": idea["title"],
                "f_kinds": idea["filters"].get("kinds", []), "f_statuses": idea["filters"].get("statuses", []),
                "f_stages": idea["filters"].get("stages", []), "f_inq_statuses": idea["filters"].get("inq_statuses", []),
                "f_idle_days": idea["filters"].get("idle_days", "")}
        for k, v in (idea.get("variables") or {}).items():
            args["var_" + k] = v
        out.append({**idea, "count": n, "template_name": t["name"], "marketing": marketing, "args": args})
    return out
