"""Broadcasts: who gets a bulk WhatsApp, and the checks that keep it inside Meta's rules.

* Targeting inside TeamOS: any mix of salon owners, investors / buyers, academy inquiries and job seekers, with their
  stages / statuses, city, area, owner, source, temperature and days since the last contact.
* A list from outside: an Excel / CSV file or a Google Sheets link. The admin picks the tab, the name and mobile
  columns, and which column fills each blank of the template. Numbers are checked and de-duplicated; people already in
  TeamOS are matched (never duplicated); an opt-out is never overridden.
* Pre-flight before approval and before sending: the template is approved by Meta with exactly our wording, every blank
  has a value, Meta's category is respected (MARKETING needs marketing consent), the number's quality and sending
  status are fine, and the daily limit has room. Anything that would make Meta refuse a message stops the batch first.
"""
from __future__ import annotations

import json
from datetime import timedelta

from .. import audit, messaging
from ..permissions import user_can
from ..timeutil import now_iso, now_utc, to_iso
from .common import normalize_indian_mobile
from .errors import PermissionDenied, ValidationError

TYPES = {"seller": "Salon owners", "buyer": "Investors / buyers", "academy": "Academy learners", "job": "Staff candidates (job seekers)"}
INQ_KINDS = ("academy", "job")
OPP_STATUSES = {"active": "Active", "holding": "On hold / nurture", "closed": "Closed (win-back)"}
MAX_ROWS = 20000
AUTO_VARS = {"name", "sender", "phone"}          # filled for every person automatically


# -- inquiries (academy / job seekers) as an audience ------------------------------------------------
# Academy learners live in academy_leads (their stage plays the part of the status); old academy inquiries still count.
INQ_SRC = ("(SELECT id, kind, status, city, locality, owner_id, temperature, last_contact_at, phone_normalized, "
           "full_name, source, ref_code FROM inquiries UNION ALL SELECT id, 'academy', stage, city, NULL, counsellor_id, "
           "temperature, last_contact_at, phone_normalized, full_name, source, ref_code FROM academy_leads UNION ALL "
           "SELECT id, 'job', stage, city, COALESCE(area, current_location), recruiter_id, temperature, last_contact_at, "
           "phone_normalized, full_name, source, ref_code FROM staff_candidates)")
def inquiry_where(filters: dict) -> tuple[str, list] | None:
    kinds = [k for k in (filters.get("kinds") or []) if k in INQ_KINDS]
    if not kinds:
        return None
    w, p = ["i.kind IN (" + ",".join("?" * len(kinds)) + ")"], list(kinds)
    st = [s for s in (filters.get("inq_statuses") or []) if s]
    plain = [s for s in st if ":" not in s]
    pairs = [s.split(":", 1) for s in st if ":" in s]
    if plain or pairs:
        parts = []
        if plain:
            parts.append("i.status IN (" + ",".join("?" * len(plain)) + ")")
            p += plain
        for kind, status in pairs:
            parts.append("(i.kind = ? AND i.status = ?)")
            p += [kind, status]
        w.append("(" + " OR ".join(parts) + ")")
    else:
        w.append("i.status NOT IN ('closed', 'not_interested', 'not_suitable', 'lost', 'not_fit')")
    if (filters.get("city") or "").strip():
        w.append("LOWER(i.city) = LOWER(?)")
        p.append(filters["city"].strip())
    if (filters.get("locality") or "").strip():
        w.append("LOWER(i.locality) LIKE LOWER(?)")
        p.append("%" + filters["locality"].strip() + "%")
    if str(filters.get("owner_id") or "").isdigit():
        w.append("i.owner_id = ?")
        p.append(int(filters["owner_id"]))
    if filters.get("temperature") in ("hot", "warm", "cold"):
        w.append("i.temperature = ?")
        p.append(filters["temperature"])
    if str(filters.get("idle_days") or "").isdigit() and int(filters["idle_days"]) > 0:
        w.append("(i.last_contact_at IS NULL OR i.last_contact_at < ?)")
        p.append(to_iso(now_utc() - timedelta(days=int(filters["idle_days"]))))
    w.append("i.phone_normalized IS NOT NULL")
    return " AND ".join(w), p


