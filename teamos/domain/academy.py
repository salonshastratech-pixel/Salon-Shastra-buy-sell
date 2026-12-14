"""Salon Shastra Academy: admissions counselling and the learners' journey, in one module.

Counselling (how top coaching institutes run admissions)
* Every learner lead moves New → Trying to reach → Counselling → Visit booked → Visited → Slot booked (₹5,000
  registration) → Enrolled, or On hold (later batch) / Lost (with the reason).
* The counsellor's call queue says who to call now and why (visit today, overdue follow-ups, brand-new leads, due
  today, slot booked but not joined, hot leads going cold) and what to say: the goal of this call, the questions still
  unanswered, the course pitch with the next batch and seats left, and answers to the usual objections.
* One screen logs the call: outcome, stage, the details learned, the remark and the next follow-up (required while
  the lead is open). The follow-up becomes a task on My Day; the right WhatsApp goes out signed by the counsellor.

Learners
* Courses and batches (dates, timing, seats, trainer); enrolment into a batch with the fee and any discount;
  registration and instalment payments with the mode; what is still due.

Everything is logged on the lead's timeline. Imports from Excel / Google Sheets are in academy_import.py.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from .. import audit
from ..permissions import user_can
from ..timeutil import IST, fmt_ist, now_iso, now_utc, to_iso
from . import tasks as T
from .common import format_inr, normalize_indian_mobile
from .errors import PermissionDenied, ValidationError

ENTITY = "academy_lead"
STAGES = [("new", "New"), ("attempting", "Trying to reach"), ("counselling", "Counselling"),
          ("visit_booked", "Visit booked"), ("visited", "Visited"), ("slot_booked", "Slot booked"),
          ("enrolled", "Enrolled"), ("on_hold", "On hold / later batch"), ("lost", "Lost")]
STAGE_LABELS = dict(STAGES)
OPEN_STAGES = ("new", "attempting", "counselling", "visit_booked", "visited", "slot_booked", "on_hold")
FUNNEL = ["new", "attempting", "counselling", "visit_booked", "visited", "slot_booked", "enrolled"]
OUTCOMES = [("connected", "Connected"), ("no_answer", "Not answering"), ("busy", "Busy / call back"),
            ("switched_off", "Switched off / not reachable"), ("wrong_number", "Wrong number")]
NOT_CONNECTED = {"no_answer", "busy", "switched_off"}
PROFILES = ["Student", "Beginner (no experience)", "Basic male hairdresser", "Female hairstylist", "Beautician",
            "Salon owner", "Working professional", "Other"]
DECIDERS = [("self", "Self"), ("parents", "Parents"), ("spouse", "Spouse"), ("others", "Others")]
TEMPS = [("hot", "Hot"), ("warm", "Warm"), ("cold", "Cold")]
LOST_REASONS = ["Not interested", "Fees too high", "Joined another academy", "Too far / relocation",
                "Timing does not suit", "Wanted a job, not a course", "No response after many calls",
                "Wrong number", "Other"]
MODES = [("cash", "Cash"), ("upi", "UPI"), ("card", "Card"), ("bank", "Bank transfer"), ("razorpay", "Razorpay"),
         ("other", "Other")]

DEFAULT_COURSES = [
    ("Male Hairdressing", "Male hair", 45, None,
     "Hands-on cutting, fades, beard styling and colour on real clients\nSmall batches, trainer attention on every "
     "cut\nPlacement support in Salon Shastra partner salons\nCertificate on completion"),
    ("Female Hairdressing", "Female hair", 45, None,
     "Cuts, blow-dry, colour and chemical treatments\nPractice on models from week 1\nPlacement support"),
    ("Unisex Hairdressing", "Unisex", 60, None,
     "Both men's and women's hair in one course — works in any salon\nHigher salary range for unisex stylists"),
    ("Foundational Hairdressing", "Foundation", 30, None,
     "For complete beginners: tools, hygiene, basic cuts and client handling\nThe step into a full course"),
    ("Salon All-Rounder Program", "All-rounder", 90, None,
     "Hair, skin, nails and salon management together\nFor future salon owners and senior stylists"),
    ("Hair Master Class (10 days)", "Hair master", 10, None,
     "For working stylists: advanced cuts and colour trends in 10 days"),
    ("Makeup Master Class (30 days)", "Makeup", 30, None,
     "Bridal, party and HD makeup with portfolio shoots"),
]
COURSE_WORDS = [("makeup", "Makeup Master Class (30 days)"), ("master", "Hair Master Class (10 days)"),
                ("all round", "Salon All-Rounder Program"), ("all-round", "Salon All-Rounder Program"),
                ("allround", "Salon All-Rounder Program"), ("foundation", "Foundational Hairdressing"),
                ("unisex", "Unisex Hairdressing"), ("both", "Unisex Hairdressing"),
                ("female", "Female Hairdressing"), ("ladies", "Female Hairdressing"),
                ("male", "Male Hairdressing"), ("barber", "Male Hairdressing"), ("gents", "Male Hairdressing"),
                ("hair", "Male Hairdressing")]
OBJECTIONS = [
    ("“The fee is high”", "Explain the instalment plan: ₹5,000 books the slot, the rest in parts during the course. "
                          "Compare with what a trained stylist earns in the first 3 months."),
    ("“My parents will decide”", "Invite the parents to visit the academy with them — or offer a short call with the "
                                 "parents today. Parents decide faster after seeing the training floor."),
    ("“It's too far”", "Share the exact location and timing; ask where they stay — many learners from other towns "
                       "stay nearby during the course. Offer the weekend/next batch if needed."),
    ("“Will I get a job?”", "Placement support with Salon Shastra partner salons; share examples of past learners "
                            "and the starting salary range."),
    ("“I'll think and tell”", "Agree a specific date and time for the next call, and ask what exactly they need to "
                              "decide — book an office visit to see a live class."),
    ("“I already know basics”", "Suggest the Master Class or the advanced level; ask for their experience and what "
                                "they want to improve."),
]


# -- courses and batches -------------------------------------------------------------------------------
def ensure_courses(db) -> None:
    if db.scalar("SELECT COUNT(*) FROM academy_courses"):
        return
    now = now_iso()
    with db:
        for pos, (name, short, days, fee, pitch) in enumerate(DEFAULT_COURSES):
            db.insert("academy_courses", {"name": name, "short_name": short, "duration_days": days, "fee_total": fee,
                                          "registration_fee": 5000, "pitch": pitch, "is_active": 1, "position": pos,
                                          "created_at": now, "updated_at": now})


def courses(db, active_only: bool = True) -> list[dict]:
    ensure_courses(db)
    return db.all("SELECT * FROM academy_courses " + ("WHERE is_active = 1 " if active_only else "") +
                  "ORDER BY position, name")


def course_for_text(db, text: str | None, generic: bool = True) -> int | None:
    """'male hairdressing', 'unisex', 'makeup master class' … → our course."""
    t = (text or "").strip().lower()
    if not t or t in ("not sure", "na", "-"):
        return None
    ensure_courses(db)
    exact = db.scalar("SELECT id FROM academy_courses WHERE LOWER(name) = ? OR LOWER(short_name) = ?", (t, t))
    if exact:
        return exact
    for word, name in COURSE_WORDS:
        if word == "hair" and not generic:          # an ad called just "Hairdressing course" names no course
            return None
        if word in t:
            return db.scalar("SELECT id FROM academy_courses WHERE name = ?", (name,))
    return None


def save_course(db, actor, course_id: int | None, f) -> int:
    _need(db, actor, "settings.manage")
    name = (f.get("name") or "").strip()
    if not name:
        raise ValidationError({"name": "Name the course."})
    row = {"name": name[:120], "short_name": (f.get("short_name") or "").strip()[:40] or None,
           "duration_days": _int(f.get("duration_days")), "fee_total": _money(f.get("fee_total")),
           "registration_fee": _money(f.get("registration_fee")) or 5000,
           "pitch": (f.get("pitch") or "").strip()[:3000] or None,
           "is_active": 0 if f.get("is_active") == "0" else 1, "is_seminar": 1 if f.get("is_seminar") else 0,
           "updated_at": now_iso()}
    with db:
        if course_id:
            db.update("academy_courses", course_id, row)
        else:
            course_id = db.insert("academy_courses", {**row, "created_at": now_iso(),
                                                      "position": (db.scalar("SELECT MAX(position) FROM "
                                                                             "academy_courses") or 0) + 1})
        audit.record(db, actor["id"], "academy.course_saved", "academy_course", course_id, {"name": name})
    return course_id


def save_batch(db, actor, batch_id: int | None, f) -> int:
    _need(db, actor, "settings.manage")
    cid = _int(f.get("course_id"))
    if not cid or not db.scalar("SELECT id FROM academy_courses WHERE id = ?", (cid,)):
        raise ValidationError({"course_id": "Choose the course."})
    start = (f.get("start_date") or "").strip()[:10] or None
    name = (f.get("name") or "").strip()
    if not name:
        cname = db.scalar("SELECT COALESCE(short_name, name) FROM academy_courses WHERE id = ?", (cid,))
        name = f"{cname} · {datetime.fromisoformat(start).strftime('%d %b') if start else 'new batch'}"
    status = f.get("status") if f.get("status") in ("upcoming", "running", "completed", "cancelled") else "upcoming"
    row = {"course_id": cid, "name": name[:120], "start_date": start, "end_date": (f.get("end_date") or "")[:10] or None,
           "timing": (f.get("timing") or "").strip()[:80] or None, "seats": _int(f.get("seats")),
           "trainer": (f.get("trainer") or "").strip()[:80] or None, "status": status, "updated_at": now_iso()}
    t = (f.get("start_time") or "").strip()[:5]
    if t and not re.fullmatch(r"\d{1,2}:\d{2}", t):
        raise ValidationError({"start_time": "Write the start time like 11:00 or 18:30."})
    row["starts_at"] = to_iso(datetime.fromisoformat(f"{start}T{t.zfill(5)}:00+05:30")) if t and start else None
    for k in ("join_link", "pay_link"):
        v = (f.get(k) or "").strip()[:500]
        if v and not v.startswith(("http://", "https://")):
            raise ValidationError({k: "Paste the full link, starting with https://"})
        row[k] = v or None
    with db:
        if batch_id:
            db.update("academy_batches", batch_id, row)
        else:
            batch_id = db.insert("academy_batches", {**row, "created_at": now_iso()})
        audit.record(db, actor["id"], "academy.batch_saved", "academy_batch", batch_id, {"name": name})
    return batch_id


def batches(db, include_done: bool = False) -> list[dict]:
    rows = db.all("SELECT b.*, c.name AS course_name, c.is_seminar, (SELECT COUNT(*) FROM academy_enrolments e WHERE e.batch_id = b.id "
                  "AND e.status <> 'dropped') AS enrolled FROM academy_batches b JOIN academy_courses c ON "
                  "c.id = b.course_id " + ("" if include_done else "WHERE b.status IN ('upcoming', 'running') ") +
                  "ORDER BY COALESCE(b.start_date, '9999'), b.id")
    for b in rows:
        b["seats_left"] = (b["seats"] - b["enrolled"]) if b["seats"] else None
    return rows


def next_batch(db, course_id: int | None) -> dict | None:
    if not course_id:
        return None
    today = datetime.now(IST).date().isoformat()
    b = db.one("SELECT b.*, (SELECT COUNT(*) FROM academy_enrolments e WHERE e.batch_id = b.id AND e.status <> "
               "'dropped') AS enrolled FROM academy_batches b WHERE b.course_id = ? AND b.status = 'upcoming' AND "
               "(b.start_date IS NULL OR b.start_date >= ?) ORDER BY COALESCE(b.start_date, '9999') LIMIT 1",
               (course_id, today))
    if b:
        b["seats_left"] = (b["seats"] - b["enrolled"]) if b["seats"] else None
    return b


# -- leads -------------------------------------------------------------------------------------------
def _need(db, actor, cap):
    if not actor or not user_can(db, actor, cap):
        raise PermissionDenied(cap)


def _int(v):
    try:
        return int(str(v).strip()) if str(v or "").strip() else None
    except ValueError:
        return None


def _money(v):
    from .wa_fields import money
    if not str(v or "").strip():
        return None
    s = str(v).replace(",", "").strip()
    return int(float(s)) if re.fullmatch(r"\d+(\.\d+)?", s) else money(s)


def find_by_phone(db, phone: str | None) -> dict | None:
    if not phone:
        return None
    return db.one("SELECT * FROM academy_leads WHERE phone_normalized = ? OR alt_phone = ? ORDER BY id LIMIT 1",
                  (phone, phone))


def create_lead(db, actor, data: dict, *, source: str | None = None) -> tuple[int, bool]:
    """(lead id, created?) — a number already in the Academy is never duplicated."""
    name = (data.get("full_name") or "").strip()
    phone, err = normalize_indian_mobile(str(data.get("phone") or ""))
    if err or not phone:
        raise ValidationError({"phone": "Enter a valid 10-digit mobile number."})
    existing = find_by_phone(db, phone)
    if existing:
        return existing["id"], False
    now = now_iso()
    counsellor = _int(data.get("counsellor_id")) or (actor["id"] if actor else None)
    row = {"full_name": name[:120] or "Academy enquiry", "phone_normalized": phone, "city": (data.get("city") or "")
           .strip()[:80] or None, "age": (data.get("age") or "").strip()[:10] or None,
           "education": (data.get("education") or "").strip()[:80] or None,
           "profile": (data.get("profile") or "").strip()[:80] or None,
           "experience": (data.get("experience") or "").strip()[:40] or None,
           "course_id": _int(data.get("course_id")) or course_for_text(db, data.get("course_text")),
           "course_text": (data.get("course_text") or "").strip()[:120] or None,
           "batch_text": (data.get("batch_text") or "").strip()[:120] or None,
           "temperature": data.get("temperature") if data.get("temperature") in dict(TEMPS) else "warm",
           "decision_maker": data.get("decision_maker") if data.get("decision_maker") in dict(DECIDERS) else None,
           "stage": data.get("stage") if data.get("stage") in STAGE_LABELS else "new",
           "counsellor_id": counsellor, "source": (source or data.get("source") or "manual")[:80],
           "source_detail": (data.get("source_detail") or "").strip()[:200] or None,
           "next_follow_up_at": data.get("next_follow_up_at"), "created_by": actor["id"] if actor else None,
           "created_at": data.get("created_at") or now, "updated_at": now}
    lid = db.insert("academy_leads", row)
    db.update("academy_leads", lid, {"ref_code": f"AC-{lid:05d}"})
    T.add_activity(db, actor["id"] if actor else None, ENTITY, lid, "system",
                   f"Academy lead added ({row['source']})")
    if row["stage"] in OPEN_STAGES and counsellor and not data.get("no_task"):
        T.create_task(db, actor or {"id": counsellor}, title=f"Call {row['full_name']} — new academy lead",
                      assignee_id=counsellor, due_at=row["next_follow_up_at"] or T.first_contact_due(15),
                      task_type="call", priority="high", entity_type=ENTITY, entity_id=lid)
    return lid, True


def pick_counsellor(db) -> int | None:
    """Who takes a new enquiry: the active counsellor (anyone already handling Academy learners) with the fewest open
    learners; with none yet, the usual round robin."""
    row = db.one("SELECT u.id FROM users u JOIN academy_leads l ON l.counsellor_id = u.id WHERE u.is_active = 1 "
                 "AND u.role <> 'super_admin' GROUP BY u.id ORDER BY SUM(CASE WHEN l.stage IN ("
                 + ",".join("?" * len(OPEN_STAGES)) + ") THEN 1 ELSE 0 END), u.id LIMIT 1", tuple(OPEN_STAGES))
    if row:
        return row["id"]
    from .progress import round_robin
    return round_robin(db, "seller") or db.scalar("SELECT id FROM users WHERE role = 'super_admin' AND is_active = 1 "
                                                  "ORDER BY id LIMIT 1")


def lead_from_whatsapp(db, conv: dict, profile_name: str | None, from_ad: str | None = None) -> int | None:
    """Someone picked 'Academy courses' on WhatsApp or came from an academy ad: an Academy learner (once), with the
    first call on their counsellor's list within 10 minutes. Returns the lead id."""
    existing = find_by_phone(db, conv["phone"])
    if existing:
        return existing["id"]
    from . import routing
    who = routing.owner_for(db, "academy") or pick_counsellor(db)
    lid, _created = create_lead(db, None, {
        "full_name": (profile_name or "").strip()[:80] or "WhatsApp enquiry", "phone": conv["phone"],
        "counsellor_id": who, "course_id": course_for_text(db, from_ad, generic=False) if from_ad else None,
        "temperature": "warm",
        "source_detail": ("Click-to-WhatsApp ad: " + from_ad) if from_ad else "Chose “Academy courses” on WhatsApp",
        "next_follow_up_at": T.first_contact_due(10)}, source="meta_ad" if from_ad else "whatsapp")
    if conv.get("id") and who:
        db.execute("UPDATE conversations SET assigned_to = COALESCE(assigned_to, ?) WHERE id = ?", (who, conv["id"]))
    if who:
        from .team_alerts import new_lead
        new_lead(db, who, profile_name or conv["phone"], "Academy course enquiry", "WhatsApp" if not from_ad else
                 "WhatsApp ad", f"/academy/leads/{lid}")
    return lid


