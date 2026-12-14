"""One map of TeamOS: modules, their pages, and how a page relates to its module.

Every staff page gets, from this map:
* a **Back** button (to the page you came from inside TeamOS, otherwise the page above this one),
* a breadcrumb (Module / … / this page),
* the module's own sub-navigation (the other pages of the same module), filtered by what the person may open.
"""
from __future__ import annotations

from urllib.parse import urlparse

from flask import g, request, url_for

from ..permissions import user_can

# key, label, icon, pages: (label, endpoint, url-args, capability or None)
MODULES = [
    {"key": "today", "label": "Today", "icon": "sun", "pages": [
        ("My Day", "main.my_day", {}, None),
        ("Founder desk", "team.founder_desk", {}, "users.manage"),
        ("Tasks", "tasks.index", {}, None),
        ("My screenshots", "work.mine", {}, "crm.log_activity"),
        ("Calendar", "channels.calendar", {}, None),
        ("My availability", "team.mine", {}, None),
    ]},
    {"key": "team", "label": "Team", "icon": "users", "pages": [
        ("Workload", "main.team_board", {}, "users.manage"),       # the Team module is for admins only
        ("Screenshots", "work.team", {}, "users.manage"),
        ("Who's working", "team.week", {}, "users.manage"),
        ("Activity", "team.activity", {}, "users.manage"),
        ("Work log", "team.worklog", {}, "users.manage"),
    ]},
    {"key": "owners", "label": "Salon Owners", "icon": "store", "pages": [
        ("All salon owners", "sellers.index", {}, "crm.view"),
        ("Board", "sellers.board", {}, "crm.view"),
        ("Pilot program", "pilot.index", {}, "crm.view"),
        ("Vikas's free times", "pilot.vikas", {}, "crm.view"),
        ("+ New salon owner", "sellers.new", {}, "crm.create"),
    ]},
    {"key": "buyers", "label": "Buyers & investors", "icon": "briefcase", "pages": [
        ("All buyers", "buyers.index", {}, "crm.view"),
        ("Board", "buyers.board", {}, "crm.view"),
        ("Investor pipeline", "investor.index", {}, "crm.view"),
        ("Needs review", "buyers.index", {"queue": "criteria"}, "crm.view"),
        ("+ New buyer", "buyers.new", {}, "crm.create"),
    ]},
    {"key": "academy", "label": "Academy", "icon": "cap", "pages": [
        ("Today's calls", "academy.index", {}, "crm.view"),
        ("All learners", "academy.leads", {}, "crm.view"),
        ("Courses & batches", "academy.courses", {}, "crm.view"),
        ("Import", "academy.import_sheet", {}, "crm.import"),
        ("+ New learner", "academy.new", {}, "crm.create"),
    ]},
    {"key": "staff", "label": "Staff", "icon": "users", "pages": [
        ("Today's calls", "staff.index", {}, "crm.view"),
        ("Candidates", "staff.candidates", {}, "crm.view"),
        ("Salon openings", "staff.openings", {}, "crm.view"),
        ("Area board", "staff.areas", {}, "crm.view"),
        ("Placements & fees", "staff.placements", {}, "crm.view"),
        ("Import", "staff.import_sheet", {}, "crm.import"),
        ("+ New candidate", "staff.new", {}, "crm.create"),
    ]},
    {"key": "others", "label": "Others", "icon": "inbox", "pages": [
        ("Overview (all leads)", "leads.overview", {}, "feature:lead_buckets_tags"),
        ("New leads to sort", "others.index", {"kind": "lead"}, "crm.view"),
        ("Salon requests (WhatsApp)", "others.requests_list", {}, "crm.view"),
        ("Old inquiries", "others.index", {}, "crm.view"),
    ]},
    {"key": "deals", "label": "Matching & deals", "icon": "link", "pages": [
        ("Match Desk", "matches.desk", {}, "crm.view"),
        ("Deals", "deals.index", {}, "crm.view"),
    ]},
    {"key": "talk", "label": "WhatsApp", "icon": "chat", "pages": [
        ("Home", "whatsapp.home", {}, "crm.view"),
        ("Chats", "inbox.index", {}, "crm.view"),
        ("Send to many", "inbox.batches", {}, "crm.view"),
        ("Marketing approvals", "inbox.approvals", {}, "settings.manage"),
        ("Auto-replies", "wa_flows.index", {}, "settings.manage"),
        ("Message wording", "admin.templates", {}, "settings.manage"),
        ("Settings", "admin.whatsapp", {}, "settings.manage"),
        ("Forms & requests", "forms.inbox", {}, "crm.view"),
    ]},
    {"key": "reports", "label": "Reports", "icon": "chart", "pages": [
        ("Overview", "reports.index", {}, "crm.view"),
        ("Funnel", "reports.funnel", {}, "crm.view"),
        ("Lead sources", "workflow.sources", {}, "users.manage"),
        ("Learning", "improve.learning", {}, "users.manage"),
    ]},
    {"key": "admin", "label": "Tools & admin", "icon": "cog", "pages": [
        ("All tools", "improve.tools", {}, None),
        ("Users", "admin.users", {}, "users.manage"),
        ("Leads & data", "records.manage", {}, "users.manage"),
        ("Lead review", "records.review", {}, "crm.view"),
        ("Automations", "workflow.automations", {}, "users.manage"),
        ("Imports", "imports.index", {}, "crm.import"),
        ("Remark dictionary", "imports.remarks", {}, "users.manage"),
        ("Duplicates", "admin.duplicates", {}, "duplicates.resolve"),
        ("Integrations", "admin.integrations", {}, "settings.manage"),
        ("Message templates", "admin.templates", {}, "settings.manage"),
        ("Lead ads", "channels.lead_ads", {}, "settings.manage"),
        ("Finance", "admin.finance", {}, "finance.view"),
        ("Jobs", "admin.jobs", {}, "settings.manage"),
        ("E-mail outbox", "admin.outbox", {}, "settings.manage"),
        ("Audit log", "admin.audit_log", {}, "users.manage"),
        ("Field dictionary", "main.dictionary", {}, "users.manage"),
    ]},
]
BY_KEY = {m["key"]: m for m in MODULES}