def inquiry_count(db, filters: dict) -> int:
    q = inquiry_where(filters)
    if not q:
        return 0
    return db.scalar("SELECT COUNT(DISTINCT i.phone_normalized) FROM " + INQ_SRC + " i WHERE " + q[0], q[1]) or 0


def _latest(db, contact_id, purpose):
    return db.one("SELECT * FROM contact_consents WHERE contact_id = ? AND purpose = ? ORDER BY captured_at DESC, id "
                  "DESC LIMIT 1", (contact_id, purpose))


def contact_for(db, phone: str, name: str | None, actor: dict | None, city: str | None = None) -> int:
    """The contact with this mobile (main or alternate) — or a new one. Never a duplicate."""
    c = db.one("SELECT id FROM contacts WHERE phone_normalized = ? OR alt_phone_normalized = ? ORDER BY id LIMIT 1",
               (phone, phone))
    if c:
        return c["id"]
    now = now_iso()
    return db.insert("contacts", {"full_name": (name or "").strip()[:120] or "WhatsApp contact", "phone_normalized": phone,
                                  "phone_raw": phone, "city": (city or "").strip()[:80] or None,
                                  "created_by": actor["id"] if actor else None, "created_at": now, "updated_at": now})


def grant(db, contact_id: int, purpose: str, source: str, actor: dict | None, note: str) -> bool:
    """Record consent unless the person has refused it (opt-out / do-not-contact always wins). True if granted now."""
    if db.scalar("SELECT do_not_contact FROM contacts WHERE id = ?", (contact_id,)):
        return False
    for p in ("service_contact", purpose):
        last = _latest(db, contact_id, p)
        if last and not last["granted"]:
            return False                      # they said no (STOP, do-not-contact): never switched back on here
    last = _latest(db, contact_id, purpose)
    if last and last["granted"]:
        return False
    db.insert("contact_consents", {"contact_id": contact_id, "purpose": purpose, "channel": "whatsapp", "granted": 1,
                                   "source": source[:120], "note": note[:300], "captured_by": actor["id"] if actor else None,
                                   "captured_at": now_iso()})
    return True


def add_inquiry_recipients(db, batch_id: int, filters: dict, actor: dict) -> int:
    """Academy / job inquiries in the batch: matched to (or made into) a contact. They contacted us themselves, so
    contact consent is recorded once (marketing consent is never assumed)."""
    q = inquiry_where(filters)
    if not q:
        return 0
    n = 0
    for i in db.all("SELECT i.* FROM " + INQ_SRC + " i WHERE " + q[0] + " ORDER BY i.id", q[1]):
        cid = contact_for(db, i["phone_normalized"], i["full_name"], actor, i.get("city"))
        grant(db, cid, "service_contact", f"inquiry:{i['kind']}:{i.get('source') or 'other'}", actor,
              f"{i['ref_code'] or 'Inquiry'} — they contacted us themselves")
        if not db.scalar("SELECT id FROM batch_recipients WHERE batch_id = ? AND contact_id = ?", (batch_id, cid)):
            db.insert("batch_recipients", {"batch_id": batch_id, "contact_id": cid})
            n += 1
    return n


# -- a list from a file or a Google Sheet ------------------------------------------------------------
def _parse(filename: str, data: bytes) -> list[dict]:
    from . import smart_import as SI
    tabs = []
    for name, rows in SI.read_workbook(filename, data):
        rows = [r for r in rows if any((c or "").strip() for c in r)]
        if not rows:
            continue
        hi, header = SI.find_header(rows)
        if hi is None:
            hi, header = 0, rows[0]
        width = max(len(r) for r in rows)
        header = [(h or "").strip() or f"Column {i + 1}" for i, h in enumerate(list(header) + [""] * (width - len(header)))]
        body = [list(r) + [""] * (width - len(r)) for r in rows[hi + 1:]][:MAX_ROWS]
        tabs.append({"name": name, "header": header, "rows": body})
    if not tabs:
        raise ValidationError({"file": "No rows found in this file."})
    return tabs