def new_lead(db, actor, data) -> int:
    _need(db, actor, "crm.create")
    with db:
        lid, created = create_lead(db, actor, data, source=data.get("source") or "manual")
        if not created:
            raise ValidationError({"phone": f"This number is already in the Academy "
                                            f"({db.scalar('SELECT ref_code FROM academy_leads WHERE id = ?', (lid,))})."})
        audit.record(db, actor["id"], "academy.lead_created", ENTITY, lid, {})
    return lid


def load(db, lead_id: int) -> dict | None:
    r = db.one("SELECT l.*, c.name AS course_name, c.registration_fee, c.fee_total AS course_fee, "
               "b.name AS batch_name, u.full_name AS counsellor_name FROM academy_leads l LEFT JOIN academy_courses c "
               "ON c.id = l.course_id LEFT JOIN academy_batches b ON b.id = l.batch_id LEFT JOIN users u ON "
               "u.id = l.counsellor_id WHERE l.id = ?", (lead_id,))
    if r:
        r["stage_label"] = STAGE_LABELS.get(r["stage"], r["stage"])
    return r


def search(db, args, user=None) -> list[dict]:
    w, p = ["1 = 1"], []
    if args.get("stage") in STAGE_LABELS:
        w.append("l.stage = ?")
        p.append(args["stage"])
    elif args.get("stage") == "open" or not args.get("stage"):
        w.append("l.stage IN (" + ",".join("?" * len(OPEN_STAGES)) + ")")
        p += list(OPEN_STAGES)
    if str(args.get("course_id") or "").isdigit():
        w.append("l.course_id = ?")
        p.append(int(args["course_id"]))
    if str(args.get("counsellor_id") or "").isdigit():
        w.append("l.counsellor_id = ?")
        p.append(int(args["counsellor_id"]))
    if args.get("temperature") in dict(TEMPS):
        w.append("l.temperature = ?")
        p.append(args["temperature"])
    if (args.get("source") or "").strip():
        w.append("l.source = ?")
        p.append(args["source"].strip())
    q = (args.get("q") or "").strip()
    if q:
        w.append("(LOWER(l.full_name) LIKE ? OR l.phone_normalized LIKE ? OR LOWER(COALESCE(l.city, '')) LIKE ? OR "
                 "l.ref_code LIKE ?)")
        like = f"%{q.lower()}%"
        p += [like, f"%{re.sub(r'[^0-9]', '', q) or q}%", like, f"%{q.upper()}%"]
    return db.all("SELECT l.*, c.name AS course_name, u.full_name AS counsellor_name FROM academy_leads l LEFT JOIN "
                  "academy_courses c ON c.id = l.course_id LEFT JOIN users u ON u.id = l.counsellor_id WHERE "
                  + " AND ".join(w) + " ORDER BY CASE WHEN l.next_follow_up_at IS NULL THEN 1 ELSE 0 END, "
                  "l.next_follow_up_at, l.id DESC LIMIT 500", p)