# endpoint (or blueprint prefix) → module key
ENDPOINT_MODULE = {
    "main.my_day": "today", "team.founder_desk": "today", "tasks.": "today", "channels.calendar": "today", "team.mine": "today",
    "main.digest_preview": "today", "auth.change_password": "today", "main.search": "today",
    "main.team_board": "team", "team.": "team", "improve.hand_over": "team",
    "sellers.": "owners", "pilot.": "owners", "workflow.progress_preview": "owners",
    "buyers.": "buyers", "investor.": "buyers",
    "matches.": "deals", "deals.": "deals", "others.": "others", "leads.": "others", "academy.": "academy", "staff.": "staff",
    "work.mine": "today", "work.status": "today", "work.team": "team",
    "inbox.": "talk", "forms.": "talk", "whatsapp.": "talk", "wa_flows.": "talk", "wa_media.": "talk",
    "admin.whatsapp": "talk", "admin.templates": "talk",
    "reports.": "reports", "workflow.sources": "reports", "improve.learning": "reports",
    "admin.": "admin", "imports.": "admin", "channels.lead_ads": "admin", "workflow.automations": "admin",
    "improve.tools": "admin", "records.manage": "admin", "records.review": "admin", "main.dictionary": "admin", "workflow.install": "admin", "main.planned": "admin",
}
# detail pages: where "up" goes when there is no earlier page to return to
PARENT = {
    "leads.tag": "leads.overview", "others.detail": "others.index", "others.new": "others.index", "others.request_detail": "others.requests_list",
    "academy.lead": "academy.leads", "academy.new": "academy.leads", "academy.batch": "academy.courses",
    "wa_flows.edit": "wa_flows.index", "wa_flows.smart": "wa_flows.index", "wa_flows.media": "wa_flows.index",
    "staff.candidate": "staff.candidates", "staff.new": "staff.candidates", "staff.opening": "staff.openings",
    "sellers.detail": "sellers.index", "sellers.new": "sellers.index", "buyers.detail": "buyers.index",
    "buyers.new": "buyers.index", "deals.detail": "deals.index", "matches.detail": "matches.desk",
    "tasks.detail": "tasks.index", "inbox.thread": "inbox.index", "inbox.batch": "inbox.batches",
    "forms.review": "forms.inbox", "imports.preview": "imports.index", "imports.smart_preview": "imports.index",
    "pilot.vikas": "pilot.index", "pilot.fill": "sellers.index", "pilot.answers": "sellers.index",
    "investor.fill": "buyers.index", "investor.answers": "buyers.index", "investor.link": "investor.index",
    "team.week": "main.team_board", "team.activity": "main.team_board", "team.worklog": "main.team_board",
}