def upload(db, actor, filename: str, data: bytes) -> int:
    if not user_can(db, actor, "crm.assign"):
        raise PermissionDenied("crm.assign")
    if not data:
        raise ValidationError({"file": "Choose an Excel or CSV file, or paste a Google Sheets link."})
    if not (filename or "").lower().endswith((".xlsx", ".csv")):
        raise ValidationError({"file": "Upload an .xlsx or .csv file (in Excel: File → Save as → Excel Workbook)."})
    tabs = _parse(filename, data)
    with db:
        return db.insert("broadcast_uploads", {"filename": filename[:200], "tabs": json.dumps(tabs, ensure_ascii=False),
                                               "created_by": actor["id"], "created_at": now_iso()})


def upload_link(db, actor, url: str) -> int:
    from . import connected_sheets as CS
    name, data = CS.fetch((url or "").strip())
    return upload(db, actor, name, data)


def load_upload(db, uid: int) -> dict | None:
    r = db.one("SELECT * FROM broadcast_uploads WHERE id = ?", (uid,))
    if not r:
        return None
    r["tabs"] = json.loads(r["tabs"])
    return r


def guess(header: list[str]) -> dict:
    """Which column is probably the name, the mobile, the city / area."""
    out = {}
    for i, h in enumerate(header):
        k = h.lower()
        if "phone" in out and "name" in out and "area" in out and "city" in out:
            break
        if "phone" not in out and any(w in k for w in ("mobile", "phone", "whatsapp", "contact no", "number")):
            out["phone"] = i
        elif "name" not in out and "name" in k and not any(w in k for w in ("salon", "business", "company", "user")):
            out["name"] = i
        elif "city" not in out and "city" in k:
            out["city"] = i
        elif "area" not in out and any(w in k for w in ("area", "locality", "location")):
            out["area"] = i
    return out


def placeholders_to_fill(t: dict) -> list[str]:
    return [p for p in messaging.ordered_placeholders(t["body"]) if p not in AUTO_VARS]