def sources(db) -> list[str]:
    return [r["source"] for r in db.all("SELECT DISTINCT source FROM academy_leads WHERE source IS NOT NULL ORDER BY "
                                        "source")]


def assign(db, actor, lead_ids: list[int], counsellor_id: int) -> int:
    _need(db, actor, "crm.assign")
    who = db.one("SELECT id, full_name FROM users WHERE id = ? AND is_active = 1", (counsellor_id,))
    if not who:
        raise ValidationError({"counsellor_id": "Choose an active team member."})
    n = 0
    with db:
        for lid in lead_ids:
            if db.scalar("SELECT counsellor_id FROM academy_leads WHERE id = ?", (lid,)) == counsellor_id:
                continue
            db.update("academy_leads", lid, {"counsellor_id": counsellor_id, "updated_at": now_iso()})
            db.execute("UPDATE tasks SET assignee_id = ?, updated_at = ? WHERE entity_type = ? AND entity_id = ? AND "
                       "status = 'open'", (counsellor_id, now_iso(), ENTITY, lid))
            T.add_activity(db, actor["id"], ENTITY, lid, "assignment", f"Counsellor: {who['full_name']}")
            n += 1
        audit.record(db, actor["id"], "academy.assigned", None, None, {"to": counsellor_id, "count": n})
    return n


# -- what to say ------------------------------------------------------------------------------------------
GOALS = {"new": "Connect, introduce Salon Shastra Academy and understand what they want to learn.",
         "attempting": "Get them on the phone — if no answer, WhatsApp goes automatically; try another time of day.",
         "counselling": "Answer their questions and book an office visit / demo class with a date and time.",
         "visit_booked": "Confirm the visit (date, time, location) and who is coming with them.",
         "visited": "Close the slot: ₹5,000 registration confirms their seat in the next batch.",
         "slot_booked": "Confirm the joining date and the fee instalment plan; share what to bring on day 1.",
         "on_hold": "Check if the timing is right now; offer the next batch.",
         "enrolled": "Welcome call: confirm batch timing and payment plan.", "lost": "—"}


