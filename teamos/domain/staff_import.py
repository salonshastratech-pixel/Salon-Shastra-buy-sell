"""Import the recruitment team's sheets into Staff — every layout the team uses:

* Calling sheets (the master "old data", each caller's tab — Sravani, Navnita, Nasreen …): Full_Name, Mobile Number,
  Calling POC, Calling Date, Call status, Remarks, Follow Up Date, Role, Home city, Current location, Required City,
  Work_Radius, Experience, Notice, Marital, Gender, Age, Relocation, languages, salon history, salaries, skills, food /
  stay, trainer interview and ratings, Approved For Deployment, deployment / assigned salon …
* Pipeline / prospect tabs: Name, Number, Required Location, Role, remarks by the team and the trainer.
* Onboarded candidates: who joined which salon, on what salary, registration amount and success fee.
* WhatsApp contact lists: Name, Phone Number, Source, Reached call, Experience, Specialization, location, Feedback.

A number already in Staff is never duplicated: empty details are filled, remarks go on the timeline and the stage
only moves forward. Old follow-up dates do not flood the call list. Each run is safe to repeat.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from ..timeutil import IST, now_iso, now_utc, to_iso
from . import staff as S
from . import tasks as T
from .common import normalize_indian_mobile

COLS = {
    "full_name": ["full_name", "full name", "candidate name", "name of the candidate", "name", "na", "real name"],
    "phone": ["mobile number", "contact number", "phone number", "number", "mobile", "phone"],
    "poc": ["calling poc", "exicutive name", "executive name", "executive"],
    "call_date": ["calling date", "dates", "date"],
    "call_status": ["call status", "reached call"],
    "remarks": ["exicutive remarks", "executive remarks", "remarks", "remark", "feedback"],
    "follow_up": ["follow up date", "follow up", "followup"],
    "role_text": ["role of the candidate", "roles", "role", "specialization", "required role"],
    "home_city": ["home city"],
    "current_location": ["current location", "location", "required location"],
    "preferred_city": ["required city", "preferred city"],
    "work_radius": ["work_radius", "work radius"],
    "experience_years": ["experience (years)", "experience"],
    "notice": ["notice period", "notice"],
    "marital": ["marital status", "marital"],
    "gender": ["gender"], "age": ["age"],
    "relocate": ["ready for relocation", "relocation yes/ no", "relocation"],
    "lang1": ["mother toungue", "mother tongue", "preferred language"],
    "lang2": ["language 2"], "lang3": ["language 3"],
    "salon_history": ["current and previous salon experience", "candidate history"],
    "salon_type": ["current_salon_type", "salon type"],
    "current_salary": ["current /previous salary", "current salary", "previous salary"],
    "expected_salary": ["expected salary"],
    "mani_pedi": ["pedicure/ manicure", "pedicure"],
    "men_services_ok": ["okay to do services for mens", "services for mens"],
    "skills_hair": ["professional skills (hair)", "service can do"],
    "skills_skin": ["professional skills (skin)"],
    "skills_soft": ["professional skills (soft skills)"],
    "food_needed": ["food required"], "stay_needed": ["accommodation needed"],
    "interview_scheduled": ["interview sceduled", "interview scheduled"],
    "trainer": ["trainer name"], "interview_date": ["interview date", "onboarding interview date"],
    "interview_status": ["interview status"],
    "knowledge": ["knowledge"], "skills": ["skills rating"], "attitude": ["attitude"], "level": ["skills level"],
    "drive_link": ["drive link"], "instagram": ["instagram link", "instagram"],
    "reliability": ["reliability_flag", "reliability"], "intent": ["intent_flag", "intent"],
    "approved": ["approved for deployment"], "trainer_remarks": ["trainer remarks"],
    "deployment": ["deployment status", "status"], "assigned_salon": ["assigned salon", "salon name (location)",
                                                                     "salon name"],
    "salon_poc": ["salon poc", "salon numer", "salon number"], "salon_location": ["salon location"],
    "selected_date": ["candidate selected date"], "joined_date": ["date of joining", "candidate reached date"],
    "kyc_status": ["kyc status"], "source": ["source"],
    "registration_fee": ["registraion amount", "registration amount"], "salary": ["salary"],
    "fee_received": ["success fee recived", "success fee received"],
    "fee_due": ["sucess fee about to recieved", "success fee about to receive"],
    "extra_remarks": ["remark by shaheen", "vikas sir remark", "sravani remark", "trainer remarks ", "anuroopa remark",
                      "referrals shared"],
}
BLANK = re.compile(r"^(column \d+)?$")


def _norm(h: str) -> str:
    return re.sub(r"\s+", " ", (h or "").replace("\n", " ").strip().lower())


def columns(header: list[str]) -> dict:
    hs = [_norm(h) for h in header]
    out, used = {}, set()
    for field, words in COLS.items():
        if field == "extra_remarks":
            continue
        for w in words:
            hit = next((i for i, h in enumerate(hs) if i not in used and h == w), None)
            if hit is None and len(w) > 4:
                hit = next((i for i, h in enumerate(hs) if i not in used and h.startswith(w)), None)
            if hit is None and len(w) > 5:          # "Salon location" is the salon's, not the candidate's
                hit = next((i for i, h in enumerate(hs) if i not in used and w in h and not (
                    field in ("current_location", "role_text") and "salon" in h)), None)
            if hit is not None:
                out[field] = hit
                used.add(hit)
                break
    out["extra_remarks"] = [i for i, h in enumerate(hs) if i not in used and h and not BLANK.match(h) and
                            any(w.strip() in h for w in COLS["extra_remarks"] + ["remark"])]
    return out


def kind_of(cols: dict) -> str:
    if "phone" not in cols:
        return "skip"
    # an onboarded sheet lists who joined which salon; calling sheets also have "Assigned Salon" columns, but they
    # have a call status and the joining is only real when the deployment status says so
    if "assigned_salon" in cols and "call_status" not in cols and (
            "joined_date" in cols or "fee_received" in cols or "registration_fee" in cols):
        return "onboarded"
    return "candidates"


def _cell(row, cols, field) -> str:
    i = cols.get(field)
    return str(row[i]).strip() if i is not None and i < len(row) and row[i] is not None else ""


def date_order(rows: list, cols: dict) -> str:
    """'dm' or 'md' for the tab's numeric dates (Indian sheets are mostly day-first; some are US-style)."""
    first_big = second_big = 0
    for f in ("call_date", "follow_up", "interview_date", "joined_date"):
        for r in rows[:400]:
            m = re.match(r"^\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", _cell(r, cols, f))
            if m:
                a, b = int(m.group(1)), int(m.group(2))
                first_big += a > 12
                second_big += b > 12
    return "md" if second_big > first_big else "dm"