def create_from_upload(db, actor, uid: int, form) -> tuple[int, dict]:
    """Make a draft batch from the chosen tab and columns. Returns (batch id, report)."""
    from . import inbox as I
    if not user_can(db, actor, "crm.assign"):
        raise PermissionDenied("crm.assign")
    up = load_upload(db, uid)
    if not up:
        raise ValidationError({"file": "This upload has expired — upload the file again."})
    tab = next((t for t in up["tabs"] if t["name"] == form.get("tab")), None)
    if not tab:
        raise ValidationError({"tab": "Choose the tab (sheet) to use."})
    t = I.template(db, form.get("template_key") or "")
    if not t or not I.batch_allowed(t):
        raise ValidationError({"template": "Choose a template that can go to a group."})
    live = messaging.whatsapp_status(I._config())["live"]
    if live and not any(u["key"] == t["key"] for u in I.usable_templates(db, True)):
        raise ValidationError({"template": "This template is not approved by Meta with this exact wording yet."})

    def col(key):
        v = form.get(key)
        return int(v) if v not in (None, "") and str(v).lstrip("-").isdigit() and 0 <= int(v) < len(tab["header"]) else None
    phone_col, name_col = col("phone_col"), col("name_col")
    if phone_col is None:
        raise ValidationError({"phone_col": "Choose the column with the mobile numbers."})
    var_cols, defaults = {}, {}
    for p in placeholders_to_fill(t):
        c, d = col(f"var_col_{p}"), (form.get(f"var_default_{p}") or "").strip()
        if c is None and not d:
            raise ValidationError({"vars": f"Choose a column for {{{p}}} or type one value for everyone."})
        if c is not None:
            var_cols[p] = c
        if d:
            defaults[p] = d
    name = (form.get("name") or "").strip() or f"{up['filename']} · {tab['name']}"
    declared = form.get("consent_declared") == "1"
    marketing = t["category"] == "marketing" or t.get("meta_category") == "MARKETING"
    if marketing and I.utility_only(db):
        raise ValidationError({"template": "Meta charges this template as marketing, and TeamOS is set to send utility messages only (WhatsApp → Settings → Message costs)."})
    report = {"rows": len(tab["rows"]), "invalid": 0, "duplicates": 0, "missing": 0, "added": 0, "new_contacts": 0,
              "consent_recorded": 0}
    seen = set()
    now = now_iso()
    with db:
        bid = db.insert("batches", {"name": name[:120], "template_key": t["key"],
                                    "audience": json.dumps({"key": "upload", "variables": defaults,
                                                            "filename": up["filename"], "tab": tab["name"]}),
                                    "status": "draft", "created_by": actor["id"], "created_at": now, "updated_at": now})
        for row in tab["rows"]:
            phone, err = normalize_indian_mobile(str(row[phone_col] or "").strip())
            if err or not phone:
                report["invalid"] += 1
                continue
            if phone in seen:
                report["duplicates"] += 1
                continue
            seen.add(phone)
            who = (row[name_col] or "").strip() if name_col is not None else ""
            before = db.scalar("SELECT COUNT(*) FROM contacts")
            cid = contact_for(db, phone, who, actor)
            report["new_contacts"] += db.scalar("SELECT COUNT(*) FROM contacts") - before
            if declared:
                src = f"broadcast_list:{up['filename'][:60]}"
                note = "Admin confirmed this list agreed to WhatsApp messages from Salon Shastra"
                got = grant(db, cid, "service_contact", src, actor, note)
                if marketing:
                    got = grant(db, cid, "marketing", src, actor, note) or got
                report["consent_recorded"] += 1 if got else 0
            values = {p: (str(row[c]).strip() if row[c] is not None else "") for p, c in var_cols.items()}
            if who:
                values["name"] = who.split()[0][:40]
            missing = [p for p in placeholders_to_fill(t) if not (values.get(p) or defaults.get(p))]
            if db.scalar("SELECT id FROM batch_recipients WHERE batch_id = ? AND contact_id = ?", (bid, cid)):
                report["duplicates"] += 1
                continue
            rec = {"batch_id": bid, "contact_id": cid, "variables": json.dumps(values, ensure_ascii=False)}
            if missing:
                rec.update(status="suppressed", reason="no value for " + ", ".join("{" + m + "}" for m in missing))
                report["missing"] += 1
            db.insert("batch_recipients", rec)
            report["added"] += 1
        if not report["added"]:
            raise ValidationError({"phone_col": "No valid Indian mobile numbers in that column."})
        audit.record(db, actor["id"], "batch.created", "batch", bid, {"audience": "upload", "template": t["key"],
                                                                      **report})
    return bid, report


def purge_uploads(db) -> int:
    old = to_iso(now_utc() - timedelta(days=2))
    return db.execute("DELETE FROM broadcast_uploads WHERE created_at < ?", (old,)).rowcount or 0