def script(db, lead: dict, me: dict | None) -> dict:
    """What to say on this call: goal, opener, questions still open, pitch and objections."""
    first = (lead["full_name"] or "").split()[0] if lead.get("full_name") else "there"
    course = lead.get("course_name") or lead.get("course_text") or "our hairdressing courses"
    opener = (f"Namaste {first}, I'm {(me or {}).get('full_name', 'calling').split()[0]} from Salon Shastra Academy. "
              f"You enquired about {course} — is this a good time to talk for 2 minutes?")
    ask = []
    if not lead.get("course_id") and not lead.get("course_text"):
        ask.append("Which course — men's, women's, unisex hair, makeup or the all-rounder program?")
    if not lead.get("profile"):
        ask.append("What do you do now — student, working in a salon, or starting fresh?")
    if not lead.get("experience") and (lead.get("profile") or "").lower() not in ("student",):
        ask.append("Any experience in hair or beauty? How many years?")
    if not lead.get("decision_maker"):
        ask.append("Who will decide about joining — you, or your parents / family?")
    if not lead.get("batch_text") and not lead.get("batch_id"):
        ask.append("When would you like to start — this month or the next batch?")
    if not lead.get("city"):
        ask.append("Which area / town are you in?")
    if lead["stage"] in ("counselling", "attempting", "new") and not lead.get("visit_at"):
        ask.append("Can you visit the academy to see a live class? Which day and time suits you?")
    pitch = []
    c = db.one("SELECT * FROM academy_courses WHERE id = ?", (lead["course_id"],)) if lead.get("course_id") else None
    if c and c["pitch"]:
        pitch += [x.strip() for x in c["pitch"].splitlines() if x.strip()]
    nb = next_batch(db, lead.get("course_id"))
    if nb:
        when = datetime.fromisoformat(nb["start_date"]).strftime("%d %b") if nb.get("start_date") else "soon"
        pitch.append(f"Next batch starts {when}" + (f" — only {nb['seats_left']} seats left" if nb.get("seats_left")
                                                    is not None else "") + (f" ({nb['timing']})" if nb.get("timing")
                                                                              else ""))
    if c and c["registration_fee"]:
        pitch.append(f"{format_inr(c['registration_fee'])} registration books the slot; the rest can be paid in parts")
    last = db.one("SELECT body, at FROM activities WHERE entity_type = ? AND entity_id = ? AND body IS NOT NULL AND "
                  "kind IN ('call', 'note') ORDER BY at DESC, id DESC LIMIT 1", (ENTITY, lead["id"]))
    return {"goal": GOALS.get(lead["stage"], ""), "opener": opener, "ask": ask[:4], "pitch": pitch[:5],
            "objections": OBJECTIONS, "last": last}


def suggest_stage(lead: dict, outcome: str) -> str:
    if outcome in NOT_CONNECTED:
        return "attempting" if lead["stage"] in ("new", "attempting") else lead["stage"]
    if outcome == "wrong_number":
        return "lost"
    return "counselling" if lead["stage"] in ("new", "attempting") else lead["stage"]


# -- logging a call ------------------------------------------------------------------------------------------
def log_call(db, actor, lead: dict, f) -> dict:
    """Outcome + what was learned + next step. Returns {'whatsapp': result or None}."""
    _need(db, actor, "crm.log_activity")
    outcome = f.get("outcome")
    if outcome not in dict(OUTCOMES):
        raise ValidationError({"outcome": "Choose how the call went."})
    stage = f.get("stage") if f.get("stage") in STAGE_LABELS else suggest_stage(lead, outcome)
    if outcome == "wrong_number":
        stage = "lost"
    from ..timeutil import parse_local_input
    due = parse_local_input(f.get("next_follow_up_at") or "")
    visit = parse_local_input(f.get("visit_at") or "")
    if stage == "visit_booked" and not visit:
        raise ValidationError({"visit_at": "Choose the visit date and time."})
    if stage in OPEN_STAGES and not due:
        if outcome in NOT_CONNECTED:
            due = to_iso(now_utc() + timedelta(hours=3 if outcome == "busy" else 20))   # try again automatically
        elif visit:
            due = visit
        else:
            raise ValidationError({"next_follow_up_at": "Set the next follow-up date and time — every open lead needs one."})
    lost_reason = (f.get("lost_reason") or "").strip()[:120] or ("Wrong number" if outcome == "wrong_number" else None)
    if stage == "lost" and not lost_reason:
        raise ValidationError({"lost_reason": "Choose why the lead is lost."})
    note = (f.get("note") or "").strip()[:3000]
    now = now_iso()
    upd = {"stage": stage, "last_contact_at": now, "updated_at": now, "attempts": (lead["attempts"] or 0) + 1,
           "next_follow_up_at": due if stage in OPEN_STAGES else None}
    if outcome == "connected":
        upd["connected_calls"] = (lead["connected_calls"] or 0) + 1
    for k in ("profile", "experience", "age", "education", "city", "batch_text"):
        v = (f.get(k) or "").strip()
        if v:
            upd[k] = v[:120]
    if f.get("temperature") in dict(TEMPS):
        upd["temperature"] = f["temperature"]
    if f.get("decision_maker") in dict(DECIDERS):
        upd["decision_maker"] = f["decision_maker"]
    if _int(f.get("course_id")):
        upd["course_id"] = _int(f.get("course_id"))
    if _int(f.get("batch_id")):
        upd["batch_id"] = _int(f.get("batch_id"))
    if visit:
        upd["visit_at"] = visit
    if stage == "lost":
        upd["lost_reason"] = lost_reason
    with db:
        db.update("academy_leads", lead["id"], upd)
        body = f"{dict(OUTCOMES)[outcome]}" + (f" — {note}" if note else "")
        T.add_activity(db, actor["id"], ENTITY, lead["id"], "call", body, outcome)
        if stage != lead["stage"]:
            T.add_activity(db, actor["id"], ENTITY, lead["id"], "stage_change",
                           f"{STAGE_LABELS.get(lead['stage'])} → {STAGE_LABELS[stage]}"
                           + (f" ({lost_reason})" if stage == "lost" and lost_reason else ""))
        T.cancel_open_tasks(db, actor["id"], ENTITY, lead["id"], "Replaced by the next follow-up")
        if stage in OPEN_STAGES:
            what = {"visit_booked": "Visit", "visited": "Close the slot with", "slot_booked": "Confirm joining —"}.get(
                stage, "Call")
            T.create_task(db, actor, title=f"{what} {lead['full_name']}" + (f" ({lead.get('course_name')})"
                                                                             if lead.get('course_name') else ""),
                          assignee_id=lead["counsellor_id"] or actor["id"], due_at=due,
                          task_type="visit" if stage == "visit_booked" and visit == due else "call",
                          priority="high" if (upd.get("temperature") or lead["temperature"]) == "hot" else "normal",
                          entity_type=ENTITY, entity_id=lead["id"])
        T.tag_people(db, actor, note, f"/academy/leads/{lead['id']}", f"{lead.get('ref_code')} ({lead['full_name']})")
        audit.record(db, actor["id"], "academy.call", ENTITY, lead["id"], {"outcome": outcome, "stage": stage})
    wa = _after_call_whatsapp(db, actor, load(db, lead["id"]), outcome, stage, lead["stage"])
    return {"whatsapp": wa}


def _target(db, lead, who):
    from . import broadcast as BC
    cid = lead.get("contact_id") or BC.contact_for(db, lead["phone_normalized"], lead["full_name"], who, lead.get("city"))
    if not lead.get("contact_id"):
        db.update("academy_leads", lead["id"], {"contact_id": cid})
    BC.grant(db, cid, "service_contact", f"academy:{lead.get('source') or 'lead'}", who,
             f"{lead.get('ref_code')} — enquired about the academy")
    return {"id": None, "contact_id": cid, "contact_name": lead["full_name"], "status": "active",
            "do_not_contact": db.scalar("SELECT do_not_contact FROM contacts WHERE id = ?", (cid,))}


def _after_call_whatsapp(db, actor, lead, outcome, stage, old_stage) -> dict | None:
    from . import wa_auto as W
    if not W.enabled(db, W.AFTER_CALL) or not lead.get("phone_normalized"):
        return None
    who = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (lead["counsellor_id"],)) or actor
    try:
        target = _target(db, lead, who)
        if target["do_not_contact"]:
            return None
        if outcome in NOT_CONNECTED:
            r = W._send(db, who, target, ["callback_request"])
        elif stage == "visit_booked" and lead.get("visit_at"):
            r = W._send(db, who, target, ["visit_booked_direct"], {"when": fmt_ist(lead["visit_at"],
                                                                                    "%a %d %b, %I:%M %p")})
        elif stage == "lost" and outcome != "wrong_number":
            r = W._send(db, who, target, ["closed_thanks_direct"])
        elif outcome == "connected" and old_stage in ("new", "attempting"):
            r = W._send(db, who, target, ["academy_followup_direct"])
        else:
            return None
    except Exception:  # noqa: BLE001 — a message problem never stops the call being logged
        import logging
        logging.getLogger("teamos.academy").exception("academy whatsapp failed")
        return None
    if r.get("status") == "sent":
        T.add_activity(db, None, ENTITY, lead["id"], "system", f"WhatsApp sent: “{r['label']}”")
    return r