# -- PRD v2: the same pages in 6 groups (switch "nav_six_pillars", off by default) -------------------------------
# Each pillar is made of "areas"; an area is an old module (all its pages) or a few named pages. Nothing is removed:
# every page of MODULES is in exactly one area below (checked by a test).
_PAGE = {p[1] + repr(sorted(p[2].items())): p for m in MODULES for p in m["pages"]}


def _p(endpoint, **args):
    return _PAGE[endpoint + repr(sorted(args.items()))]


PILLARS = [
    {"key": "inbox", "label": "Inbox", "icon": "chat", "areas": [
        ("Chats", [_p("inbox.index"), _p("whatsapp.home"), _p("forms.inbox")]),
        ("My day", [p for p in BY_KEY["today"]["pages"]]),
    ]},
    {"key": "leads", "label": "Leads", "icon": "store", "areas": [
        ("To sort", BY_KEY["others"]["pages"]),
        ("Salon owners", BY_KEY["owners"]["pages"]),
        ("Buyers", BY_KEY["buyers"]["pages"]),
        ("Academy", BY_KEY["academy"]["pages"]),
        ("Jobs", BY_KEY["staff"]["pages"]),
    ]},
    {"key": "deals", "label": "Deals", "icon": "link", "areas": [
        ("Matching & deals", BY_KEY["deals"]["pages"]),
    ]},
    {"key": "broadcasts", "label": "Broadcasts", "icon": "inbox", "areas": [
        ("Send to many", [_p("inbox.batches"), _p("inbox.approvals"), _p("admin.templates")]),
    ]},
    {"key": "automations", "label": "Automations", "icon": "sun", "areas": [
        ("Automations", [_p("wa_flows.index"), _p("workflow.automations"), _p("channels.lead_ads")]),
    ]},
    {"key": "settings", "label": "Reports & settings", "icon": "cog", "areas": [
        ("Reports", BY_KEY["reports"]["pages"]),
        ("Team", BY_KEY["team"]["pages"]),
        ("Settings", [_p("admin.whatsapp")] + [p for p in BY_KEY["admin"]["pages"] if p[1] not in (
            "workflow.automations", "admin.templates", "channels.lead_ads")]),
    ]},
]
PILLAR_BY_KEY = {p["key"]: p for p in PILLARS}
# old module → pillar, with single pages that moved to another pillar
MODULE_PILLAR = {"today": "inbox", "talk": "inbox", "owners": "leads", "buyers": "leads", "academy": "leads",
                 "staff": "leads", "others": "leads", "deals": "deals", "reports": "settings", "team": "settings",
                 "admin": "settings"}
ENDPOINT_PILLAR = {"inbox.batches": "broadcasts", "inbox.batch": "broadcasts", "inbox.approvals": "broadcasts",
                   "admin.templates": "broadcasts", "wa_flows.": "automations", "wa_media.": "automations",
                   "workflow.automations": "automations", "channels.lead_ads": "automations",
                   "inbox.quick_replies": "automations", "admin.whatsapp": "settings"}
MODULE_AREA = {"today": "My day", "talk": "Chats", "owners": "Salon owners", "buyers": "Buyers", "academy": "Academy",
               "staff": "Jobs", "others": "To sort", "deals": "Matching & deals", "reports": "Reports", "team": "Team",
               "admin": "Settings"}


def pillar_for(endpoint: str) -> str | None:
    for k, v in ENDPOINT_PILLAR.items():
        if endpoint == k or (k.endswith(".") and endpoint.startswith(k)):
            return v
    return MODULE_PILLAR.get(module_for(endpoint) or "")