# -- pre-flight: nothing that Meta would refuse ---------------------------------------------------------
def preflight(db, batch_id: int) -> list[dict]:
    """[{ok: True/False/None (warning), label, detail}] — any False blocks approval and sending."""
    from . import automations as A
    from . import inbox as I
    b = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    t = I.template(db, b["template_key"])
    cfg = I._config()
    live = messaging.whatsapp_status(cfg)["live"]
    out = []
    if not t:
        return [{"ok": False, "label": "Template", "detail": "The template no longer exists."}]
    if live:
        ready = t["status"] == "provider_approved" and t.get("meta_status") == "APPROVED" and not t.get("meta_issue")
        out.append({"ok": ready, "label": "Approved by Meta",
                    "detail": "Approved, with exactly this wording." if ready else
                    (t.get("meta_issue") or "Not approved by Meta yet") + " — it would be refused."})
    else:
        out.append({"ok": None, "label": "Approved by Meta", "detail": "Test-only mode: messages are simulated. "
                    + ("Meta has approved it." if t.get("meta_status") == "APPROVED" else
                       "Meta has NOT approved it yet — it could not go out live.")})
    variables = json.loads(b["audience"]).get("variables", {})
    blanks = placeholders_to_fill(t)
    missing_global = [p for p in blanks if not variables.get(p)]
    if missing_global:
        per_row = db.scalar("SELECT COUNT(*) FROM batch_recipients WHERE batch_id = ? AND status = 'pending' AND "
                            "(variables IS NULL OR variables = '')", (batch_id,))
        out.append({"ok": not per_row, "label": "Every blank filled",
                    "detail": ("Missing a value for " + ", ".join("{" + m + "}" for m in missing_global) +
                               f" for {per_row} people.") if per_row else "Each person has their own values."})
    else:
        out.append({"ok": True, "label": "Every blank filled", "detail": "Name, sender and number are automatic; "
                    + (", ".join(f"{{{p}}} = {variables[p]}" for p in blanks) or "no other blanks") + "."})
    skipped = db.scalar("SELECT COUNT(*) FROM batch_recipients WHERE batch_id = ? AND reason LIKE 'no value for%'",
                        (batch_id,))
    if skipped:
        out.append({"ok": None, "label": "Rows without a value", "detail": f"{skipped} people had an empty cell for a "
                    "blank and are skipped (Meta refuses empty values)."})
    if t["category"] == "marketing" or t.get("meta_category") == "MARKETING":
        out.append({"ok": None, "label": "Meta treats it as marketing",
                    "detail": "Only people who agreed to updates receive it (≈ ₹0.88 each); others are skipped, so "
                              "Meta never refuses it for missing opt-in."})
    st = messaging.standing(db) or {}
    q = (st.get("quality") or "").upper()
    if q == "RED":
        out.append({"ok": False, "label": "Number quality", "detail": "Quality is LOW (red). Sending a broadcast now "
                    "risks the number being restricted — wait until it recovers."})
    elif q == "YELLOW":
        out.append({"ok": None, "label": "Number quality", "detail": "Quality is MEDIUM — send to your warmest people "
                    "only, and smaller groups."})
    elif q:
        out.append({"ok": True, "label": "Number quality", "detail": "High (green)."})
    if st.get("can_send") and str(st["can_send"]).upper() not in ("AVAILABLE", "LIMITED"):
        out.append({"ok": False, "label": "Meta allows sending", "detail": f"Meta reports sending as "
                    f"{str(st['can_send']).lower()} — fix this in WhatsApp Manager first."})
    s = I.batch_summary(db, batch_id)
    if s["cap"] and s["eligible_now"] > (s["room_today"] or 0):
        out.append({"ok": None, "label": "Daily limit", "detail": f"{s['eligible_now']:,} people, {s['room_today']:,} "
                    f"left today — the rest goes out automatically over about {s['days']} days."})
    elif s["cap"]:
        out.append({"ok": True, "label": "Daily limit", "detail": f"Fits today ({s['room_today']:,} left of "
                    f"{s['cap']:,})."})
    held = A.bulk_send_blockers(db, cfg)
    if held:
        out.append({"ok": None, "label": "Right now", "detail": " ".join(held)})
    if not s["eligible_now"]:
        out.append({"ok": False, "label": "Who can receive it", "detail": "Nobody in this batch can receive it yet "
                    f"(no {s['purpose']} consent, opted out or do-not-contact)."})
    return out