def add_note(db, actor, lead, body: str) -> None:
    _need(db, actor, "crm.log_activity")
    body = (body or "").strip()
    if not body:
        raise ValidationError({"body": "Write a note."})
    with db:
        T.add_activity(db, actor["id"], ENTITY, lead["id"], "note", body[:3000])
        T.tag_people(db, actor, body, f"/academy/leads/{lead['id']}", f"{lead.get('ref_code')} ({lead['full_name']})")


def timeline(db, lead_id: int) -> list[dict]:
    return db.all("SELECT a.*, u.full_name AS actor_name FROM activities a LEFT JOIN users u ON u.id = a.actor_id WHERE "
                  "a.entity_type = ? AND a.entity_id = ? ORDER BY a.at DESC, a.id DESC LIMIT 100", (ENTITY, lead_id))


# -- the call queue ------------------------------------------------------------------------------------------
def queue(db, user_id: int | None, limit: int = 60) -> list[dict]:
    """Who to call now, most important first, each with the reason."""
    now = now_utc()
    today_end = datetime.now(IST).replace(hour=23, minute=59, second=59).astimezone(now.tzinfo)
    today_start = datetime.now(IST).replace(hour=0, minute=0, second=0).astimezone(now.tzinfo)
    who = "l.counsellor_id = ? AND " if user_id else ""
    base = ("SELECT l.*, c.name AS course_name FROM academy_leads l LEFT JOIN academy_courses c ON c.id = l.course_id "
            "WHERE " + who + "l.stage IN (" + ",".join("?" * len(OPEN_STAGES)) + ")")
    params = ([user_id] if user_id else []) + list(OPEN_STAGES)
    rows = db.all(base, params)
    out = []
    for r in rows:
        nf, visit = r["next_follow_up_at"], r["visit_at"]
        if visit and to_iso(today_start) <= visit <= to_iso(today_end) and r["stage"] == "visit_booked":
            p, why = 0, f"Visit today at {fmt_ist(visit, '%I:%M %p')} — confirm they are coming"
        elif nf and nf < to_iso(now):
            p, why = 1, f"Follow-up overdue since {fmt_ist(nf, '%d %b, %I:%M %p')}"
        elif r["stage"] == "new" and not r["attempts"]:
            p, why = 2, "New lead — call within minutes, while they remember enquiring"
        elif nf and nf <= to_iso(today_end):
            p, why = 3, f"Follow-up today at {fmt_ist(nf, '%I:%M %p')}"
        elif r["stage"] == "slot_booked":
            p, why = 4, "Slot booked — confirm the joining date and the payment plan"
        elif r["temperature"] == "hot" and (r["last_contact_at"] or "") < to_iso(now - timedelta(days=2)):
            p, why = 5, "Hot lead, no contact for 2+ days — call before they go cold"
        else:
            continue
        r["priority"], r["why"] = p, why
        r["stage_label"] = STAGE_LABELS.get(r["stage"], r["stage"])
        out.append(r)
    out.sort(key=lambda x: (x["priority"], x["next_follow_up_at"] or "", -x["id"] if x["priority"] == 2 else 0))
    return out[:limit]


# -- enrolment and fees -------------------------------------------------------------------------------------
def enrol(db, actor, lead: dict, f) -> int:
    _need(db, actor, "crm.log_activity")
    bid = _int(f.get("batch_id"))
    b = db.one("SELECT * FROM academy_batches WHERE id = ?", (bid,)) if bid else None
    if not b:
        raise ValidationError({"batch_id": "Choose the batch."})
    fee = _money(f.get("fee_total")) or db.scalar("SELECT fee_total FROM academy_courses WHERE id = ?", (b["course_id"],))
    discount = _money(f.get("discount")) or 0
    joined = (f.get("joined_on") or "").strip()[:10] or datetime.now(IST).date().isoformat()
    now = now_iso()
    with db:
        eid = db.insert("academy_enrolments", {"lead_id": lead["id"], "batch_id": bid, "student_name": lead["full_name"],
                                               "nick_name": (f.get("nick_name") or "").strip()[:60] or None,
                                               "joined_on": joined, "fee_total": fee, "discount": discount,
                                               "status": "active", "created_by": actor["id"], "created_at": now,
                                               "updated_at": now})
        db.execute("UPDATE academy_payments SET enrolment_id = ? WHERE lead_id = ? AND enrolment_id IS NULL",
                   (eid, lead["id"]))
        db.update("academy_leads", lead["id"], {"stage": "enrolled", "batch_id": bid, "course_id": b["course_id"],
                                                "next_follow_up_at": None, "updated_at": now})
        T.cancel_open_tasks(db, actor["id"], ENTITY, lead["id"], "Enrolled")
        T.add_activity(db, actor["id"], ENTITY, lead["id"], "stage_change",
                       f"{STAGE_LABELS.get(lead['stage'])} → Enrolled in {b['name']}"
                       + (f" (fee {format_inr(fee)}" + (f", discount {format_inr(discount)}" if discount else "") + ")"
                          if fee else ""))
        amt = _money(f.get("amount"))
        if amt:
            _payment(db, actor, lead["id"], eid, amt, f.get("paid_on") or joined, f.get("mode"),
                     "registration" if not db.scalar("SELECT COUNT(*) FROM academy_payments WHERE lead_id = ?",
                                                     (lead["id"],)) else "instalment", f.get("reference"), None)
        audit.record(db, actor["id"], "academy.enrolled", ENTITY, lead["id"], {"batch": bid, "fee": fee})
    from . import wa_auto as W
    if W.enabled(db, W.STAGE) and lead.get("phone_normalized"):
        try:
            if is_seminar_course(db, b["course_id"]):       # a seminar seat: the confirmation with the date / time
                seminar_registered(db, eid)
                return eid
            who = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (lead["counsellor_id"],)) or actor
            r = W._send(db, who, _target(db, lead, who), ["enrolled_welcome_direct"])
            W.tell(r)
        except Exception:  # noqa: BLE001
            pass
    return eid


def _payment(db, actor, lead_id, enrolment_id, amount, paid_on, mode, kind, reference, note) -> int:
    pid = db.insert("academy_payments", {"lead_id": lead_id, "enrolment_id": enrolment_id, "kind": kind,
                                         "amount": int(amount), "paid_on": str(paid_on)[:10],
                                         "mode": mode if mode in dict(MODES) else "other",
                                         "reference": (reference or "").strip()[:80] or None,
                                         "note": (note or "").strip()[:200] or None,
                                         "received_by": actor["id"] if actor else None, "created_at": now_iso()})
    T.add_activity(db, actor["id"] if actor else None, ENTITY, lead_id, "note",
                   f"Payment received: {format_inr(amount)} ({kind}, {dict(MODES).get(mode, mode or 'other')})")
    return pid