def _pillar_nav(db, user, ep) -> tuple[dict | None, list[dict], list[dict]]:
    """(pillar, sub-navigation, main menu) for the 6-group layout. The sub-navigation shows each area's first page,
    then the other pages of the area you are in."""
    key = pillar_for(ep)
    pil = PILLAR_BY_KEY.get(key) if key else None

    def href(p):
        try:
            return url_for(p[1], **p[2])
        except Exception:  # noqa: BLE001
            return None

    def is_on(p):
        return p[1] == ep and all(request.args.get(k) == str(v) for k, v in p[2].items()) and (
            p[2] or not any(request.args.get(k) for k in ("queue", "kind")))

    sub = []
    if pil:
        area_now = None
        for label, pages in pil["areas"]:
            if any(is_on(p) or p[1] == ep for p in pages):
                area_now = label
                break
        if not area_now:
            area_now = MODULE_AREA.get(module_for(ep) or "")
        for label, pages in pil["areas"]:
            ok = [p for p in pages if _allowed(db, user, p[3]) and href(p)]
            if not ok:
                continue
            first = ok[0]
            sub.append({"label": label if len(pil["areas"]) > 1 else first[0], "href": href(first),
                        "on": is_on(first) or (label == area_now and not any(is_on(p) for p in ok))})
            if label == area_now:
                for p in ok[1:]:
                    sub.append({"label": p[0], "href": href(p), "on": is_on(p), "minor": True})
    menu = []
    for pl in PILLARS:
        first = next((p for _l, pages in pl["areas"] for p in pages if _allowed(db, user, p[3]) and href(p)), None)
        if first:
            menu.append({"key": pl["key"], "label": pl["label"], "icon": pl["icon"], "href": href(first),
                         "on": pl["key"] == key})
    return pil, sub, menu


def module_for(endpoint: str) -> str | None:
    if endpoint in ENDPOINT_MODULE:
        return ENDPOINT_MODULE[endpoint]
    for k, v in ENDPOINT_MODULE.items():
        if k.endswith(".") and endpoint.startswith(k):
            return v
    return None


def _allowed(db, user, cap) -> bool:
    if cap and cap.startswith("feature:"):          # a page that exists only while its switch is on
        from ..domain import features as FT
        return FT.is_on(db, cap[8:]) and user_can(db, user, "crm.view")
    return cap is None or user_can(db, user, cap)


def _safe_back(ref: str | None) -> str | None:
    """A same-site TeamOS page we may send someone back to (never the current page, login or a customer link)."""
    if not ref:
        return None
    u = urlparse(ref)
    if u.netloc and u.netloc != request.host:
        return None
    path = u.path or "/"
    if path == request.path or path.startswith(("/login", "/mfa", "/s/", "/f/", "/p/", "/static/")):
        return None
    return path + (("?" + u.query) if u.query else "")


def context(db) -> dict:
    user = g.get("user")
    ep = request.endpoint or ""
    if not user or ep.startswith(("public", "static", "pwa", "auth.login", "auth.mfa")):
        return {}
    key = module_for(ep)
    mod = BY_KEY.get(key) if key else None
    sub = []
    if mod:
        for label, endpoint, args, cap in mod["pages"]:
            if not _allowed(db, user, cap):
                continue
            try:
                href = url_for(endpoint, **args)
            except Exception:  # noqa: BLE001 — a page that doesn't exist in this build is simply not shown
                continue
            on = endpoint == ep and all(request.args.get(k) == str(v) for k, v in args.items()) and (
                args or not any(request.args.get(k) for k in ("queue", "kind")))
            sub.append({"label": label, "href": href, "on": on})
    from ..domain import features as FT
    if FT.is_on(db, "nav_six_pillars"):
        pil, sub, menu6 = _pillar_nav(db, user, ep)
        mod = {"key": pil["key"], "label": pil["label"], "icon": pil["icon"]} if pil else None
    home = sub[0]["href"] if sub else url_for("main.my_day")
    is_home = any(s["on"] for s in sub)
    parent = PARENT.get(ep)
    up = url_for(parent) if parent else (home if not is_home else None)
    back = _safe_back(request.args.get("back")) or _safe_back(request.referrer) or up
    menu = []
    for m in MODULES:
        pages = [p for p in m["pages"] if _allowed(db, user, p[3])]
        if not pages:
            continue
        try:
            href = url_for(pages[0][1], **pages[0][2])
        except Exception:  # noqa: BLE001
            continue
        menu.append({"key": m["key"], "label": m["label"], "icon": m["icon"], "href": href, "on": m["key"] == key})
    if FT.is_on(db, "nav_six_pillars"):
        menu = menu6
    simple = FT.is_on(db, "simple_mode") and user_can(db, user, "crm.view")
    if simple:                       # 4 things a telecaller does, everything else under "More"
        top = [("My leads", "simple.index", "users", ep in ("simple.index", "simple.lead", "simple.assign_many")),
               ("Chats", "inbox.index", "chat", ep.startswith("inbox.") and ep not in ("inbox.batches", "inbox.batch")),
               ("Groups", "simple.groups", "link", ep == "simple.groups"),
               ("Add lead", "simple.add", "store", ep == "simple.add")]
        first = [{"key": "s_" + e.split(".")[1], "label": lab, "icon": ic, "href": url_for(e), "on": on}
                 for lab, e, ic, on in top if e != "simple.add" or user_can(db, user, "crm.create")]
        hrefs = {x["href"] for x in first}
        menu = first + [{**m, "more": True, "on": m["on"] and not any(x["on"] for x in first)} for m in menu
                        if m["href"] not in hrefs]
    links = []
    if ep in ("sellers.detail", "buyers.detail") and user_can(db, user, "crm.view"):
        oid = (request.view_args or {}).get("opp_id")
        opp = db.one("SELECT id, kind, contact_id FROM opportunities WHERE id = ?", (oid,)) if oid else None
        if opp:
            links = related(db, opp)
    return {"related_links": links, "nav": {"module": mod, "module_label": mod["label"] if mod else None, "home": home, "sub": sub,
                    "is_home": is_home, "back": back if not (is_home and back == home) else back,
                    "show_back": not (ep == "main.my_day"), "menu": menu, "simple": simple}}