def blockers(db, batch_id: int) -> list[str]:
    return [f"{x['label']}: {x['detail']}" for x in preflight(db, batch_id) if x["ok"] is False]


# -- before sending: what a real person sees, and a test to your own phone --------------------------------
def sample(db, batch_id: int) -> dict | None:
    """The message exactly as the first person who can receive it will see it."""
    from . import inbox as I
    from . import wa_auto as W
    b = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    t = I.template(db, b["template_key"])
    if not t:
        return None
    cat = "marketing" if t["category"] == "marketing" or t.get("meta_category") == "MARKETING" else t["category"]
    rows = db.all("SELECT r.*, c.full_name, o.primary_owner_id FROM batch_recipients r JOIN contacts c ON "
                  "c.id = r.contact_id LEFT JOIN opportunities o ON o.id = r.opportunity_id WHERE r.batch_id = ? AND "
                  "r.status = 'pending' ORDER BY r.id LIMIT 25", (batch_id,))
    pick = next((r for r in rows if not I.check_send(db, None, r["contact_id"], cat)[0]), rows[0] if rows else None)
    if not pick:
        return None
    owner = db.one("SELECT id, full_name FROM users WHERE id = ?", (pick["primary_owner_id"],)) \
        if pick["primary_owner_id"] else None
    who = owner or db.one("SELECT id, full_name FROM users WHERE id = ?", (b["created_by"],))
    v = {**json.loads(b["audience"]).get("variables", {}), "name": (pick["full_name"] or "there").split()[0],
         "sender": who["full_name"].split()[0] if who else "Salon Shastra",
         "phone": (W.direct_number(db, who["id"]) if who else None) or W.COMPANY_NUMBER}
    v.update({k: x for k, x in json.loads(pick.get("variables") or "{}").items() if str(x or "").strip()})
    return {"to": pick["full_name"], "text": messaging.render(t["body"], v), "variables": v}


def test_send(db, actor, batch_id: int) -> dict:
    """Send the batch's message to the admin's own WhatsApp number (Users / WhatsApp → team numbers)."""
    from . import inbox as I
    from .. import meta_templates as MT
    if not user_can(db, actor, "crm.assign"):
        raise PermissionDenied("crm.assign")
    mine = db.scalar("SELECT wa_number FROM users WHERE id = ?", (actor["id"],))
    if not mine:
        raise ValidationError({"test": "Add your own WhatsApp number in Tools & admin → WhatsApp → Team WhatsApp "
                                       "numbers, then try again."})
    b = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    t = I.template(db, b["template_key"])
    if I.is_marketing(t) and I.utility_only(db):
        raise ValidationError({"test": "Meta charges this template as marketing, and TeamOS is set to send utility messages only (WhatsApp → Settings → Message costs)."})
    sm = sample(db, batch_id) or {"variables": {}}
    v = sm["variables"]
    live = messaging.whatsapp_status(I._config())["live"]
    if live and not (t["status"] == "provider_approved" and t.get("meta_status") == "APPROVED"):
        raise ValidationError({"test": "This template is not approved by Meta yet, so it cannot be sent."})
    prov = messaging.provider(I._config())
    res = prov.send(mine, messaging.render(t["body"], v), t["key"],
                    template_name=t["provider_name"] or MT.meta_name(t["key"]), language=t["language"] or "en",
                    params=[MT.clean_param(v.get(x, "")) for x in messaging.ordered_placeholders(t["body"])])
    audit.record(db, actor["id"], "batch.test_send", "batch", batch_id, {"status": res.get("status")})
    if res.get("status") == "failed":
        raise ValidationError({"test": "Meta did not accept the test: " + (res.get("detail") or "")[:200]})
    return res