def add_payment(db, actor, lead: dict, f) -> int:
    _need(db, actor, "crm.log_activity")
    amt = _money(f.get("amount"))
    if not amt or amt <= 0:
        raise ValidationError({"amount": "Enter the amount received."})
    paid_on = (f.get("paid_on") or "").strip()[:10] or datetime.now(IST).date().isoformat()
    kind = f.get("kind") if f.get("kind") in ("registration", "instalment", "other") else "instalment"
    eid = db.scalar("SELECT id FROM academy_enrolments WHERE lead_id = ? AND status <> 'dropped' ORDER BY id DESC "
                    "LIMIT 1", (lead["id"],))
    with db:
        pid = _payment(db, actor, lead["id"], eid, amt, paid_on, f.get("mode"), kind, f.get("reference"), f.get("note"))
        if kind == "registration" and lead["stage"] in ("new", "attempting", "counselling", "visit_booked", "visited",
                                                        "on_hold"):
            db.update("academy_leads", lead["id"], {"stage": "slot_booked", "slot_paid_at": paid_on, "updated_at": now_iso()})
            T.add_activity(db, actor["id"], ENTITY, lead["id"], "stage_change",
                           f"{STAGE_LABELS.get(lead['stage'])} → Slot booked (registration paid)")
        audit.record(db, actor["id"], "academy.payment", ENTITY, lead["id"], {"amount": amt, "kind": kind})
    return pid


def money_summary(db, lead_id: int) -> dict:
    e = db.one("SELECT * FROM academy_enrolments WHERE lead_id = ? AND status <> 'dropped' ORDER BY id DESC LIMIT 1",
               (lead_id,))
    paid = db.scalar("SELECT COALESCE(SUM(amount), 0) FROM academy_payments WHERE lead_id = ?", (lead_id,)) or 0
    payable = ((e["fee_total"] or 0) - (e["discount"] or 0)) if e and e["fee_total"] else None
    return {"enrolment": e, "paid": paid, "payable": payable,
            "due": (payable - paid) if payable is not None else None,
            "payments": db.all("SELECT p.*, u.full_name AS by_name FROM academy_payments p LEFT JOIN users u ON "
                               "u.id = p.received_by WHERE p.lead_id = ? ORDER BY p.paid_on DESC, p.id DESC", (lead_id,))}


def batch_roster(db, batch_id: int) -> list[dict]:
    rows = db.all("SELECT e.*, l.phone_normalized, l.ref_code, l.id AS lead_id, (SELECT COALESCE(SUM(amount), 0) FROM "
                  "academy_payments p WHERE p.lead_id = e.lead_id) AS paid FROM academy_enrolments e JOIN academy_leads "
                  "l ON l.id = e.lead_id WHERE e.batch_id = ? ORDER BY e.student_name", (batch_id,))
    for r in rows:
        payable = ((r["fee_total"] or 0) - (r["discount"] or 0)) if r["fee_total"] else None
        r["due"] = (payable - r["paid"]) if payable is not None else None
    return rows


# -- the dashboard ----------------------------------------------------------------------------------------
def dashboard(db, user_id: int | None = None, days: int = 30) -> dict:
    since = to_iso(now_utc() - timedelta(days=days))
    t0 = to_iso(datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0))
    mine = " AND l.counsellor_id = ?" if user_id else ""
    up = [user_id] if user_id else []

    def scalar(sql, *p):
        return db.scalar(sql, (*p, *up)) or 0
    calls_today = scalar("SELECT COUNT(*) FROM activities a JOIN academy_leads l ON l.id = a.entity_id WHERE "
                         "a.entity_type = 'academy_lead' AND a.kind = 'call' AND a.at >= ?" + mine, t0)
    connected_today = scalar("SELECT COUNT(*) FROM activities a JOIN academy_leads l ON l.id = a.entity_id WHERE "
                             "a.entity_type = 'academy_lead' AND a.kind = 'call' AND a.call_outcome = 'connected' AND "
                             "a.at >= ?" + mine, t0)
    funnel = {k: 0 for k in FUNNEL}
    for r in db.all("SELECT stage, COUNT(*) AS n FROM academy_leads l WHERE 1 = 1" + mine + " GROUP BY stage", up):
        funnel[r["stage"]] = r["n"]
    collected = db.scalar("SELECT COALESCE(SUM(p.amount), 0) FROM academy_payments p JOIN academy_leads l ON l.id = "
                          "p.lead_id WHERE p.paid_on >= ?" + mine, (since[:10], *up)) or 0
    by_source = db.all("SELECT COALESCE(source, 'unknown') AS source, COUNT(*) AS leads, SUM(CASE WHEN stage IN "
                       "('slot_booked', 'enrolled') THEN 1 ELSE 0 END) AS won, SUM(CASE WHEN stage = 'lost' THEN 1 "
                       "ELSE 0 END) AS lost FROM academy_leads l WHERE 1 = 1" + mine + " GROUP BY COALESCE(source, "
                       "'unknown') ORDER BY leads DESC", up)
    for r in by_source:
        r["rate"] = round(100 * (r["won"] or 0) / r["leads"]) if r["leads"] else 0
    team = db.all("SELECT u.id, u.full_name, SUM(CASE WHEN l.stage IN ('new','attempting','counselling','visit_booked',"
                  "'visited','slot_booked','on_hold') THEN 1 ELSE 0 END) AS open_leads, SUM(CASE WHEN l.stage = "
                  "'enrolled' THEN 1 ELSE 0 END) AS enrolled, SUM(CASE WHEN l.next_follow_up_at < ? AND l.stage IN "
                  "('new','attempting','counselling','visit_booked','visited','slot_booked','on_hold') THEN 1 ELSE 0 "
                  "END) AS overdue FROM academy_leads l JOIN users u ON u.id = l.counsellor_id GROUP BY u.id, "
                  "u.full_name ORDER BY open_leads DESC", (now_iso(),)) if not user_id else []
    reasons = db.all("SELECT COALESCE(lost_reason, 'Not recorded') AS reason, COUNT(*) AS n FROM academy_leads l WHERE "
                     "stage = 'lost'" + mine + " GROUP BY COALESCE(lost_reason, 'Not recorded') ORDER BY n DESC LIMIT 6",
                     up)
    return {"calls_today": calls_today, "connected_today": connected_today,
            "connect_rate": round(100 * connected_today / calls_today) if calls_today else None,
            "funnel": funnel, "enrolled": funnel.get("enrolled", 0), "collected": collected, "by_source": by_source,
            "team": team, "lost_reasons": reasons, "open": sum(funnel.get(k, 0) for k in OPEN_STAGES if k in funnel),
            "due_payments": _due_total(db)}


def _due_total(db) -> int:
    rows = db.all("SELECT e.fee_total, e.discount, (SELECT COALESCE(SUM(amount), 0) FROM academy_payments p WHERE "
                  "p.lead_id = e.lead_id) AS paid FROM academy_enrolments e WHERE e.status = 'active' AND e.fee_total "
                  "IS NOT NULL")
    return sum(max((r["fee_total"] or 0) - (r["discount"] or 0) - (r["paid"] or 0), 0) for r in rows)


# -- seminars / masterclasses ----------------------------------------------------------------------------------
# A seminar is an Academy course marked is_seminar; each batch is one session (date, start time, the live-class
# joining link and the payment link). WhatsApp enquiries become Academy leads on that course; paying = enrolling in
# the batch. Automatic messages (all with the counsellor's own number): confirmation on registration, a reminder the
# day before and ~2 hours before (with the joining link), and a thank-you with the e-certificate and device offer.
SEMINAR = {"name": "Online Masterclass: Mummy Mask Facial, EMS Microcurrent Fingers & Dark Circles Treatment",
           "short_name": "Masterclass", "fee": 499,
           "pitch": "Live online class by Zion Beauty Solutions & Academy\nMummy Mask Facial: instant brightening, "
                    "detox & tightening, collagen\nEMS Microcurrent Fingers: non-invasive face lift, defines contours\n"
                    "Dark Circles Treatment: less dark circles & puffiness, brighter eyes\nLive demo, doubt clearing, "
                    "e-certificate\nStudents get the devices at the best price\nNow ₹499 (regular ₹1,999)",
           "date": "2026-12-15", "time": "14:00",                      # IST
           "join_link": "https://chat.whatsapp.com/Fcy91DfKUcdIknCIj3QddQ?s=cl&p=a&iam=2",   # the masterclass WhatsApp group: only for people who paid
           "pay_link": "https://payments.cashfree.com/forms/zionseminar"}