def parse_date(v: str, order: str = "dm", hour: int = 11) -> str | None:
    v = (v or "").strip().replace("\n", " ")
    if not v:
        return None
    m = re.match(r"^\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", v)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y = y + 2000 if y < 100 else y
        d, mo = (a, b) if order == "dm" else (b, a)
        if mo > 12:
            d, mo = mo, d
        try:
            return to_iso(datetime(y, mo, d, hour, tzinfo=IST))
        except ValueError:
            return None
    for fmt in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d", "%b %d %Y", "%d-%b-%Y", "%d %b"):
        try:
            dt = datetime.strptime(re.sub(r"(\d)(st|nd|rd|th)", r"\1", v.split("/")[0].strip()), fmt)
            if dt.year == 1900:
                dt = dt.replace(year=datetime.now(IST).year)
            return to_iso(dt.replace(hour=hour, tzinfo=IST))
        except ValueError:
            continue
    return None


NOT_FIT = [("got job", "Got a job elsewhere"), ("got a job", "Got a job elsewhere"), ("already working", "Got a job "
           "elsewhere"), ("working now", "Got a job elsewhere"), ("joined other", "Got a job elsewhere"),
           ("not intrest", "Not interested now"), ("not interest", "Not interested now"), ("no need", "Not interested "
           "now"), ("dont want", "Not interested now"), ("don't want", "Not interested now"),
           ("high salary", "Salary expectation too high"), ("hight salary", "Salary expectation too high"),
           ("not valid", "Wrong number"), ("wrong number", "Wrong number"), ("invalid", "Wrong number"),
           ("not relocat", "Will not relocate"), ("rejected", "Failed trainer interview"),
           ("less knowledge", "Low skills"), ("no knowledge", "Low skills")]