# -- schedule ----------------------------------------------------------------------------------------
def schedule(db, actor, batch_id: int, when_iso: str | None) -> None:
    """Send an approved batch at a set time (the 10-minute job starts it). None cancels the schedule."""
    from . import inbox as I
    if not user_can(db, actor, "crm.assign"):
        raise PermissionDenied("crm.assign")
    b = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    if not b or b["status"] != "approved":
        raise ValidationError({"schedule": "Approve the batch first."})
    counts = json.loads(b["counts"]) if b["counts"] else {}
    if counts.get("state") in ("sending", "waiting"):
        raise ValidationError({"schedule": "This batch is already sending."})
    if when_iso:
        if when_iso <= now_iso():
            raise ValidationError({"schedule": "Choose a time in the future."})
        stop = blockers(db, batch_id)
        if stop:
            raise ValidationError({"schedule": "Not scheduled — " + " · ".join(stop)})
        counts.update(state="scheduled", at=when_iso, by=actor["id"], why=None)
    else:
        for k in ("state", "at"):
            counts.pop(k, None)
    with db:
        db.update("batches", batch_id, {"counts": json.dumps(counts), "updated_at": now_iso()})
        audit.record(db, actor["id"], "batch.scheduled", "batch", batch_id, {"at": when_iso})


def start_due(db) -> str:
    """Scheduled batches whose time has come start sending (called by the 10-minute job)."""
    from . import inbox as I
    started = []
    for b in db.all("SELECT * FROM batches WHERE status = 'approved' AND counts IS NOT NULL"):
        c = json.loads(b["counts"] or "{}")
        if c.get("state") == "scheduled" and (c.get("at") or "9999") <= now_iso():
            actor = db.one("SELECT * FROM users WHERE id = ?", (c.get("by"),))
            try:
                c.pop("state", None)
                db.update("batches", b["id"], {"counts": json.dumps(c)})
                I.send_batch(db, actor, b["id"])
                started.append(f"#{b['id']}")
            except ValidationError as e:
                c.update(state="scheduled_failed", why=" ".join(str(x) for x in e.errors.values())[:300])
                db.update("batches", b["id"], {"counts": json.dumps(c), "updated_at": now_iso()})
                if actor:
                    from . import tasks as T
                    T.notify(db, actor["id"], "system", f"Scheduled WhatsApp batch “{b['name']}” did not start: "
                             + c["why"][:200], f"/inbox/batches/{b['id']}")
    return ("started " + ", ".join(started)) if started else ""


# -- results: who got it, who read, who replied — and sending again to a slice ------------------------------
SEGMENTS = {"all": "Everyone", "delivered": "Delivered", "read": "Read", "not_read": "Sent but not read",
            "replied": "Replied", "not_replied": "Sent, no reply", "failed": "Failed", "skipped": "Skipped"}
_REPLIED = ("EXISTS (SELECT 1 FROM messages i WHERE i.conversation_id = m.conversation_id AND i.direction = 'in' "
            "AND i.created_at >= m.created_at)")
_SEG_SQL = {"all": "1 = 1", "delivered": "m.status IN ('delivered', 'read')", "read": "m.status = 'read'",
            "not_read": "r.status = 'sent' AND COALESCE(m.status, '') <> 'read'", "replied": _REPLIED,
            "not_replied": "r.status = 'sent' AND m.id IS NOT NULL AND NOT " + _REPLIED,
            "failed": "(r.status = 'failed' OR m.status = 'failed')", "skipped": "r.status = 'suppressed'"}


def results(db, batch_id: int, segment: str = "all", limit: int | None = 300) -> list[dict]:
    seg = _SEG_SQL.get(segment, "1 = 1")
    rows = db.all("SELECT r.id, r.status AS r_status, r.reason, c.full_name, c.phone_normalized, m.status AS m_status, "
                  "m.created_at AS sent_at, m.status_at, m.error, " + _REPLIED.replace("EXISTS", "CASE WHEN EXISTS")
                  + " THEN 1 ELSE 0 END AS replied FROM batch_recipients r JOIN contacts c ON c.id = r.contact_id "
                  "LEFT JOIN messages m ON m.id = r.message_id WHERE r.batch_id = ? AND " + seg +
                  " ORDER BY r.id" + (f" LIMIT {int(limit)}" if limit else ""), (batch_id,))
    for r in rows:
        r["state"] = ("replied" if r["replied"] else r["m_status"] if r["m_status"] in ("read", "delivered", "failed")
                      else "sent" if r["r_status"] == "sent" else "skipped" if r["r_status"] == "suppressed"
                      else r["r_status"])
    return rows