SEMINAR_REMIND_H = (2,)            # one reminder, 2 hours before the start (with the joining link)
SEMINAR_THANKS_AFTER_H = 3          # the thank-you goes this long after the start (in working hours)


def ensure_seminar(db) -> int:
    """The current masterclass as a course + its batch (made once; an admin's edits are kept). Returns course id."""
    ensure_courses(db)
    cid = db.scalar("SELECT id FROM academy_courses WHERE is_seminar = 1 ORDER BY id DESC LIMIT 1")
    if cid:
        return cid
    now = now_iso()
    with db:
        cid = db.insert("academy_courses", {"name": SEMINAR["name"], "short_name": SEMINAR["short_name"],
                                            "duration_days": 1, "fee_total": SEMINAR["fee"],
                                            "registration_fee": SEMINAR["fee"], "pitch": SEMINAR["pitch"],
                                            "is_active": 1, "is_seminar": 1, "created_at": now, "updated_at": now,
                                            "position": (db.scalar("SELECT MAX(position) FROM academy_courses") or 0)
                                            + 1})
        d = SEMINAR["date"]
        db.insert("academy_batches", {"course_id": cid, "name": "15 Dec · 2 PM · Live online", "start_date": d,
                                      "end_date": d, "timing": "2:00 PM, live online",
                                      "starts_at": to_iso(datetime.fromisoformat(f"{d}T{SEMINAR['time']}:00+05:30")),
                                      "status": "upcoming", "pay_link": SEMINAR["pay_link"],
                                      "join_link": SEMINAR["join_link"], "created_at": now, "updated_at": now})
    return cid


def is_seminar_course(db, course_id) -> bool:
    return bool(course_id and db.scalar("SELECT is_seminar FROM academy_courses WHERE id = ?", (course_id,)))


def next_seminar(db, course_id: int | None = None) -> dict | None:
    """The next upcoming seminar session (of this course, or any), with its course's fee."""
    today = datetime.now(IST).date().isoformat()
    return db.one("SELECT b.*, c.name AS course_name, c.fee_total FROM academy_batches b JOIN academy_courses c ON "
                  "c.id = b.course_id WHERE c.is_seminar = 1 AND c.is_active = 1 AND b.status IN ('upcoming', "
                  "'running') AND (b.start_date IS NULL OR b.start_date >= ?)" + (" AND c.id = ?" if course_id else "")
                  + " ORDER BY COALESCE(b.start_date, '9999'), b.id LIMIT 1", (today, course_id) if course_id
                  else (today,))


def seminar_start(b: dict) -> datetime | None:
    """When the session starts (UTC), if its time is known."""
    if b.get("starts_at"):
        return datetime.fromisoformat(b["starts_at"].replace("Z", "+00:00"))
    return None


def seminar_when(b: dict | None) -> str:
    """'Tue 15 Dec, 11:00 AM' — or 'Tue 15 Dec' while the time is not set."""
    if not b:
        return "the date we share with you"
    st = seminar_start(b)
    if st:
        return fmt_ist(to_iso(st), "%a %d %b, %I:%M %p")
    if b.get("start_date"):
        return datetime.fromisoformat(b["start_date"]).strftime("%a %d %b")
    return "the date we share with you"


def seminar_sessions(db) -> list[dict]:
    """The upcoming sessions of the current seminar (one course, one or more days)."""
    b = next_seminar(db)
    if not b:
        return []
    today = datetime.now(IST).date().isoformat()
    return db.all("SELECT * FROM academy_batches WHERE course_id = ? AND status IN ('upcoming', 'running') AND "
                  "(start_date IS NULL OR start_date >= ?) ORDER BY COALESCE(start_date, '9999'), id",
                  (b["course_id"], today))


def seminar_dates(db) -> str:
    """'Tue 15 Dec, 11:00 AM' for one session; '15, 16 or 17 Dec (choose your day)' for several."""
    rows = seminar_sessions(db)
    if len(rows) <= 1:
        return seminar_when(rows[0]) if rows else "15th December"
    days = [datetime.fromisoformat(r["start_date"]) for r in rows if r.get("start_date")]
    if not days:
        return seminar_when(rows[0])
    if len({d.strftime("%b %Y") for d in days}) == 1:
        nums = [str(d.day) for d in days]
        txt = (", ".join(nums[:-1]) + " or " + nums[-1]) + days[0].strftime(" %b")
    else:
        parts = [d.strftime("%d %b").lstrip("0") for d in days]
        txt = ", ".join(parts[:-1]) + " or " + parts[-1]
    return txt + " (choose your day)"


def seminar_vars(db) -> dict:
    """Placeholders for the WhatsApp seminar steps: {seminar_when} {seminar_fee} {seminar_register} (the payment
    link line, empty while no link is set)."""
    b = next_seminar(db)
    return {"seminar_when": seminar_dates(db),
            "seminar_fee": format_inr(b["fee_total"]) if b and b.get("fee_total") else "₹499",
            "seminar_register": f"👉 *Register & pay:* {b['pay_link']}\n" if b and b.get("pay_link") else "",
            "seminar_group": f"👥 *Join our masterclass WhatsApp group:* {b['join_link']}\n"
            if b and (b.get("join_link") or "").startswith("https://chat.whatsapp.com/") else "",
            "seminar_pay": (b or {}).get("pay_link") or "", "seminar_group_link": (b or {}).get("join_link") or ""}


CAMPAIGN_DAYS = 5      # while a seminar is this close, the WhatsApp replies lead with it (ads are running)


def seminar_campaign(db) -> bool:
    """A seminar starts within CAMPAIGN_DAYS (and has not started): ad replies and unclear messages get the seminar.
    Switches itself off once the session has begun."""
    b = next_seminar(db)
    start = seminar_start(b) if b else None
    if not start:
        return False
    now = datetime.now(IST)
    return now < start <= now + timedelta(days=CAMPAIGN_DAYS)


def seminar_person(db, phone: str) -> bool:
    """This number asked about the seminar (an Academy learner on a seminar course)."""
    return bool(db.scalar("SELECT 1 FROM academy_leads l JOIN academy_courses c ON c.id = l.course_id WHERE "
                          "l.phone_normalized = ? AND c.is_seminar = 1", (phone,)))


def seminar_lead(db, conv: dict, profile_name: str | None, from_ad: str | None = None) -> int | None:
    """Someone asked about the seminar on WhatsApp: an Academy lead on the seminar course (once), first call within
    10 minutes. An existing learner keeps their record; the seminar interest is noted on it."""
    cid = ensure_seminar(db)
    existing = find_by_phone(db, conv["phone"])
    lid = existing["id"] if existing else lead_from_whatsapp(db, conv, profile_name, from_ad)
    if not lid:
        return None
    lead = db.one("SELECT * FROM academy_leads WHERE id = ?", (lid,))
    if not lead["course_id"] or not existing:
        db.update("academy_leads", lid, {"course_id": cid, "temperature": "hot", "updated_at": now_iso(),
                                         "source_detail": ("Click-to-WhatsApp ad: " + from_ad) if from_ad else
                                         "Asked about the seminar on WhatsApp"})
    if not db.scalar("SELECT COUNT(*) FROM activities WHERE entity_type = ? AND entity_id = ? AND body LIKE "
                     "'Seminar enquiry%'", (ENTITY, lid)):
        T.add_activity(db, None, ENTITY, lid, "system", "Seminar enquiry on WhatsApp — sent the masterclass details")
    if not existing:              # who they are is not known yet: Others → To sort carries the first call
        from . import lead_sort
        from .lead_digest import team_member
        if not team_member(db, conv["phone"]):
            iid = lead_sort.make(db, conv["phone"], profile_name, ("Seminar ad: " + from_ad) if from_ad else
                                 "Seminar enquiry on WhatsApp", owner_id=lead["counsellor_id"], academy_lead_id=lid)
            if iid:
                db.update("academy_leads", lid, {"next_follow_up_at": None})
                ref = db.scalar("SELECT ref_code FROM inquiries WHERE id = ?", (iid,))
                T.add_activity(db, None, ENTITY, lid, "system", f"First call and sorting: {ref} (Others → To sort)")
    return lid