LATER = ("after", "later", "next month", "15 days", "will travel", "will trvel", "call back", "callback", "festival")


def stage_of(row, cols) -> tuple[str, str | None]:
    get = lambda f: _cell(row, cols, f).lower()  # noqa: E731
    remarks = " ".join(get(f) for f in ("remarks", "trainer_remarks", "interview_status")) + " " + " ".join(
        str(row[i]).lower() for i in cols.get("extra_remarks", []) if i < len(row) and row[i])
    dep, salon = get("deployment"), get("assigned_salon")
    if salon and ("join" in dep or "placed" in dep or "deployed" in dep):
        return "placed", None
    if salon and ("select" in dep or "selected" in remarks):
        return "proposed", None
    if get("approved").startswith("y"):
        return "approved", None
    call = get("call_status")
    for word, reason in NOT_FIT:
        if word in remarks:
            if reason == "Got a job elsewhere" or reason == "Not interested now":
                if any(w in remarks for w in LATER):
                    return "on_hold", None
            return "not_fit", reason
    if get("interview_scheduled").startswith("y") or get("interview_date") or "interview" in get("interview_status"):
        return "interview", None
    if any(w in call for w in ("not connected", "not answer", "switch", "not reach", "busy", "not available", "no")) \
            and not call.startswith(("connected", "yes")):
        return "attempting", None
    if any(w in remarks for w in LATER):
        return "on_hold", None
    if call.startswith(("connected", "yes")) or get("role_text") or get("expected_salary") or remarks.strip():
        return "screening", None
    return "new", None


def plan(db, upload: dict, recruiter_id: int | None = None) -> list[dict]:
    users = {r["full_name"].split()[0].lower(): r["id"] for r in db.all("SELECT id, full_name FROM users WHERE "
                                                                         "is_active = 1")}
    existing = {r["phone_normalized"] for r in db.all("SELECT phone_normalized FROM staff_candidates")}
    out = []
    for tab in upload["tabs"]:
        cols = columns(tab["header"])
        kind = kind_of(cols)
        phones, dups = set(), 0
        for row in tab["rows"]:
            ph, err = normalize_indian_mobile(_cell(row, cols, "phone"))
            if err or not ph:
                continue
            dups += ph in phones
            phones.add(ph)
        owner = next((uid for first, uid in users.items() if first and len(first) > 2 and first in tab["name"].lower()),
                     None)
        out.append({"name": tab["name"], "kind": kind, "rows": len(tab["rows"]), "people": len(phones),
                    "existing": len(phones & existing), "new": len(phones - existing), "dups": dups,
                    "owner_id": owner or recruiter_id, "owner_from_tab": bool(owner), "poc_col": "poc" in cols})
    return out


def run(db, actor, upload: dict, tabs: list[str], recruiter_id: int | None) -> dict:
    S._need(db, actor, "crm.import")
    report = {"created": 0, "merged": 0, "skipped": 0, "placed": 0, "tasks": 0}
    info = {t["name"]: t for t in plan(db, upload, recruiter_id)}
    users = {r["full_name"].split()[0].lower(): r["id"] for r in db.all("SELECT id, full_name FROM users WHERE "
                                                                         "is_active = 1")}
    now = now_utc()
    # onboarded tabs last, so the candidate is there first
    order = sorted([t for t in upload["tabs"] if t["name"] in tabs],
                   key=lambda t: kind_of(columns(t["header"])) == "onboarded")
    for tab in order:
        cols = columns(tab["header"])
        kind = kind_of(cols)
        if kind == "skip":
            continue
        owner = info[tab["name"]]["owner_id"] or actor["id"]
        dorder = date_order(tab["rows"], cols)
        with db:
            for row in tab["rows"]:
                ph, err = normalize_indian_mobile(_cell(row, cols, "phone"))
                if err or not ph:
                    report["skipped"] += 1
                    continue
                poc = _cell(row, cols, "poc").split()[0].lower() if _cell(row, cols, "poc") else ""
                who = users.get(poc) if poc else None
                _one(db, actor, upload, tab, cols, kind, row, ph, who or owner, dorder, now, report)
    from .. import audit
    with db:
        audit.record(db, actor["id"], "staff.import", None, None, {"file": upload["filename"], "tabs": tabs, **report})
    return report


