"""Academy imports from Excel / CSV / Google Sheets — the sheets the team already keeps.

Recognised by their headings (per tab):
* Counselling sheets — Name, Number, Call status, Role, City, Experience, Age, Education, Interested in course / batch,
  Lead type, Intent, Follow-up date, Decision maker, Office visit status, Slot payment, Consultation date, Overall
  status, Remarks, Reasons.
* Contact lists — Name, "Phone 1 - Value", Notes ("Source: <file>.csv" becomes the lead source).
* Batch / fee sheets — Name, Phone, Joining date, Registration amount, First / second / third payment, dates and modes.

A number already in the Academy is never duplicated: empty fields are filled, the remarks are added to the timeline,
and the stage only ever moves forward. The tab name decides the counsellor when it is a team member's name
(e.g. "Harika"). Past follow-up dates from old sheets do not flood today's call queue.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from ..timeutil import IST, now_iso, now_utc, to_iso
from . import academy as A
from . import tasks as T
from .common import normalize_indian_mobile

COLS = {  # field -> words to look for in the heading (first match wins)
    "full_name": ["name of the student", "student name", "full name", "name"],
    "nick_name": ["nick name", "preferred name"],
    "phone": ["phone 1 - value", "phone numbers", "phone number", "mobile", "number", "phone", "whatsapp"],
    "call_status": ["call status"], "date": ["date"], "profile": ["role", "profile", "occupation"],
    "city": ["city", "location", "area"], "experience": ["experience"], "age": ["age"],
    "education": ["education", "qualification"], "course": ["interested in course", "course"],
    "batch": ["interested in batch", "batch"], "lead_type": ["lead type", "temperature"], "intent": ["intent"],
    "follow_up": ["folow up", "follow up", "followup", "follow-up"], "decider": ["authority", "decision"],
    "visit": ["office visit"], "slot": ["payment done for slot", "slot booking"], "slot_date": ["payment done date"],
    "consultation": ["consultation date"], "overall": ["overall status"], "remarks": ["remarks", "remarsk", "notes"],
    "reasons": ["reasons"], "joining": ["joining date"], "registration": ["registration amount"],
    "first": ["first payment"], "second": ["second payment"], "third": ["third payment"],
    "payment_status": ["payment status"], "total_paid": ["total paid"], "source": ["source", "lead source"],
}
BLANK = re.compile(r"^(column \d+)?$")          # a heading left empty in the sheet (we name those "Column N")


def _norm(h: str) -> str:
    return re.sub(r"\s+", " ", (h or "").replace("\n", " ").strip().lower())


def columns(header: list[str], rows: list | None = None) -> dict:
    """field -> column index, matched on the headings (exact phrase first, then 'contains'); columns with an empty
    heading are recognised from what is in them."""
    hs = [_norm(h) for h in header]
    out, used = {}, set()
    for field, words in COLS.items():
        for w in words:
            hit = next((i for i, h in enumerate(hs) if i not in used and h == w), None)
            if hit is None:
                hit = next((i for i, h in enumerate(hs) if i not in used and w in h and
                            not (field == "date" and h != "date")), None)
            if hit is not None:
                out[field] = hit
                used.add(hit)
                break
    # a blank first heading next to a phone column is the name (the "nov sheet" layout)
    if "full_name" not in out and hs and BLANK.match(hs[0]) and "phone" in out:
        out["full_name"] = 0
    if "lead_type" not in out and rows:
        for i, h in enumerate(hs):
            vals = [str(r[i]).strip().lower() for r in rows[:200] if i < len(r) and str(r[i] or "").strip()]
            if i not in out.values() and BLANK.match(h) and vals and                     sum(v in ("hot", "warm", "cold") for v in vals) >= 0.8 * len(vals):
                out["lead_type"] = i
                break
    # payment dates / modes sit right after each payment column
    for field in ("registration", "first", "second", "third"):
        if field in out:
            i = out[field]
            for j in (i + 1, i + 2, i + 3):
                if j < len(hs) and hs[j].startswith("date") and f"{field}_date" not in out:
                    out[f"{field}_date"] = j
                if j < len(hs) and "mode" in hs[j] and f"{field}_mode" not in out:
                    out[f"{field}_mode"] = j
    return out


def kind_of(cols: dict) -> str:
    if "joining" in cols and any(k in cols for k in ("first", "registration")):
        return "fees"
    if "call_status" in cols or "lead_type" in cols or "overall" in cols:
        return "counselling"
    if "phone" in cols:
        return "contacts"
    return "skip"


def _cell(row, cols, field):
    i = cols.get(field)
    return (str(row[i]).strip() if i is not None and i < len(row) and row[i] is not None else "")


def _date(v: str, hour: int = 11) -> str | None:
    v = (v or "").strip()
    for fmt in ("%m/%d/%Y", "%d/%m/%Y", "%Y-%m-%d", "%d.%m.%Y", "%d-%m-%Y", "%m/%d/%y"):
        try:
            d = datetime.strptime(v.split(" ")[0], fmt)
            return to_iso(d.replace(hour=hour, tzinfo=IST))
        except ValueError:
            continue
    return None


def _source(notes: str, tab: str, filename: str) -> str:
    m = re.search(r"source:\s*([^|\n]+)", notes or "", re.I)
    raw = m.group(1) if m else f"Sheet · {tab}"
    raw = re.sub(r"\.(csv|xlsx)$", "", raw.strip(), flags=re.I).replace("_", " ")
    return re.sub(r"\s+", " ", raw)[:80]


def _stage(row, cols) -> tuple[str, str | None]:
    """The stage a counselling row is at, and the lost reason if any."""
    get = lambda f: _cell(row, cols, f).lower()  # noqa: E731
    overall, intent, visit, slot, call = get("overall"), get("intent"), get("visit"), get("slot"), get("call_status")
    if "enrol" in overall or "joined" in overall or "admitted" in overall:
        return "enrolled", None
    if slot in ("yes", "done", "paid"):
        return "slot_booked", None
    if "lost" in overall or visit == "drop" or "not intre" in intent or "not inter" in intent:
        return "lost", (_cell(row, cols, "reasons") or "Not interested")[:120]
    if "no need" in intent:
        return "lost", "No response after many calls"
    if visit in ("done", "visited", "completed"):
        return "visited", None
    if _cell(row, cols, "consultation"):
        return "visit_booked", None
    if "not connected" in call or "not answer" in call:
        return "attempting", None
    if call.startswith("connected"):
        return "counselling", None
    return "new", None


def plan(db, upload: dict, counsellor_id: int | None = None) -> list[dict]:
    """Per tab: what it is and what an import would do (nothing is written)."""
    users = {r["full_name"].split()[0].lower(): r["id"] for r in db.all("SELECT id, full_name FROM users WHERE "
                                                                         "is_active = 1")}
    out = []
    for tab in upload["tabs"]:
        cols = columns(tab["header"], tab["rows"])
        kind = kind_of(cols)
        phones, seen, dup_in_sheet, valid = set(), set(), 0, 0
        for row in tab["rows"]:
            ph, err = normalize_indian_mobile(_cell(row, cols, "phone"))
            if err or not ph:
                continue
            valid += 1
            if ph in seen:
                dup_in_sheet += 1
            seen.add(ph)
            phones.add(ph)
        existing = 0
        for ph in phones:
            if A.find_by_phone(db, ph):
                existing += 1
        owner = next((uid for first, uid in users.items() if first and first in tab["name"].lower()), None)
        out.append({"name": tab["name"], "kind": kind, "rows": len(tab["rows"]), "valid": valid,
                    "people": len(phones), "existing": existing, "new": len(phones) - existing,
                    "dups": dup_in_sheet, "owner_id": owner or counsellor_id,
                    "owner_from_tab": bool(owner), "columns": sorted(cols)})
    return out


def run(db, actor, upload: dict, tabs: list[str], counsellor_id: int | None) -> dict:
    """Import the chosen tabs. Returns counts."""
    A._need(db, actor, "crm.import")
    A.ensure_courses(db)
    report = {"created": 0, "merged": 0, "skipped": 0, "enrolled": 0, "payments": 0}
    info = {t["name"]: t for t in plan(db, upload, counsellor_id)}
    now = now_utc()
    with db:
        for tab in upload["tabs"]:
            if tab["name"] not in tabs:
                continue
            cols = columns(tab["header"], tab["rows"])
            kind = kind_of(cols)
            if kind == "skip":
                continue
            owner = info[tab["name"]]["owner_id"] or actor["id"]
            batch_id = None                                   # a fees tab makes its batch only when someone joined
            for row in tab["rows"]:
                ph, err = normalize_indian_mobile(_cell(row, cols, "phone"))
                if err or not ph:
                    report["skipped"] += 1
                    continue
                _one(db, actor, upload, tab, cols, kind, row, ph, owner, batch_id, now, report)
        from .. import audit
        audit.record(db, actor["id"], "academy.import", None, None, {"file": upload["filename"], "tabs": tabs,
                                                                      **report})
    return report


def _batch_for_tab(db, actor, tab_name: str) -> int | None:
    """'Male Hairdressing Oct 26th' → that batch (made once, starting 26 Oct)."""
    found = db.scalar("SELECT id FROM academy_batches WHERE LOWER(name) = ?", (tab_name.strip().lower(),))
    if found:
        return found
    course = A.course_for_text(db, tab_name) or db.scalar("SELECT id FROM academy_courses ORDER BY position LIMIT 1")
    start = None
    m = re.search(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s*(\d{1,2})", tab_name, re.I)
    if m:
        year = datetime.now(IST).year
        try:
            start = datetime.strptime(f"{m.group(2)} {m.group(1)[:3].title()} {year}", "%d %b %Y").date().isoformat()
        except ValueError:
            start = None
    now = now_iso()
    return db.insert("academy_batches", {"course_id": course, "name": tab_name.strip()[:120], "start_date": start,
                                         "status": "running" if start and start <= now[:10] else "upcoming",
                                         "created_at": now, "updated_at": now})


ORDER = {s: i for i, s in enumerate(A.FUNNEL)}


def _one(db, actor, upload, tab, cols, kind, row, ph, owner, batch_id, now, report):
    get = lambda f: _cell(row, cols, f)  # noqa: E731
    name = re.sub(r"^[~\s]+", "", get("full_name")) or "Academy lead"
    stage, lost = (_stage(row, cols) if kind == "counselling" else ("new", None))
    if kind == "fees":
        joined = bool(_date(get("joining"))) or any(A._money(get(f)) for f in ("registration", "first", "second",
                                                                               "third", "total_paid"))
        stage = "enrolled" if joined else "counselling"   # on the batch sheet but not joined yet → still to convince
    temp = get("lead_type").lower() or ("warm" if kind == "fees" and stage == "counselling" else "")
    follow = _date(get("follow_up"))
    open_ = stage in A.OPEN_STAGES
    # an old sheet's past (or missing) follow-up: the warm / hot ones in counselling come back today; cold and
    # unreached ones wait in "All learners" for a re-engage
    if open_ and (not follow or follow < to_iso(now)) and kind == "counselling":
        follow = (to_iso(datetime.now(IST).replace(hour=10, minute=0, second=0, microsecond=0))
                  if temp in ("hot", "warm") and stage in ("counselling", "visit_booked", "visited", "slot_booked")
                  else None)
    if kind == "fees" and stage == "counselling" and not follow:      # nearly joined — call them today
        follow = to_iso(datetime.now(IST).replace(hour=10, minute=0, second=0, microsecond=0))
    data = {"full_name": name, "phone": ph, "city": get("city"), "age": get("age"), "education": get("education"),
            "profile": get("profile"), "experience": get("experience"), "course_text": get("course"),
            "batch_text": "" if get("batch").lower() == "not sure" else get("batch"),
            "temperature": temp if temp in ("hot", "warm", "cold") else None,
            "decision_maker": {"self": "self", "parents": "parents", "parent": "parents", "others": "others",
                               "spouse": "spouse", "wife": "spouse", "husband": "spouse"}.get(get("decider").lower()),
            "stage": stage, "counsellor_id": owner, "source_detail": f"{upload['filename']} · {tab['name']}",
            "next_follow_up_at": follow if open_ else None, "created_at": _date(get("date"), 10) or None,
            "no_task": True}
    src = (re.sub(r"\s+", " ", get("source"))[:80] or
           _source(get("remarks") if kind == "contacts" else "", tab["name"], upload["filename"]))
    # the ad / form a lead came from usually names the course ("…Salon all rounder program.csv")
    data["course_id"] = (A.course_for_text(db, data["course_text"]) or A.course_for_text(db, src, generic=False)
                         or (A.course_for_text(db, tab["name"]) if kind == "fees" else None))
    existing = A.find_by_phone(db, ph)
    if existing:
        lid = existing["id"]
        upd = {k: v for k, v in data.items() if k in ("city", "age", "education", "profile", "experience",
                                                       "course_text", "batch_text", "temperature", "decision_maker")
               and v and not existing.get(k)}
        if existing["full_name"] in ("Academy lead", "Academy enquiry") and name != "Academy lead":
            upd["full_name"] = name[:120]                    # a name-less sheet row gets its name from another tab
        if data["course_id"] and not existing.get("course_id"):
            upd["course_id"] = data["course_id"]
        if ORDER.get(stage, -1) > ORDER.get(existing["stage"], -1) or (stage == "lost" and existing["stage"] in
                                                                        ("new", "attempting")):
            upd["stage"] = stage
            if stage == "lost":
                upd["lost_reason"] = lost
        if follow and open_ and not existing.get("next_follow_up_at"):
            upd["next_follow_up_at"] = follow
        if upd:
            upd["updated_at"] = now_iso()
            db.update("academy_leads", lid, upd)
        report["merged"] += 1
    else:
        lid, _created = A.create_lead(db, actor, data, source=src)
        if stage == "lost":
            db.update("academy_leads", lid, {"lost_reason": lost})
        report["created"] += 1
        if follow and open_ and follow <= to_iso(now + timedelta(days=14)):
            T.create_task(db, actor, title=f"Call {name}" + (f" ({data['course_text']})" if data["course_text"] else ""),
                          assignee_id=owner, due_at=follow, task_type="call", priority="normal",
                          entity_type=A.ENTITY, entity_id=lid)
    remarks = " · ".join(x for x in (get("remarks") if kind != "contacts" else "", get("reasons")) if x)
    if remarks:
        T.add_activity(db, actor["id"], A.ENTITY, lid, "note", f"From the sheet ({tab['name']}): {remarks[:2500]}")
    if kind == "fees" and stage == "enrolled":
        _fees(db, actor, lid, row, cols, batch_id or _batch_for_tab(db, actor, tab["name"]), get, report)


def _fees(db, actor, lid, row, cols, batch_id, get, report):
    lead = A.load(db, lid)
    eid = db.scalar("SELECT id FROM academy_enrolments WHERE lead_id = ? AND batch_id = ?", (lid, batch_id))
    if not eid and batch_id:
        joined = (_date(get("joining")) or now_iso())[:10]
        eid = db.insert("academy_enrolments", {"lead_id": lid, "batch_id": batch_id, "student_name": lead["full_name"],
                                               "nick_name": get("nick_name") or None, "joined_on": joined,
                                               "status": "active", "created_by": actor["id"], "created_at": now_iso(),
                                               "updated_at": now_iso()})
        db.update("academy_leads", lid, {"stage": "enrolled", "batch_id": batch_id, "next_follow_up_at": None})
        report["enrolled"] += 1
    for field, kind in (("registration", "registration"), ("first", "instalment"), ("second", "instalment"),
                        ("third", "instalment")):
        amt = A._money(get(field))
        if not amt:
            continue
        paid_on = (_date(get(f"{field}_date")) or now_iso())[:10]
        if db.scalar("SELECT id FROM academy_payments WHERE lead_id = ? AND amount = ? AND paid_on = ?",
                     (lid, amt, paid_on)):
            continue
        mode = get(f"{field}_mode").lower()
        mode = next((m for m, _ in A.MODES if m in mode), "other") if mode else "other"
        A._payment(db, actor, lid, eid, amt, paid_on, mode, kind, None, "From the batch sheet")
        report["payments"] += 1