def related(db, opp: dict) -> list[dict]:
    """Everything in other modules connected to this salon owner / buyer — one strip at the top of the record."""
    oid, kind = opp["id"], opp["kind"]
    base = "sellers.detail" if kind == "seller" else "buyers.detail"
    out = []
    n = db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'opportunity' AND entity_id = ? AND status = 'open'",
                  (oid,)) or 0
    out.append({"label": "Open tasks", "n": n, "href": url_for(base, opp_id=oid) + "#log-call", "tone": "warn" if n else ""})
    conv = db.one("SELECT c.id, c.unread FROM conversations c JOIN conversation_links l ON l.conversation_id = c.id "
                  "WHERE l.opportunity_id = ? ORDER BY c.last_message_at DESC LIMIT 1", (oid,))
    if not conv:
        conv = db.one("SELECT id, unread FROM conversations WHERE contact_id = ? ORDER BY last_message_at DESC LIMIT 1",
                      (opp["contact_id"],))
    if conv:
        out.append({"label": "WhatsApp chat", "n": conv["unread"] or None, "href": url_for("inbox.thread", conv_id=conv["id"]),
                    "tone": "hot" if conv["unread"] else ""})
    col = "seller_opp_id" if kind == "seller" else "buyer_opp_id"
    n = db.scalar(f"SELECT COUNT(*) FROM match_candidates WHERE {col} = ? AND suppressed = 0", (oid,)) or 0
    if n:
        out.append({"label": "Matches", "n": n, "href": url_for(base, opp_id=oid, tab="matches")})
    deals = db.all(f"SELECT id, ref_code FROM deals WHERE {col} = ? ORDER BY id DESC", (oid,))
    for d in deals[:2]:
        out.append({"label": f"Deal {d['ref_code']}", "href": url_for("deals.detail", deal_id=d["id"])})
    sub = db.one("SELECT id, status FROM form_submissions WHERE opportunity_id = ? AND status <> 'draft' "
                 "ORDER BY id DESC LIMIT 1", (oid,))  # a draft (still being filled) has nothing to review yet
    if sub:
        out.append({"label": "Form answers", "href": url_for("forms.review", sub_id=sub["id"]),
                    "tone": "warn" if sub["status"] in ("submitted", "pending_review") else ""})
    if kind == "seller":
        prof = db.one("SELECT form_status, chairpe_status FROM pilot_profiles WHERE opportunity_id = ?", (oid,))
        if prof:
            out.append({"label": "Pilot program", "href": url_for("sellers.detail", opp_id=oid, tab="pilot")})
    nxt = db.one("SELECT due_at FROM tasks WHERE entity_type = 'opportunity' AND entity_id = ? AND status = 'open' "
                 "AND task_type IN ('visit','call') AND due_at IS NOT NULL ORDER BY due_at LIMIT 1", (oid,))
    if nxt:
        out.append({"label": "Calendar", "href": url_for("channels.calendar"), "note": nxt["due_at"]})
    for o in db.all("SELECT id, kind, ref_code FROM opportunities WHERE contact_id = ? AND id <> ? ORDER BY id",
                    (opp["contact_id"], oid))[:3]:
        out.append({"label": ("Also a buyer " if o["kind"] == "buyer" else "Also selling ") + o["ref_code"],
                    "href": url_for("buyers.detail" if o["kind"] == "buyer" else "sellers.detail", opp_id=o["id"])})
    return out