ORDER = {s: i for i, s in enumerate(S.FUNNEL)}


def _one(db, actor, upload, tab, cols, kind, row, ph, owner, dorder, now, report):
    get = lambda f: _cell(row, cols, f)  # noqa: E731
    name = re.sub(r"^[~\s]+", "", get("full_name"))
    if not name or name.lower() in ("na", "--", "-"):
        name = ""
    stage, reason = ("placed", None) if kind == "onboarded" else stage_of(row, cols)
    follow = parse_date(get("follow_up"), dorder)
    open_ = stage in S.OPEN_STAGES
    if open_ and (not follow or follow < to_iso(now)):
        # old follow-ups do not flood today's list: only people ready to place come back today
        follow = to_iso(datetime.now(IST).replace(hour=10, minute=0, second=0, microsecond=0)) \
            if stage in ("approved", "interview", "proposed") else None
    langs = ", ".join(x for x in (get("lang1"), get("lang2"), get("lang3")) if x and x.lower() not in ("-", "na"))
    data = {"full_name": name, "phone": ph, "role_text": get("role_text"), "home_city": get("home_city"),
            "current_location": get("current_location") or get("salon_location"),
            "preferred_city": get("preferred_city"), "work_radius": get("work_radius"),
            "experience_years": get("experience_years"), "notice": get("notice"), "marital": get("marital"),
            "gender": get("gender"), "age": get("age")[:3], "relocate": get("relocate"), "languages": langs,
            "salon_history": get("salon_history"), "salon_type": get("salon_type"),
            "current_salary": get("current_salary"), "expected_salary": get("expected_salary"),
            "mani_pedi": get("mani_pedi"), "men_services_ok": get("men_services_ok"),
            "skills_hair": get("skills_hair"), "skills_skin": get("skills_skin"), "skills_soft": get("skills_soft"),
            "food_needed": get("food_needed"), "stay_needed": get("stay_needed"), "trainer": get("trainer"),
            "knowledge": get("knowledge"), "skills": get("skills"), "attitude": get("attitude"),
            "level": get("level").upper()[:3] if re.match(r"^l\d", get("level").lower()) else "",
            "reliability": get("reliability"), "intent": get("intent"), "trainer_remarks": get("trainer_remarks"),
            "drive_link": get("drive_link") if get("drive_link").startswith("http") else "",
            "instagram": get("instagram") if "insta" in get("instagram").lower() else "",
            "kyc_status": get("kyc_status")}
    if kind == "onboarded" and not data["current_location"]:
        data["current_location"] = re.sub(r".*\((.*)\).*", r"\1", get("assigned_salon")) if "(" in get(
            "assigned_salon") else ""
    clean = S.clean(data)
    approved = 1 if get("approved").lower().startswith("y") or stage in ("approved", "proposed", "placed") and \
        get("approved") else 0
    interview = parse_date(get("interview_date"), dorder)
    src = get("source") or f"Sheet · {tab['name'].strip()}"
    existing = S.find_by_phone(db, ph)
    if existing:
        cid = existing["id"]
        upd = {k: v for k, v in clean.items() if v not in (None, "") and existing.get(k) in (None, "")}
        if name and existing["full_name"] in ("Job seeker", "WhatsApp job seeker"):
            upd["full_name"] = name[:120]
        if ORDER.get(stage, -1) > ORDER.get(existing["stage"], -1) or (
                stage in ("not_fit", "on_hold") and existing["stage"] in ("new", "attempting")):
            upd["stage"] = stage
            if stage == "not_fit":
                upd["lost_reason"] = reason
        if approved and not existing["approved"]:
            upd["approved"] = 1
        if interview and not existing.get("interview_at"):
            upd["interview_at"] = interview
        if follow and open_ and not existing.get("next_follow_up_at"):
            upd["next_follow_up_at"] = follow
        if upd:
            upd["updated_at"] = now_iso()
            db.update("staff_candidates", cid, upd)
        report["merged"] += 1
    else:
        created_at = parse_date(get("call_date"), dorder, 10)
        cid, _ = S.create_candidate(db, actor, {**data, "full_name": name or "Job seeker", "stage": stage,
                                                "approved": approved, "recruiter_id": owner,
                                                "next_follow_up_at": follow if open_ else None,
                                                "lost_reason": reason, "created_at": created_at, "no_task": True,
                                                "source_detail": f"Imported: {upload['filename']} · {tab['name']}"},
                                    source=src[:80])
        if interview:
            db.update("staff_candidates", cid, {"interview_at": interview})
        report["created"] += 1
        if follow and open_ and follow <= to_iso(now + timedelta(days=14)):
            T.create_task(db, actor, title=f"Call {name or 'job seeker'}"
                          + (f" ({S.ROLE_LABELS.get(clean.get('role') or '', '')})" if clean.get("role") else ""),
                          assignee_id=owner, due_at=follow, task_type="call", priority="normal",
                          entity_type=S.ENTITY, entity_id=cid)
            report["tasks"] += 1
    notes = [x for x in (get("remarks"), get("trainer_remarks") if not existing else "") if x]
    notes += [f"{_norm(tab['header'][i]).title()}: {str(row[i]).strip()}" for i in cols.get("extra_remarks", [])
              if i < len(row) and str(row[i] or "").strip()]
    if notes:
        body = f"From the sheet ({tab['name'].strip()}): " + " · ".join(notes)
        if not db.scalar("SELECT id FROM activities WHERE entity_type = ? AND entity_id = ? AND body = ?",
                         (S.ENTITY, cid, body[:2500])):
            T.add_activity(db, actor["id"], S.ENTITY, cid, "note", body[:2500])
    if kind == "onboarded" or (stage == "placed" and get("assigned_salon") and get("deployment")):
        _placement(db, actor, cid, row, cols, dorder, report)