def seminar_register_link(db, lead_id: int | None) -> str | None:
    """The payment link of the seminar this learner asked about (or the next one)."""
    lead = db.one("SELECT course_id FROM academy_leads WHERE id = ?", (lead_id,)) if lead_id else None
    cid = lead["course_id"] if lead and is_seminar_course(db, lead["course_id"]) else None
    b = next_seminar(db, cid) or next_seminar(db)
    return (b or {}).get("pay_link") or None


def _seminar_send(db, enrol: dict, keys: list[str], extra: dict) -> bool:
    from . import wa_auto as W
    lead = db.one("SELECT * FROM academy_leads WHERE id = ?", (enrol["lead_id"],))
    if not lead or not lead.get("phone_normalized"):
        return False
    who = db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (lead["counsellor_id"],)) or db.one(
        "SELECT * FROM users WHERE role = 'super_admin' AND is_active = 1 ORDER BY id LIMIT 1")
    if not who:
        return False
    target = _target(db, lead, who)
    if target["do_not_contact"]:
        return False
    r = W._send(db, who, target, keys, extra)
    if r.get("status") == "sent":
        T.add_activity(db, None, ENTITY, lead["id"], "system", f"WhatsApp sent: “{r['label']}”")
        return True
    return False


def _seminar_sent(db, lead_id: int, key: str, since: str) -> bool:
    """Was this seminar message already sent to the learner (since the given time)?"""
    return bool(db.scalar("SELECT COUNT(*) FROM activities WHERE entity_type = ? AND entity_id = ? AND at >= ? AND "
                          "body LIKE ?", (ENTITY, lead_id, since, f"%[{key}]%")))


def seminar_self_paid(db, lead_id: int) -> tuple[int | None, dict | None]:
    """They told us on WhatsApp that they paid: a seat in the next session (once), without the confirmation template
    (the joining link goes as a reply). Returns (enrolment id, session)."""
    lead = db.one("SELECT * FROM academy_leads WHERE id = ?", (lead_id,)) if lead_id else None
    b = next_seminar(db, (lead or {}).get("course_id"))
    if not lead or not b:
        return None, b
    have = db.scalar("SELECT id FROM academy_enrolments WHERE lead_id = ? AND batch_id = ? AND status IN "
                     "('active', 'completed')", (lead_id, b["id"]))
    if have:
        return have, b
    now = now_iso()
    with db:
        eid = db.insert("academy_enrolments", {"lead_id": lead_id, "batch_id": b["id"], "student_name": lead["full_name"],
                                               "joined_on": datetime.now(IST).date().isoformat(),
                                               "fee_total": db.scalar("SELECT fee_total FROM academy_courses WHERE id = ?",
                                                                      (b["course_id"],)), "discount": 0,
                                               "status": "active", "created_by": None, "created_at": now,
                                               "updated_at": now})
        db.update("academy_leads", lead_id, {"stage": "enrolled", "batch_id": b["id"], "course_id": b["course_id"],
                                             "next_follow_up_at": None, "updated_at": now})
        T.add_activity(db, None, ENTITY, lead_id, "stage_change", f"Seat booked in {b['name']} — they said on "
                       "WhatsApp that they paid (payment to be checked)")
    return eid, b


def seminar_registered(db, enrolment_id: int) -> bool:
    """Paid / enrolled in a seminar session: the confirmation with the date (and time, if set)."""
    e = db.one("SELECT e.*, b.start_date, b.starts_at, b.join_link FROM academy_enrolments e JOIN academy_batches b ON "
               "b.id = e.batch_id WHERE e.id = ?", (enrolment_id,))
    if not e:
        return False
    ok = _seminar_send(db, e, ["seminar_registered_direct"], {"when": seminar_when(e)})
    if ok:
        T.add_activity(db, None, ENTITY, e["lead_id"], "system", "[seminar_registered] seat confirmed on WhatsApp")
    return ok


def seminar_nudges(db, config=None) -> str:
    """Every 15 minutes: reminders before each seminar session (with the joining link) and the thank-you after.
    A missing joining link is flagged to the counsellors a day ahead instead of sending a reminder without it."""
    from . import automations as A
    if A.quiet_now(db, config):
        return "quiet hours"
    now = now_utc()
    sent = {"reminders": 0, "thanks": 0, "flagged": 0}
    rows = db.all("SELECT b.*, c.name AS course_name FROM academy_batches b JOIN academy_courses c ON c.id = "
                  "b.course_id WHERE c.is_seminar = 1 AND b.status IN ('upcoming', 'running') AND b.start_date >= ?",
                  ((now - timedelta(days=2)).date().isoformat(),))
    for b in rows:
        start = seminar_start(b) or datetime.fromisoformat(b["start_date"] + "T10:00:00+05:30")
        hours = (start - now).total_seconds() / 3600
        people = db.all("SELECT * FROM academy_enrolments WHERE batch_id = ? AND status IN ('active', 'completed')",
                        (b["id"],))
        if not people:
            continue
        since = to_iso(now - timedelta(days=3))
        for lead_h in SEMINAR_REMIND_H:
            key = f"seminar_reminder_{lead_h}h"
            if not (lead_h - 2 <= hours <= lead_h) or (lead_h == 2 and not seminar_start(b)):
                continue                       # the 2-hour reminder needs a known start time
            if not b.get("join_link"):
                flag = f"seminar_link_missing:{b['id']}:{lead_h}"
                if not db.scalar("SELECT key FROM automation_settings WHERE key = ?", (flag,)):
                    for u in {p_lead["counsellor_id"] for p_lead in db.all(
                            "SELECT counsellor_id FROM academy_leads WHERE id IN (" + ",".join("?" * len(people)) + ")",
                            [p["lead_id"] for p in people]) if p_lead["counsellor_id"]}:
                        T.notify(db, u, "assignment", f"Add the joining link for “{b['name']}” — the reminder "
                                 "WhatsApp waits for it", f"/academy/batches/{b['id']}")
                    db.insert("automation_settings", {"key": flag, "enabled": 0, "note": "seminar link missing",
                                                      "updated_at": now_iso()})
                    sent["flagged"] += 1
                continue
            for p in people:
                if _seminar_sent(db, p["lead_id"], key, since):
                    continue
                if _seminar_send(db, p, ["seminar_reminder_direct"], {"when": seminar_when(b),
                                                                       "link": b["join_link"]}):
                    T.add_activity(db, None, ENTITY, p["lead_id"], "system", f"[{key}] reminder sent")
                    sent["reminders"] += 1
        if -48 <= hours <= -SEMINAR_THANKS_AFTER_H:
            for p in people:
                if _seminar_sent(db, p["lead_id"], "seminar_thanks", since):
                    continue
                if _seminar_send(db, p, ["seminar_thanks_direct"], {}):
                    T.add_activity(db, None, ENTITY, p["lead_id"], "system", "[seminar_thanks] thank-you sent")
                    sent["thanks"] += 1
                    lead = db.one("SELECT * FROM academy_leads WHERE id = ?", (p["lead_id"],))
                    if lead and lead.get("counsellor_id"):   # the device offer and the next course: a call
                        T.create_task(db, None, title=f"Call {lead['full_name']} — attended the masterclass: offer "
                                      "the devices and our courses", assignee_id=lead["counsellor_id"],
                                      due_at=T.first_contact_due(60 * 18), task_type="call", priority="normal",
                                      entity_type=ENTITY, entity_id=lead["id"])
    return f"seminar reminders {sent['reminders']}, thank-yous {sent['thanks']}, missing links flagged {sent['flagged']}"