def segment_counts(db, batch_id: int) -> dict:
    return {k: db.scalar("SELECT COUNT(*) FROM batch_recipients r LEFT JOIN messages m ON m.id = r.message_id "
                         "WHERE r.batch_id = ? AND " + sql, (batch_id,)) for k, sql in _SEG_SQL.items()}


def export_csv(db, batch_id: int) -> str:
    import csv
    import io
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Name", "Mobile", "Result", "Sent at", "Last update", "Note"])
    for r in results(db, batch_id, "all", limit=None):
        w.writerow([r["full_name"], r["phone_normalized"], r["state"], r["sent_at"] or "", r["status_at"] or "",
                    r["error"] or r["reason"] or ""])
    return out.getvalue()


def retarget(db, actor, batch_id: int, segment: str, template_key: str, name: str | None) -> int:
    """A new draft batch for one slice of this one (e.g. sent but not read) — with any approved template."""
    from . import inbox as I
    if not user_can(db, actor, "crm.log_activity"):
        raise PermissionDenied("crm.log_activity")
    if segment not in SEGMENTS or segment == "all":
        raise ValidationError({"segment": "Choose who to send to again."})
    b = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    t = I.template(db, template_key or "")
    if not b or not t or not I.batch_allowed(t):
        raise ValidationError({"template": "Choose a template that can go to a group."})
    old = json.loads(b["audience"])
    variables = old.get("variables", {}) if template_key == b["template_key"] else {}
    probs = I.template_problems(t, {**variables, "name": "x", "sender": "x", "phone": "x"},
                                messaging.whatsapp_status(I._config())["live"])
    if probs:
        raise ValidationError({"template": "; ".join(probs) + " — send the same template again, or one without "
                                                               "extra blanks."})
    now = now_iso()
    with db:
        nid = db.insert("batches", {"name": (name or f"{b['name']} · {SEGMENTS[segment].lower()}")[:120],
                                    "template_key": t["key"],
                                    "audience": json.dumps({"key": "retarget", "from_batch": batch_id,
                                                            "segment": segment, "variables": variables}),
                                    "status": "draft", "created_by": actor["id"], "created_at": now, "updated_at": now})
        db.execute("INSERT INTO batch_recipients (batch_id, contact_id, opportunity_id, variables) SELECT ?, "
                   "r.contact_id, r.opportunity_id, r.variables FROM batch_recipients r LEFT JOIN messages m ON "
                   "m.id = r.message_id WHERE r.batch_id = ? AND " + _SEG_SQL[segment], (nid, batch_id))
        n = db.scalar("SELECT COUNT(*) FROM batch_recipients WHERE batch_id = ?", (nid,))
        if not n:
            raise ValidationError({"segment": "Nobody in that group."})
        audit.record(db, actor["id"], "batch.retarget", "batch", nid, {"from": batch_id, "segment": segment,
                                                                        "people": n})
    return nid


def list_stats(db, batch_ids: list[int]) -> dict:
    """Delivery / read / reply rates for the batch list."""
    out = {}
    for bid in batch_ids:
        c = segment_counts(db, bid)
        sent = db.scalar("SELECT COUNT(*) FROM batch_recipients WHERE batch_id = ? AND status IN ('sent', 'failed')",
                         (bid,)) or 0
        out[bid] = {"sent": sent, "delivered": round(100 * c["delivered"] / sent) if sent else None,
                    "read": round(100 * c["read"] / sent) if sent else None,
                    "replied": round(100 * c["replied"] / sent) if sent else None}
    return out