def _placement(db, actor, cid, row, cols, dorder, report):
    get = lambda f: _cell(row, cols, f)  # noqa: E731
    salon = get("assigned_salon") or "Salon (from the sheet)"
    if db.scalar("SELECT id FROM staff_placements WHERE candidate_id = ? AND LOWER(salon_name) = LOWER(?)",
                 (cid, salon[:120])):
        return
    status_txt = (get("deployment") or "joined").lower()
    status = "joined" if "join" in status_txt or "placed" in status_txt else "left" if "left" in status_txt else \
        "selected" if "select" in status_txt else "rejected" if "reject" in status_txt else "joined"

    def fee(v):
        return sum(int(x) for x in re.findall(r"\d+", (v or "").replace(",", ""))) or None
    joined = parse_date(get("joined_date"), dorder)
    now = now_iso()
    db.insert("staff_placements", {"candidate_id": cid, "salon_name": salon[:120], "status": status,
                                   "joined_on": joined[:10] if joined and status in ("joined", "left") else None,
                                   "selected_on": (parse_date(get("selected_date"), dorder) or "")[:10] or None,
                                   "salary": S.money(get("salary")), "registration_fee": fee(get("registration_fee")),
                                   "success_fee": (fee(get("fee_received")) or 0) + (fee(get("fee_due")) or 0) or None,
                                   "fee_received": fee(get("fee_received")) or 0,
                                   "notes": ("Salon contact: " + get("salon_poc")) if get("salon_poc") else None,
                                   "created_by": actor["id"], "created_at": now, "updated_at": now})
    if status == "joined":
        db.update("staff_candidates", cid, {"stage": "placed", "next_follow_up_at": None, "updated_at": now})
    report["placed"] += 1
