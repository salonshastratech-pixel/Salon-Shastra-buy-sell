"""Staff — Salon Shastra's recruitment desk for salon staff (the old "Jobs" inquiries, now a module of its own).

How it works (a placement agency's model)
* Candidates come from ads, WhatsApp, referrals and the team's calling sheets. Each one moves
  New → Trying to reach → Screened (details taken on the call) → Trainer interview → Ready to place (approved by the
  trainer, with knowledge / skills / attitude ratings and a level) → Sent to a salon → Placed (joined), or Later /
  Not suitable (with the reason).
* Openings are what salons need: role, how many, area, salary range, food / stay. They come from salon owners we work
  with, investors opening salons, and partner salons — linked to the owner's / investor's record when there is one.
* Matching puts the nearest suitable people first: same role, distance between areas (geo.py, no paid map service),
  salary within the range, gender and experience; ready-to-place candidates before the rest.
* Placements track proposed → interview → selected → joined (or rejected / left), the salary, the candidate's
  registration fee and the salon's success fee, received or due.
* The recruiter's call queue says who to call now and why, and what to ask; one screen logs the call with the right
  WhatsApp from the recruiter's own number. Everything lands on the candidate's timeline and on My Day as tasks.

Imports from the team's sheets are in staff_import.py.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from .. import audit
from ..permissions import user_can
from ..timeutil import IST, fmt_ist, now_iso, now_utc, to_iso
from . import geo
from . import tasks as T
from .common import format_inr, normalize_indian_mobile
from .errors import PermissionDenied, ValidationError

ENTITY = "staff_candidate"
OPENING = "staff_opening"
STAGES = [("new", "New"), ("attempting", "Trying to reach"), ("screening", "Screened"),
          ("interview", "Trainer interview"), ("approved", "Ready to place"), ("proposed", "Sent to a salon"),
          ("placed", "Placed"), ("on_hold", "Later / not now"), ("not_fit", "Not suitable / not interested")]
STAGE_LABELS = dict(STAGES)
OPEN_STAGES = ("new", "attempting", "screening", "interview", "approved", "proposed", "on_hold")
FUNNEL = ["new", "attempting", "screening", "interview", "approved", "proposed", "placed"]
OUTCOMES = [("connected", "Connected"), ("no_answer", "Not answering"), ("busy", "Busy / call back"),
            ("switched_off", "Switched off / not reachable"), ("wrong_number", "Wrong number")]
NOT_CONNECTED = {"no_answer", "busy", "switched_off"}
ROLES = [("male_hair", "Male hairdresser"), ("female_hair", "Female hairdresser"), ("unisex_hair", "Unisex stylist"),
         ("allrounder", "Salon all-rounder"), ("beautician", "Beautician"), ("skin", "Skin / facial expert"),
         ("makeup", "Makeup artist"), ("nails", "Nail artist"), ("spa", "Spa / massage therapist"),
         ("manager", "Salon manager"), ("reception", "Receptionist / front desk"), ("helper", "Helper / trainee"),
         ("other", "Other")]
ROLE_LABELS = dict(ROLES)
ROLE_WORDS = [("all round", "allrounder"), ("allround", "allrounder"), ("all-round", "allrounder"),
              ("unisex", "unisex_hair"), ("u.d", "unisex_hair"), ("ud", "unisex_hair"),
              ("female hair", "female_hair"), ("women", "female_hair"), ("ladies", "female_hair"),
              ("fh", "female_hair"), ("f.h", "female_hair"),
              ("male hair", "male_hair"), ("barber", "male_hair"), ("gents", "male_hair"), ("mh", "male_hair"),
              ("m.h", "male_hair"), ("nail", "nails"), ("makeup", "makeup"), ("make up", "makeup"),
              ("mua", "makeup"), ("spa", "spa"), ("massage", "spa"), ("therap", "spa"),
              ("facial", "skin"), ("skin", "skin"), ("beaut", "beautician"), ("manager", "manager"),
              ("reception", "reception"), ("front desk", "reception"), ("helper", "helper"),
              ("trainee", "helper"), ("fresher", "helper"), ("stylist", "unisex_hair"), ("hair", "male_hair")]
# roles that can do each other's job when the exact role is short (opening role → also these)
CAN_ALSO = {"male_hair": ["unisex_hair", "allrounder"], "female_hair": ["unisex_hair", "allrounder"],
            "unisex_hair": ["allrounder"], "beautician": ["allrounder", "skin"], "skin": ["beautician", "allrounder"]}
TEMPS = [("hot", "Hot"), ("warm", "Warm"), ("cold", "Cold")]
NOT_FIT_REASONS = ["Not interested now", "Got a job elsewhere", "Salary expectation too high", "Low skills",
                   "Will not relocate", "Too far", "Not reachable after many calls", "Wrong number",
                   "Failed trainer interview", "Other"]
PLACEMENT_STATUSES = [("proposed", "Profile sent"), ("interview", "Salon interview"), ("selected", "Selected"),
                      ("joined", "Joined"), ("left", "Left"), ("rejected", "Rejected"), ("withdrawn", "Withdrawn")]
PLACEMENT_LABELS = dict(PLACEMENT_STATUSES)
OPENING_STATUSES = [("open", "Open"), ("on_hold", "On hold"), ("filled", "Filled"), ("cancelled", "Cancelled")]
LEVELS = ["L1", "L2", "L3", "L4", "L5"]
GOALS = {"new": "Connect, say why you're calling (salon jobs near them) and check they are looking for work.",
         "attempting": "Get them on the phone — if no answer, WhatsApp goes automatically; try another time of day.",
         "screening": "Fill the gaps: role, experience, current and expected salary, where they can work, notice.",
         "interview": "Fix the trainer interview time and make sure they attend (video / in person).",
         "approved": "Offer the best-matching openings below and send their profile to the salon.",
         "proposed": "Follow up on the salon interview and joining date; keep the candidate warm.",
         "on_hold": "Check if they are ready to move now; share new openings near them.",
         "placed": "After-joining check: settled in? salary on time? Ask for referrals.", "not_fit": "—"}


def _need(db, actor, cap):
    if not actor or not user_can(db, actor, cap):
        raise PermissionDenied(cap)


def _int(v):
    try:
        return int(float(str(v).strip())) if str(v or "").strip() else None
    except ValueError:
        return None


def money(v) -> int | None:
    """'25,000' / '25k' / '25000+' / '2.5 lakh' → rupees; ranges take the first number."""
    s = str(v or "").lower().replace(",", "").strip()
    if not s:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*(k|thousand|l|lakh|lac)?", s)
    if not m:
        return None
    n = float(m.group(1))
    unit = m.group(2)
    if unit in ("k", "thousand"):
        n *= 1000
    elif unit in ("l", "lakh", "lac"):
        n *= 100000
    elif n < 200:                                   # "25" in a salary column means 25k
        n *= 1000
    return int(n) if 1000 <= n <= 1000000 else None


def years(v) -> float | None:
    s = str(v or "").lower()
    m = re.search(r"(\d+(?:\.\d+)?)", s)
    if not m:
        return 0.0 if any(w in s for w in ("fresher", "no exp", "nil")) else None
    n = float(m.group(1))
    if "month" in s or "mth" in s:
        n = round(n / 12, 1)
    return n if n < 60 else None


def yes_no(v) -> int | None:
    s = str(v or "").strip().lower()
    if s.startswith(("y", "ok", "ready")):
        return 1
    if s.startswith(("n",)):
        return 0
    return None


def role_for_text(text: str | None) -> str | None:
    t = f" {(text or '').strip().lower()} "
    if not t.strip() or t.strip() in ("-", "na", "any"):
        return None
    for k, label in ROLES:
        if t.strip() == label.lower() or t.strip() == k:
            return k
    for word, key in ROLE_WORDS:
        if (len(word) <= 3 and re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", t)) or \
                (len(word) > 3 and word in t):
            return key
    return "other"


def place_of(text: str | None) -> tuple[str | None, str | None]:
    """'Tarnaka', 'near balaguda', 'Delhi Kajori', 'hyd' → (area we know or None, city or None)."""
    s = (text or "").strip()
    if not s:
        return None, None
    key = geo._key(s)
    if key and (geo.CITY_OF.get(key, "").lower() == key or key in ("bangalore", "bengaluru", "vizag", "cochin",
                                                                    "mysore", "trivandrum", "calicut")):
        return None, geo.CITY_OF.get(key) or key.title()      # a whole city, not an area in it
    if key:
        title = dict((n.lower(), n) for n in geo.known_area_names()).get(key, key.title())
        return title, geo.CITY_OF.get(key)
    low = s.lower()
    norm = re.sub(r"[^a-z]", "", low)
    STATES = {"up": "Uttar Pradesh", "uttarpradesh": "Uttar Pradesh", "mp": "Madhya Pradesh", "ap": "Andhra Pradesh",
              "andhrapradesh": "Andhra Pradesh", "ts": "Telangana", "telangana": "Telangana", "wb": "West Bengal",
              "westbengal": "West Bengal", "tn": "Tamil Nadu", "tamilnadu": "Tamil Nadu", "kerala": "Kerala",
              "kerla": "Kerala", "punjab": "Punjab", "bihar": "Bihar", "br": "Bihar", "odisha": "Odisha",
              "orissa": "Odisha", "odisa": "Odisha", "assam": "Assam", "rajasthan": "Rajasthan", "jk": "Jammu & Kashmir",
              "maharashtra": "Maharashtra", "karnataka": "Karnataka", "gujarat": "Gujarat", "haryana": "Haryana",
              "jharkhand": "Jharkhand", "hariyana": "Haryana", "uk": "Uttarakhand", "uttarakhand": "Uttarakhand", "nepal": "Nepal"}
    if norm in STATES:
        return None, STATES[norm]
    for word, city in (("hyd", "Hyderabad"), ("secunderabad", "Hyderabad"), ("bangalore", "Bengaluru"),
                       ("banglore", "Bengaluru"), ("banglor", "Bengaluru"), ("bengalore", "Bengaluru"),
                       ("mumbai", "Mumbai"), ("bombay", "Mumbai"), ("chenai", "Chennai"),
                       ("bengaluru", "Bengaluru"), ("blr", "Bengaluru"), ("chennai", "Chennai"),
                       ("delhi", "Delhi"), ("mumbai", "Mumbai"), ("pune", "Pune"), ("kolkata", "Kolkata"),
                       ("vizag", "Visakhapatnam"), ("vijayawada", "Vijayawada"), ("kochi", "Kochi"),
                       ("coimbatore", "Coimbatore"), ("noida", "Delhi"), ("gurgaon", "Delhi")):
        if word in low:
            return None, city
    # a town we have no map point for ("Patna", "Lucknow"): keep its name so the team can filter by it
    words = re.findall(r"[A-Za-z]+", s)
    if 1 <= len(words) <= 2 and len(s) <= 25 and low not in ("any", "na", "nil", "no", "yes", "anywhere"):
        return None, " ".join(words).title()
    return None, None


def find_by_phone(db, phone: str | None) -> dict | None:
    if not phone:
        return None
    return db.one("SELECT * FROM staff_candidates WHERE phone_normalized = ? OR alt_phone = ? ORDER BY id LIMIT 1",
                  (phone, phone))


FIELDS_TEXT = ("gender", "age", "marital", "home_city", "current_location", "preferred_city", "work_radius", "notice",
               "languages", "salon_history", "salon_type", "skills_hair", "skills_skin", "skills_soft", "level",
               "trainer", "reliability", "intent", "trainer_remarks", "drive_link", "instagram", "kyc_status")


def clean(data: dict) -> dict:
    """Form / sheet values → candidate columns (only what is given)."""
    out = {}
    for k in FIELDS_TEXT:
        v = str(data.get(k) or "").strip()
        if v:
            out[k] = v[:300] if k in ("salon_history", "trainer_remarks", "skills_hair", "skills_skin",
                                      "skills_soft") else v[:120]
    if "gender" in out:
        g = out["gender"].lower()
        out["gender"] = "female" if g.startswith(("f", "w")) else "male" if g.startswith("m") else out["gender"][:20]
    if data.get("role_text") or data.get("role"):
        rt = str(data.get("role_text") or "").strip()
        out["role"] = data.get("role") if data.get("role") in ROLE_LABELS else role_for_text(rt)
        if rt:
            out["role_text"] = rt[:80]
    for k in ("experience_years",):
        if str(data.get(k) or "").strip():
            y = years(data[k])
            if y is not None:
                out[k] = y
    for k in ("current_salary", "expected_salary"):
        m = money(data.get(k))
        if m:
            out[k] = m
    for k in ("relocate", "mani_pedi", "men_services_ok", "food_needed", "stay_needed"):
        if str(data.get(k) or "").strip():
            yn = yes_no(data[k]) if not isinstance(data[k], int) else data[k]
            if yn is not None:
                out[k] = yn
    for k in ("knowledge", "skills", "attitude"):
        n = _int(data.get(k))
        if n and 1 <= n <= 5:
            out[k] = n
    if out.get("current_location") or data.get("area"):
        area, city = place_of(data.get("area") or out.get("current_location"))
        if area:
            out["area"] = area
        if city:
            out["city"] = city
    if not out.get("city") and out.get("home_city") is None and data.get("city"):
        out["city"] = str(data["city"]).strip()[:60]
    return out


def create_candidate(db, actor, data: dict, *, source: str | None = None) -> tuple[int, bool]:
    """(candidate id, created?) — a number already in Staff is never duplicated."""
    phone, err = normalize_indian_mobile(str(data.get("phone") or ""))
    if err or not phone:
        raise ValidationError({"phone": "Enter a valid 10-digit mobile number."})
    existing = find_by_phone(db, phone)
    if existing:
        return existing["id"], False
    now = now_iso()
    recruiter = _int(data.get("recruiter_id")) or (actor["id"] if actor else None)
    row = {"full_name": (data.get("full_name") or "").strip()[:120] or "Job seeker", "phone_normalized": phone,
           **clean(data),
           "temperature": data.get("temperature") if data.get("temperature") in dict(TEMPS) else "warm",
           "stage": data.get("stage") if data.get("stage") in STAGE_LABELS else "new",
           "approved": 1 if data.get("approved") in (1, "1", True) else 0,
           "recruiter_id": recruiter, "source": (source or data.get("source") or "manual")[:80],
           "source_detail": (data.get("source_detail") or "").strip()[:200] or None,
           "next_follow_up_at": data.get("next_follow_up_at"), "lost_reason": data.get("lost_reason"),
           "created_by": actor["id"] if actor else None, "created_at": data.get("created_at") or now, "updated_at": now}
    cid = db.insert("staff_candidates", row)
    db.update("staff_candidates", cid, {"ref_code": f"ST-{cid:05d}"})
    T.add_activity(db, actor["id"] if actor else None, ENTITY, cid, "system", f"Candidate added ({row['source']})")
    if row["stage"] in OPEN_STAGES and recruiter and not data.get("no_task"):
        T.create_task(db, actor or {"id": recruiter}, title=f"Call {row['full_name']} — new job seeker",
                      assignee_id=recruiter, due_at=row["next_follow_up_at"] or T.first_contact_due(30),
                      task_type="call", priority="high", entity_type=ENTITY, entity_id=cid)
    return cid, True


def pick_recruiter(db) -> int | None:
    """The active recruiter (anyone already handling candidates) with the fewest open candidates; else round robin."""
    row = db.one("SELECT u.id FROM users u JOIN staff_candidates s ON s.recruiter_id = u.id WHERE u.is_active = 1 "
                 "AND u.role <> 'super_admin' GROUP BY u.id ORDER BY SUM(CASE WHEN s.stage IN ("
                 + ",".join("?" * len(OPEN_STAGES)) + ") THEN 1 ELSE 0 END), u.id LIMIT 1", tuple(OPEN_STAGES))
    if row:
        return row["id"]
    from .progress import round_robin
    return round_robin(db, "seller") or db.scalar("SELECT id FROM users WHERE role = 'super_admin' AND is_active = 1 "
                                                  "ORDER BY id LIMIT 1")


def from_whatsapp(db, conv: dict, profile_name: str | None, from_ad: str | None = None) -> int | None:
    """Someone picked 'Job in a salon' on WhatsApp or came from a hiring ad: a candidate (once), first call in 15 min."""
    existing = find_by_phone(db, conv["phone"])
    if existing:
        return existing["id"]
    from . import routing
    who = routing.owner_for(db, "job") or pick_recruiter(db)
    cid, _created = create_candidate(db, None, {
        "full_name": (profile_name or "").strip()[:80] or "WhatsApp job seeker", "phone": conv["phone"],
        "recruiter_id": who, "role_text": from_ad or "", "temperature": "warm",
        "source_detail": ("Click-to-WhatsApp ad: " + from_ad) if from_ad else "Chose “Job in a salon” on WhatsApp",
        "next_follow_up_at": T.first_contact_due(15)}, source="meta_ad" if from_ad else "whatsapp")
    if from_ad and db.scalar("SELECT role FROM staff_candidates WHERE id = ?", (cid,)) == "other":
        db.update("staff_candidates", cid, {"role": None})
    if conv.get("id") and who:
        db.execute("UPDATE conversations SET assigned_to = COALESCE(assigned_to, ?) WHERE id = ?", (who, conv["id"]))
    if who:
        from .team_alerts import new_lead
        new_lead(db, who, profile_name or conv["phone"], "looking for a salon job", "WhatsApp",
                 f"/staff/candidates/{cid}")
    return cid


def new_candidate(db, actor, data) -> int:
    _need(db, actor, "crm.create")
    with db:
        cid, created = create_candidate(db, actor, data, source=data.get("source") or "manual")
        if not created:
            raise ValidationError({"phone": "This number is already in Staff ("
                                            + db.scalar("SELECT ref_code FROM staff_candidates WHERE id = ?", (cid,))
                                            + ")."})
        audit.record(db, actor["id"], "staff.candidate_created", ENTITY, cid, {})
    return cid


def load(db, cid: int) -> dict | None:
    r = db.one("SELECT s.*, u.full_name AS recruiter_name FROM staff_candidates s LEFT JOIN users u ON "
               "u.id = s.recruiter_id WHERE s.id = ?", (cid,))
    if r:
        r["stage_label"] = STAGE_LABELS.get(r["stage"], r["stage"])
        r["role_label"] = ROLE_LABELS.get(r["role"] or "", r.get("role_text") or "—")
    return r


def update_profile(db, actor, cand: dict, f) -> list[str]:
    """Edit the candidate's details (the trainer's ratings too). Returns the changed field names."""
    _need(db, actor, "crm.log_activity")
    data = clean(f)
    for k in ("full_name",):
        if (f.get(k) or "").strip():
            data[k] = f[k].strip()[:120]
    if "approved" in f:
        data["approved"] = 1 if f.get("approved") in ("1", "on", "yes") else 0
    if (f.get("interview_at") or "").strip():
        from ..timeutil import parse_local_input
        data["interview_at"] = parse_local_input(f["interview_at"])
    changed = [k for k, v in data.items() if v != cand.get(k)]
    if not changed:
        return []
    upd = {k: data[k] for k in changed}
    if upd.get("approved") and cand["stage"] in ("new", "attempting", "screening", "interview", "on_hold"):
        upd["stage"] = "approved"
    upd["updated_at"] = now_iso()
    with db:
        db.update("staff_candidates", cand["id"], upd)
        T.add_activity(db, actor["id"], ENTITY, cand["id"], "data_update",
                       "Updated: " + ", ".join(k.replace("_", " ") for k in changed if k != "updated_at"))
        if upd.get("stage") == "approved":
            T.add_activity(db, actor["id"], ENTITY, cand["id"], "stage_change",
                           f"{STAGE_LABELS.get(cand['stage'])} → Ready to place (approved by the trainer)")
        audit.record(db, actor["id"], "staff.profile", ENTITY, cand["id"], {"fields": changed})
    return changed


def search(db, args) -> list[dict]:
    w, p = ["1 = 1"], []
    st = args.get("stage")
    if st in STAGE_LABELS:
        w.append("s.stage = ?")
        p.append(st)
    elif st != "all":
        w.append("s.stage IN (" + ",".join("?" * len(OPEN_STAGES)) + ")")
        p += list(OPEN_STAGES)
    if args.get("role") in ROLE_LABELS:
        w.append("s.role = ?")
        p.append(args["role"])
    if str(args.get("recruiter_id") or "").isdigit():
        w.append("s.recruiter_id = ?")
        p.append(int(args["recruiter_id"]))
    if (args.get("city") or "").strip():
        w.append("LOWER(COALESCE(s.city, '')) = LOWER(?)")
        p.append(args["city"].strip())
    if args.get("gender") in ("male", "female"):
        w.append("s.gender = ?")
        p.append(args["gender"])
    if args.get("approved") == "1":
        w.append("s.approved = 1")
    if (args.get("source") or "").strip():
        w.append("s.source = ?")
        p.append(args["source"].strip())
    q = (args.get("q") or "").strip()
    if q:
        like = f"%{q.lower()}%"
        w.append("(LOWER(s.full_name) LIKE ? OR s.phone_normalized LIKE ? OR LOWER(COALESCE(s.current_location, '')) "
                 "LIKE ? OR LOWER(COALESCE(s.area, '')) LIKE ? OR s.ref_code LIKE ? OR LOWER(COALESCE(s.role_text, "
                 "'')) LIKE ?)")
        p += [like, f"%{re.sub(r'[^0-9]', '', q) or q}%", like, like, f"%{q.upper()}%", like]
    rows = db.all("SELECT s.*, u.full_name AS recruiter_name FROM staff_candidates s LEFT JOIN users u ON "
                  "u.id = s.recruiter_id WHERE " + " AND ".join(w) + " ORDER BY s.approved DESC, CASE WHEN "
                  "s.next_follow_up_at IS NULL THEN 1 ELSE 0 END, s.next_follow_up_at, s.id DESC LIMIT 1000", p)
    near = (args.get("near") or "").strip()
    km = float(args.get("km") or 10) if str(args.get("km") or "").replace(".", "").isdigit() else 10
    for r in rows:
        r["role_label"] = ROLE_LABELS.get(r["role"] or "", r.get("role_text") or "—")
        r["km"] = geo.distance_km(near, r["area"]) if near and r["area"] else None
    if near:
        rows = [r for r in rows if r["km"] is not None and r["km"] <= km]
        rows.sort(key=lambda r: r["km"])
    return rows[:500]


def sources(db) -> list[str]:
    return [r["source"] for r in db.all("SELECT DISTINCT source FROM staff_candidates WHERE source IS NOT NULL "
                                        "ORDER BY source")]


def cities(db) -> list[str]:
    return [r["city"] for r in db.all("SELECT city, COUNT(*) AS n FROM staff_candidates WHERE city IS NOT NULL GROUP BY "
                                      "city ORDER BY n DESC LIMIT 20")]


def assign(db, actor, ids: list[int], recruiter_id: int) -> int:
    _need(db, actor, "crm.assign")
    who = db.one("SELECT id, full_name FROM users WHERE id = ? AND is_active = 1", (recruiter_id,))
    if not who:
        raise ValidationError({"recruiter_id": "Choose an active team member."})
    n = 0
    with db:
        for cid in ids:
            if db.scalar("SELECT recruiter_id FROM staff_candidates WHERE id = ?", (cid,)) == recruiter_id:
                continue
            db.update("staff_candidates", cid, {"recruiter_id": recruiter_id, "updated_at": now_iso()})
            db.execute("UPDATE tasks SET assignee_id = ?, updated_at = ? WHERE entity_type = ? AND entity_id = ? AND "
                       "status = 'open'", (recruiter_id, now_iso(), ENTITY, cid))
            T.add_activity(db, actor["id"], ENTITY, cid, "assignment", f"Recruiter: {who['full_name']}")
            n += 1
        audit.record(db, actor["id"], "staff.assigned", None, None, {"to": recruiter_id, "count": n})
    return n


# -- what to ask -----------------------------------------------------------------------------------------------
def script(db, cand: dict, me: dict | None) -> dict:
    first = (cand["full_name"] or "").split()[0] if cand.get("full_name") else "there"
    role = ROLE_LABELS.get(cand.get("role") or "", "salon")
    opener = (f"Namaste {first}, I'm {(me or {}).get('full_name', 'calling').split()[0]} from Salon Shastra. "
              f"We place {role.lower()} staff in good salons — are you looking for a job now?")
    ask = []
    if not cand.get("role"):
        ask.append("What work do you do — men's hair, women's hair, unisex, beautician, nails, makeup, spa?")
    if cand.get("experience_years") is None:
        ask.append("How many years of salon experience? In which salons?")
    if not cand.get("current_salary"):
        ask.append("What is your current / last salary?")
    if not cand.get("expected_salary"):
        ask.append("What salary do you expect?")
    if not cand.get("current_location"):
        ask.append("Where do you stay now — which area?")
    if not cand.get("preferred_city") and cand.get("relocate") is None:
        ask.append("Which city do you want to work in? Can you relocate?")
    if not cand.get("notice"):
        ask.append("When can you join — immediately or after notice?")
    if cand.get("gender") == "female" and cand.get("men_services_ok") is None:
        ask.append("Are you okay doing services for men too?")
    if cand.get("food_needed") is None or cand.get("stay_needed") is None:
        ask.append("Do you need food and stay from the salon?")
    tips = []
    if cand["stage"] in ("screening", "new", "attempting") and not cand.get("interview_at"):
        tips.append("Book the trainer interview (video call) once the details are complete.")
    if cand["stage"] == "approved":
        tips.append("Offer the openings below — nearest first — and send the profile to the salon.")
    matches = openings_for(db, cand, limit=3)
    for m in matches:
        tips.append(f"{m['salon_name']} ({m['area'] or m['city'] or '—'}) needs {m['role_label'].lower()}"
                    + (f" · {format_inr(m['salary_min'])}–{format_inr(m['salary_max'])}" if m.get("salary_max") else "")
                    + (f" · {m['km']} km" if m.get("km") is not None else ""))
    last = db.one("SELECT body, at FROM activities WHERE entity_type = ? AND entity_id = ? AND body IS NOT NULL AND "
                  "kind IN ('call', 'note') ORDER BY at DESC, id DESC LIMIT 1", (ENTITY, cand["id"]))
    return {"goal": GOALS.get(cand["stage"], ""), "opener": opener, "ask": ask[:5], "tips": tips[:5], "last": last}


def suggest_stage(cand: dict, outcome: str) -> str:
    if outcome in NOT_CONNECTED:
        return "attempting" if cand["stage"] in ("new", "attempting") else cand["stage"]
    if outcome == "wrong_number":
        return "not_fit"
    return "screening" if cand["stage"] in ("new", "attempting") else cand["stage"]


def log_call(db, actor, cand: dict, f) -> dict:
    """Outcome + details learned + next step; the right WhatsApp from the recruiter. Returns {'whatsapp': …}."""
    _need(db, actor, "crm.log_activity")
    outcome = f.get("outcome")
    if outcome not in dict(OUTCOMES):
        raise ValidationError({"outcome": "Choose how the call went."})
    stage = f.get("stage") if f.get("stage") in STAGE_LABELS else suggest_stage(cand, outcome)
    if outcome == "wrong_number":
        stage = "not_fit"
    from ..timeutil import parse_local_input
    due = parse_local_input(f.get("next_follow_up_at") or "")
    interview = parse_local_input(f.get("interview_at") or "")
    if stage == "interview" and not (interview or cand.get("interview_at")):
        raise ValidationError({"interview_at": "Choose the trainer interview date and time."})
    if stage in OPEN_STAGES and not due:
        if outcome in NOT_CONNECTED:
            due = to_iso(now_utc() + timedelta(hours=3 if outcome == "busy" else 20))
        elif interview:
            due = interview
        else:
            raise ValidationError({"next_follow_up_at": "Set the next follow-up date and time — every open candidate "
                                                        "needs one."})
    reason = (f.get("lost_reason") or "").strip()[:120] or ("Wrong number" if outcome == "wrong_number" else None)
    if stage == "not_fit" and not reason:
        raise ValidationError({"lost_reason": "Choose why they are not suitable."})
    note = (f.get("note") or "").strip()[:3000]
    now = now_iso()
    upd = {"stage": stage, "last_contact_at": now, "updated_at": now, "attempts": (cand["attempts"] or 0) + 1,
           "next_follow_up_at": due if stage in OPEN_STAGES else None, **clean(f)}
    if outcome == "connected":
        upd["connected_calls"] = (cand["connected_calls"] or 0) + 1
    if f.get("temperature") in dict(TEMPS):
        upd["temperature"] = f["temperature"]
    if interview:
        upd["interview_at"] = interview
    if stage == "not_fit":
        upd["lost_reason"] = reason
    with db:
        db.update("staff_candidates", cand["id"], upd)
        T.add_activity(db, actor["id"], ENTITY, cand["id"], "call",
                       dict(OUTCOMES)[outcome] + (f" — {note}" if note else ""), outcome)
        if stage != cand["stage"]:
            T.add_activity(db, actor["id"], ENTITY, cand["id"], "stage_change",
                           f"{STAGE_LABELS.get(cand['stage'])} → {STAGE_LABELS[stage]}"
                           + (f" ({reason})" if stage == "not_fit" and reason else ""))
        T.cancel_open_tasks(db, actor["id"], ENTITY, cand["id"], "Replaced by the next follow-up")
        if stage in OPEN_STAGES:
            what = {"interview": "Trainer interview —", "approved": "Offer openings to",
                    "proposed": "Salon follow-up for"}.get(stage, "Call")
            T.create_task(db, actor, title=f"{what} {cand['full_name']}"
                          + (f" ({ROLE_LABELS.get(upd.get('role') or cand.get('role') or '', '')})"
                             if (upd.get("role") or cand.get("role")) else ""),
                          assignee_id=cand["recruiter_id"] or actor["id"], due_at=due, task_type="call",
                          priority="high" if (upd.get("temperature") or cand["temperature"]) == "hot" else "normal",
                          entity_type=ENTITY, entity_id=cand["id"])
        T.tag_people(db, actor, note, f"/staff/candidates/{cand['id']}", f"{cand.get('ref_code')} ({cand['full_name']})")
        audit.record(db, actor["id"], "staff.call", ENTITY, cand["id"], {"outcome": outcome, "stage": stage})
    return {"whatsapp": _after_call_whatsapp(db, actor, load(db, cand["id"]), outcome, stage, cand["stage"])}


def _target(db, cand, who):
    from . import broadcast as BC
    cid = cand.get("contact_id") or BC.contact_for(db, cand["phone_normalized"], cand["full_name"], who,
                                                   cand.get("city"))
    if not cand.get("contact_id"):
        db.update("staff_candidates", cand["id"], {"contact_id": cid})
    BC.grant(db, cid, "service_contact", f"staff:{cand.get('source') or 'candidate'}", who,
             f"{cand.get('ref_code')} — looking for a salon job")
    return {"id": None, "contact_id": cid, "contact_name": cand["full_name"], "status": "active",
            "do_not_contact": db.scalar("SELECT do_not_contact FROM contacts WHERE id = ?", (cid,))}


def _send(db, actor, cand, keys, extra=None, kind=None) -> dict | None:
    from . import wa_auto as W
    if not W.enabled(db, kind or W.AFTER_CALL) or not cand.get("phone_normalized"):
        return None
    who = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (cand["recruiter_id"],)) or actor
    try:
        target = _target(db, cand, who)
        if target["do_not_contact"]:
            return None
        r = W._send(db, who, target, keys, extra or {})
    except Exception:  # noqa: BLE001 — a message problem never stops the work being saved
        import logging
        logging.getLogger("teamos.staff").exception("staff whatsapp failed")
        return None
    if r.get("status") == "sent":
        T.add_activity(db, None, ENTITY, cand["id"], "system", f"WhatsApp sent: “{r['label']}”")
    return r


def _after_call_whatsapp(db, actor, cand, outcome, stage, old_stage) -> dict | None:
    if outcome in NOT_CONNECTED:
        return _send(db, actor, cand, ["callback_request"])
    if stage == "interview" and cand.get("interview_at") and old_stage != "interview":
        return _send(db, actor, cand, ["interview_booked_direct"],
                     {"when": fmt_ist(cand["interview_at"], "%a %d %b, %I:%M %p")})
    if stage == "not_fit" and outcome != "wrong_number":
        return _send(db, actor, cand, ["closed_thanks_direct"])
    if outcome == "connected" and old_stage in ("new", "attempting"):
        return _send(db, actor, cand, ["job_openings_direct"])
    return None


def add_note(db, actor, cand, body: str) -> None:
    _need(db, actor, "crm.log_activity")
    body = (body or "").strip()
    if not body:
        raise ValidationError({"body": "Write a note."})
    with db:
        T.add_activity(db, actor["id"], ENTITY, cand["id"], "note", body[:3000])
        T.tag_people(db, actor, body, f"/staff/candidates/{cand['id']}", f"{cand.get('ref_code')} ({cand['full_name']})")


def timeline(db, cid: int) -> list[dict]:
    return db.all("SELECT a.*, u.full_name AS actor_name FROM activities a LEFT JOIN users u ON u.id = a.actor_id WHERE "
                  "a.entity_type = ? AND a.entity_id = ? ORDER BY a.at DESC, a.id DESC LIMIT 100", (ENTITY, cid))


def queue(db, user_id: int | None, limit: int = 60) -> list[dict]:
    """Who to call now, most important first, each with the reason."""
    now = now_utc()
    today_end = datetime.now(IST).replace(hour=23, minute=59, second=59).astimezone(now.tzinfo)
    today_start = datetime.now(IST).replace(hour=0, minute=0, second=0).astimezone(now.tzinfo)
    who = "s.recruiter_id = ? AND " if user_id else ""
    # only rows that can make the list (thousands of imported candidates wait in "Candidates" instead)
    rows = db.all("SELECT s.* FROM staff_candidates s WHERE " + who + "s.stage IN ("
                  + ",".join("?" * len(OPEN_STAGES)) + ") AND (s.next_follow_up_at <= ? OR s.stage = 'approved' OR "
                  "s.interview_at >= ? OR (s.stage = 'new' AND s.attempts = 0 AND s.created_at >= ?) OR "
                  "s.temperature = 'hot')", ([user_id] if user_id else []) + list(OPEN_STAGES)
                  + [to_iso(today_end), to_iso(today_start), to_iso(now - timedelta(days=7))])
    demand = {r["role"]: r["n"] for r in db.all("SELECT role, SUM(headcount) AS n FROM staff_openings WHERE status = "
                                                "'open' GROUP BY role")}
    out = []
    for r in rows:
        nf, iv = r["next_follow_up_at"], r["interview_at"]
        if iv and to_iso(today_start) <= iv <= to_iso(today_end) and r["stage"] == "interview":
            p, why = 0, f"Trainer interview today at {fmt_ist(iv, '%I:%M %p')} — make sure they join"
        elif nf and nf < to_iso(now):
            p, why = 1, f"Follow-up overdue since {fmt_ist(nf, '%d %b, %I:%M %p')}"
        elif r["stage"] == "approved" and demand.get(r["role"]):
            p, why = 2, f"Ready to place — {demand[r['role']]} open {ROLE_LABELS.get(r['role'], '').lower()} job(s)"
        elif r["stage"] == "new" and not r["attempts"] and not (r["source_detail"] or "").startswith("Imported:")                 and (r["created_at"] or "") >= to_iso(now - timedelta(days=7)):
            p, why = 3, "New job seeker — call while they are still looking"
        elif nf and nf <= to_iso(today_end):
            p, why = 4, f"Follow-up today at {fmt_ist(nf, '%I:%M %p')}"
        elif r["temperature"] == "hot" and (r["last_contact_at"] or "") < to_iso(now - timedelta(days=2)):
            p, why = 5, "Hot candidate, no contact for 2+ days — call before they take another job"
        else:
            continue
        r["priority"], r["why"] = p, why
        r["stage_label"] = STAGE_LABELS.get(r["stage"], r["stage"])
        r["role_label"] = ROLE_LABELS.get(r["role"] or "", r.get("role_text") or "—")
        out.append(r)
    out.sort(key=lambda x: (x["priority"], x["next_follow_up_at"] or "", -x["id"] if x["priority"] == 3 else 0))
    return out[:limit]


# -- openings (what salons need) ---------------------------------------------------------------------------------
def save_opening(db, actor, opening_id: int | None, f) -> int:
    _need(db, actor, "crm.create")
    salon = (f.get("salon_name") or "").strip()
    role = f.get("role") if f.get("role") in ROLE_LABELS else role_for_text(f.get("role_text"))
    if not salon:
        raise ValidationError({"salon_name": "Name the salon."})
    if not role:
        raise ValidationError({"role": "Choose the role needed."})
    opp_id = _int(f.get("opportunity_id"))
    opp = db.one("SELECT o.*, c.full_name AS contact_name, c.phone_normalized, b.city, b.locality FROM opportunities o "
                 "JOIN contacts c ON c.id = o.contact_id LEFT JOIN salon_businesses b ON b.id = o.business_id WHERE "
                 "o.id = ?", (opp_id,)) if opp_id else None
    loc = (f.get("area") or "").strip() or (opp or {}).get("locality") or ""
    area, city = place_of(loc)
    row = {"salon_name": salon[:120], "opportunity_id": opp_id if opp else None,
           "client_kind": (opp or {}).get("kind") or (f.get("client_kind") if f.get("client_kind") in
                                                       ("seller", "buyer", "partner") else "partner"),
           "poc_name": (f.get("poc_name") or "").strip()[:80] or (opp or {}).get("contact_name"),
           "poc_phone": (normalize_indian_mobile(f.get("poc_phone") or "")[0] if (f.get("poc_phone") or "").strip()
                         else (opp or {}).get("phone_normalized")),
           "city": (f.get("city") or "").strip()[:60] or city or (opp or {}).get("city"),
           "area": area or loc[:80] or None, "address": (f.get("address") or "").strip()[:200] or None,
           "role": role, "headcount": max(_int(f.get("headcount")) or 1, 1),
           "salary_min": money(f.get("salary_min")), "salary_max": money(f.get("salary_max")),
           "gender": f.get("gender") if f.get("gender") in ("male", "female") else "any",
           "food_provided": yes_no(f.get("food_provided")), "stay_provided": yes_no(f.get("stay_provided")),
           "min_experience": years(f.get("min_experience")) if (f.get("min_experience") or "").strip() else None,
           "notes": (f.get("notes") or "").strip()[:1000] or None,
           "fee_terms": (f.get("fee_terms") or "").strip()[:120] or None,
           "status": f.get("status") if f.get("status") in dict(OPENING_STATUSES) else "open",
           "owner_id": _int(f.get("owner_id")) or actor["id"], "updated_at": now_iso()}
    with db:
        if opening_id:
            db.update("staff_openings", opening_id, row)
        else:
            opening_id = db.insert("staff_openings", {**row, "created_by": actor["id"], "created_at": now_iso()})
            db.update("staff_openings", opening_id, {"ref_code": f"SO-{opening_id:04d}"})
            if opp:
                T.add_activity(db, actor["id"], "opportunity", opp["id"], "note",
                               f"Staff needed: {row['headcount']} × {ROLE_LABELS[role]} for {salon} — Staff opening "
                               f"SO-{opening_id:04d}")
        audit.record(db, actor["id"], "staff.opening_saved", OPENING, opening_id, {"role": role})
    return opening_id


def opening(db, oid: int) -> dict | None:
    r = db.one("SELECT o.*, u.full_name AS owner_name, op.ref_code AS opp_ref, op.kind AS opp_kind FROM staff_openings o "
               "LEFT JOIN users u ON u.id = o.owner_id LEFT JOIN opportunities op ON op.id = o.opportunity_id WHERE "
               "o.id = ?", (oid,))
    if r:
        r["role_label"] = ROLE_LABELS.get(r["role"], r["role"])
        r["filled"] = db.scalar("SELECT COUNT(*) FROM staff_placements WHERE opening_id = ? AND status = 'joined'",
                                (oid,)) or 0
    return r


def openings(db, status: str | None = "open", opportunity_id: int | None = None) -> list[dict]:
    w, p = [], []
    if status in dict(OPENING_STATUSES):
        w.append("o.status = ?")
        p.append(status)
    if opportunity_id:
        w.append("o.opportunity_id = ?")
        p.append(opportunity_id)
    rows = db.all("SELECT o.*, (SELECT COUNT(*) FROM staff_placements pl WHERE pl.opening_id = o.id AND pl.status = "
                  "'joined') AS filled, (SELECT COUNT(*) FROM staff_placements pl WHERE pl.opening_id = o.id AND "
                  "pl.status IN ('proposed', 'interview', 'selected')) AS in_progress FROM staff_openings o"
                  + (" WHERE " + " AND ".join(w) if w else "") + " ORDER BY o.status, o.created_at DESC", p)
    for r in rows:
        r["role_label"] = ROLE_LABELS.get(r["role"], r["role"])
    return rows


def _fit(cand: dict, op: dict) -> tuple[int, list[str], float | None]:
    """How well a candidate fits an opening: (score 0-100, reasons, km)."""
    score, why = 0, []
    if cand.get("role") == op["role"]:
        score += 40
        why.append(ROLE_LABELS.get(op["role"], ""))
    elif cand.get("role") in CAN_ALSO.get(op["role"], []):
        score += 25
        why.append(f"{ROLE_LABELS.get(cand['role'], '')} (can do it)")
    else:
        return 0, [], None
    km = geo.distance_km(op["area"], cand["area"]) if op.get("area") and cand.get("area") else None
    if km is not None:
        score += 30 if km <= 3 else 24 if km <= 7 else 15 if km <= 15 else 6 if km <= 30 else 0
        why.append(f"{km} km away")
    elif op.get("city") and (cand.get("city") or "").lower() == (op.get("city") or "").lower():
        score += 12
        why.append(f"in {op['city']}")
    elif cand.get("relocate") == 1 or "any" in (cand.get("preferred_city") or "").lower():
        score += 8
        why.append("will relocate")
    else:
        return 0, [], None
    exp = cand.get("expected_salary") or cand.get("current_salary")
    if exp and op.get("salary_max"):
        if exp <= op["salary_max"]:
            score += 15
            why.append(f"expects {format_inr(exp)}")
        elif exp <= op["salary_max"] * 1.15:
            score += 6
            why.append(f"expects {format_inr(exp)} (a little above)")
        else:
            score -= 10
    if op.get("gender") in ("male", "female") and cand.get("gender") and cand["gender"] != op["gender"]:
        return 0, [], None
    if op.get("min_experience") and (cand.get("experience_years") or 0) < op["min_experience"]:
        score -= 10
    elif cand.get("experience_years"):
        score += min(int(cand["experience_years"]), 5)
    if cand.get("approved"):
        score += 10
        why.append("approved by trainer" + (f" ({cand['level']})" if cand.get("level") else ""))
    if op.get("stay_provided") == 0 and cand.get("stay_needed") == 1:
        score -= 8
    return max(min(score, 100), 0), why, km


def matches_for_opening(db, op: dict, limit: int = 30) -> list[dict]:
    roles = [op["role"], *CAN_ALSO.get(op["role"], [])]
    # only people who could work there: a known area, the same city, or ready to relocate / work anywhere
    rows = db.all("SELECT s.* FROM staff_candidates s WHERE s.role IN (" + ",".join("?" * len(roles)) + ") AND "
                  "s.stage IN ('new', 'attempting', 'screening', 'interview', 'approved', 'on_hold') AND (s.area IS NOT "
                  "NULL OR LOWER(COALESCE(s.city, '')) = LOWER(?) OR s.relocate = 1 OR LOWER(COALESCE("
                  "s.preferred_city, '')) LIKE '%any%') AND s.id NOT IN (SELECT candidate_id FROM staff_placements "
                  "WHERE opening_id = ?)", (*roles, op.get("city") or "", op["id"]))
    out = []
    for c in rows:
        score, why, km = _fit(c, op)
        if score >= 30:
            c.update({"score": score, "why": why, "km": km, "role_label": ROLE_LABELS.get(c["role"] or "", "—"),
                      "stage_label": STAGE_LABELS.get(c["stage"], c["stage"])})
            out.append(c)
    out.sort(key=lambda c: (-c["score"], c["km"] if c["km"] is not None else 999))
    return out[:limit]


def openings_for(db, cand: dict, limit: int = 10) -> list[dict]:
    out = []
    for op in openings(db, "open"):
        score, why, km = _fit(cand, op)
        if score >= 30:
            op.update({"score": score, "why": why, "km": km})
            out.append(op)
    out.sort(key=lambda o: (-o["score"], o["km"] if o["km"] is not None else 999))
    return out[:limit]


# -- placements -------------------------------------------------------------------------------------------------
def propose(db, actor, cand: dict, opening_id: int | None, salon_name: str | None = None) -> int:
    _need(db, actor, "crm.log_activity")
    op = opening(db, opening_id) if opening_id else None
    if not op and not (salon_name or "").strip():
        raise ValidationError({"opening_id": "Choose the opening (or type the salon)."})
    if op and db.scalar("SELECT id FROM staff_placements WHERE candidate_id = ? AND opening_id = ?",
                        (cand["id"], op["id"])):
        raise ValidationError({"opening_id": "Already sent to this salon."})
    now = now_iso()
    with db:
        pid = db.insert("staff_placements", {"candidate_id": cand["id"], "opening_id": op["id"] if op else None,
                                             "salon_name": (op or {}).get("salon_name") or salon_name.strip()[:120],
                                             "status": "proposed", "created_by": actor["id"], "created_at": now,
                                             "updated_at": now})
        if cand["stage"] in ("new", "attempting", "screening", "interview", "approved", "on_hold"):
            db.update("staff_candidates", cand["id"], {"stage": "proposed", "updated_at": now})
            T.add_activity(db, actor["id"], ENTITY, cand["id"], "stage_change",
                           f"{STAGE_LABELS.get(cand['stage'])} → Sent to {(op or {}).get('salon_name') or salon_name}")
        else:
            T.add_activity(db, actor["id"], ENTITY, cand["id"], "note",
                           f"Profile sent to {(op or {}).get('salon_name') or salon_name}")
        if op and op.get("opportunity_id"):
            T.add_activity(db, actor["id"], "opportunity", op["opportunity_id"], "note",
                           f"Candidate proposed for {op['role_label']}: {cand['full_name']} ({cand.get('ref_code')})")
        audit.record(db, actor["id"], "staff.proposed", ENTITY, cand["id"], {"opening": (op or {}).get("id")})
    return pid


def update_placement(db, actor, pid: int, f) -> None:
    _need(db, actor, "crm.log_activity")
    pl = db.one("SELECT * FROM staff_placements WHERE id = ?", (pid,))
    if not pl:
        raise ValidationError({"placement": "Not found."})
    status = f.get("status") if f.get("status") in PLACEMENT_LABELS else pl["status"]
    today = datetime.now(IST).date().isoformat()
    upd = {"status": status, "updated_at": now_iso()}
    for k in ("salary", "registration_fee", "success_fee", "fee_received"):
        if str(f.get(k) or "").strip():
            upd[k] = money(f.get(k)) if k == "salary" else _int(str(f.get(k)).replace(",", ""))
    if status == "selected" and not pl["selected_on"]:
        upd["selected_on"] = (f.get("date") or today)[:10]
    if status == "joined" and not pl["joined_on"]:
        upd["joined_on"] = (f.get("date") or today)[:10]
    if status == "left" and not pl["left_on"]:
        upd["left_on"] = (f.get("date") or today)[:10]
    if (f.get("notes") or "").strip():
        upd["notes"] = f["notes"].strip()[:500]
    cand = load(db, pl["candidate_id"])
    with db:
        db.update("staff_placements", pid, upd)
        if status != pl["status"]:
            T.add_activity(db, actor["id"], ENTITY, cand["id"], "stage_change" if status == "joined" else "note",
                           f"{pl['salon_name']}: {PLACEMENT_LABELS[pl['status']]} → {PLACEMENT_LABELS[status]}")
        if status == "joined" and cand["stage"] != "placed":
            db.update("staff_candidates", cand["id"], {"stage": "placed", "next_follow_up_at": None,
                                                       "updated_at": now_iso()})
            T.cancel_open_tasks(db, actor["id"], ENTITY, cand["id"], "Placed")
            T.create_task(db, actor, title=f"After-joining check with {cand['full_name']} ({pl['salon_name']})",
                          assignee_id=cand["recruiter_id"] or actor["id"],
                          due_at=to_iso(now_utc() + timedelta(days=7)), task_type="call", priority="normal",
                          entity_type=ENTITY, entity_id=cand["id"])
            if pl["opening_id"]:
                op = opening(db, pl["opening_id"])
                if op and op["filled"] >= op["headcount"]:
                    db.update("staff_openings", op["id"], {"status": "filled", "updated_at": now_iso()})
        elif status in ("rejected", "withdrawn") and cand["stage"] == "proposed" and not db.scalar(
                "SELECT COUNT(*) FROM staff_placements WHERE candidate_id = ? AND status IN ('proposed', 'interview', "
                "'selected') AND id <> ?", (cand["id"], pid)):
            db.update("staff_candidates", cand["id"], {"stage": "approved" if cand["approved"] else "screening",
                                                       "updated_at": now_iso()})
        elif status == "left" and cand["stage"] == "placed":
            db.update("staff_candidates", cand["id"], {"stage": "on_hold", "updated_at": now_iso(),
                                                       "next_follow_up_at": to_iso(now_utc() + timedelta(days=1))})
        audit.record(db, actor["id"], "staff.placement", ENTITY, cand["id"], {"placement": pid, "status": status})


def placements(db, candidate_id: int | None = None, opening_id: int | None = None) -> list[dict]:
    w, p = [], []
    if candidate_id:
        w.append("pl.candidate_id = ?")
        p.append(candidate_id)
    if opening_id:
        w.append("pl.opening_id = ?")
        p.append(opening_id)
    rows = db.all("SELECT pl.*, s.full_name, s.phone_normalized, s.ref_code, s.role, o.ref_code AS opening_ref FROM "
                  "staff_placements pl JOIN staff_candidates s ON s.id = pl.candidate_id LEFT JOIN staff_openings o ON "
                  "o.id = pl.opening_id" + (" WHERE " + " AND ".join(w) if w else "") + " ORDER BY pl.updated_at DESC "
                  "LIMIT 300", p)
    for r in rows:
        r["status_label"] = PLACEMENT_LABELS.get(r["status"], r["status"])
        r["fee_due"] = max((r["success_fee"] or 0) - (r["fee_received"] or 0), 0)
    return rows


# -- the dashboard ------------------------------------------------------------------------------------------------
def dashboard(db, user_id: int | None = None) -> dict:
    t0 = to_iso(datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0))
    mine = " AND s.recruiter_id = ?" if user_id else ""
    up = [user_id] if user_id else []
    calls = db.scalar("SELECT COUNT(*) FROM activities a JOIN staff_candidates s ON s.id = a.entity_id WHERE "
                      "a.entity_type = 'staff_candidate' AND a.kind = 'call' AND a.at >= ?" + mine, (t0, *up)) or 0
    connected = db.scalar("SELECT COUNT(*) FROM activities a JOIN staff_candidates s ON s.id = a.entity_id WHERE "
                          "a.entity_type = 'staff_candidate' AND a.kind = 'call' AND a.call_outcome = 'connected' AND "
                          "a.at >= ?" + mine, (t0, *up)) or 0
    funnel = {k: 0 for k in FUNNEL}
    for r in db.all("SELECT stage, COUNT(*) AS n FROM staff_candidates s WHERE 1 = 1" + mine + " GROUP BY stage", up):
        funnel[r["stage"]] = r["n"]
    roles = db.all("SELECT role, COUNT(*) AS people, SUM(CASE WHEN approved = 1 AND stage IN ('approved', 'on_hold', "
                   "'screening', 'interview') THEN 1 ELSE 0 END) AS ready FROM staff_candidates WHERE role IS NOT NULL "
                   "AND stage NOT IN ('not_fit', 'placed') GROUP BY role ORDER BY people DESC")
    need = {r["role"]: r["n"] for r in db.all("SELECT role, SUM(headcount) AS n FROM staff_openings WHERE status = "
                                              "'open' GROUP BY role")}
    for r in roles:
        r["label"] = ROLE_LABELS.get(r["role"], r["role"])
        r["needed"] = need.get(r["role"], 0)
    areas = db.all("SELECT COALESCE(area, city, 'Unknown') AS place, COUNT(*) AS n FROM staff_candidates WHERE stage NOT "
                   "IN ('not_fit', 'placed') GROUP BY COALESCE(area, city, 'Unknown') ORDER BY n DESC LIMIT 12")
    money_ = db.one("SELECT COALESCE(SUM(success_fee), 0) AS fees, COALESCE(SUM(fee_received), 0) AS received, "
                    "COALESCE(SUM(registration_fee), 0) AS registration, SUM(CASE WHEN status = 'joined' THEN 1 ELSE 0 "
                    "END) AS joined FROM staff_placements") or {}
    team = db.all("SELECT u.id, u.full_name, SUM(CASE WHEN s.stage IN ('new','attempting','screening','interview',"
                  "'approved','proposed','on_hold') THEN 1 ELSE 0 END) AS open_n, SUM(CASE WHEN s.stage = 'placed' THEN "
                  "1 ELSE 0 END) AS placed, SUM(CASE WHEN s.next_follow_up_at < ? AND s.stage IN ('new','attempting',"
                  "'screening','interview','approved','proposed','on_hold') THEN 1 ELSE 0 END) AS overdue FROM "
                  "staff_candidates s JOIN users u ON u.id = s.recruiter_id GROUP BY u.id, u.full_name ORDER BY open_n "
                  "DESC", (now_iso(),)) if not user_id else []
    reasons = db.all("SELECT COALESCE(lost_reason, 'Not recorded') AS reason, COUNT(*) AS n FROM staff_candidates s "
                     "WHERE stage = 'not_fit'" + mine + " GROUP BY COALESCE(lost_reason, 'Not recorded') ORDER BY n "
                     "DESC LIMIT 6", up)
    return {"calls_today": calls, "connected_today": connected,
            "connect_rate": round(100 * connected / calls) if calls else None, "funnel": funnel,
            "open": sum(funnel.get(k, 0) for k in OPEN_STAGES if k in funnel) + (
                db.scalar("SELECT COUNT(*) FROM staff_candidates s WHERE stage = 'on_hold'" + mine, up) or 0),
            "roles": roles, "areas": areas, "money": money_, "team": team, "reasons": reasons,
            "openings_open": db.scalar("SELECT COALESCE(SUM(headcount), 0) FROM staff_openings WHERE status = 'open'")
            or 0}
