"""Others → "To sort": new leads whose type is not known yet.

People who write on WhatsApp — the seminar ads most of all — can be salon owners, beauticians, students, investors or
job seekers. TeamOS does not guess any more: each one becomes a "New lead — to sort" (LD-…) in Others, with a first
call on the owner's list. What they say on WhatsApp fills the lead's fields as it arrives (what they asked about,
language, course, city, whether they say they paid…). After the call the team sorts the lead with one button:
Salon owner, Buyer / investor, Job seeker or Academy student. The record is made there with everything known so far;
this lead is marked "Sorted" and links to it.
"""
from __future__ import annotations

import json
import re

from .. import audit
from ..timeutil import now_iso
from . import inquiries as Q
from . import tasks as T

ENTITY = "inquiry"
DEFAULT_TEXT = re.compile(r"^(hello! )?can i get more info on this\??$", re.I)

# -- reading what they wrote ---------------------------------------------------------------------------------------
ASKED = [
    ("Fee / cost", r"\b(fees?|cost|price|how much|entha|enta|amount|charges?|499|1999|rate)\b"),
    ("Date / timing", r"\b(date|dates|timing|time|when|eppudu|start|starts|starting|schedule)\b"),
    ("Language", r"telugu|tilugu|telgu|hindi|english|kannada|tamil|urdu|language|bhasha"),
    ("Recordings", r"record|recorded|video"),
    ("Kit", r"\bkit\b"),
    ("Certificate", r"certific"),
    ("How to pay", r"phone ?pay|phonepe|gpay|google pay|\bupi\b|how to (register|pay)|payment form|register"),
    ("Asked for a call", r"call me|\bcl me|please call|talk to a counsellor|call cheyandi|phone cheyandi|call back"),
]
LANGS = [("Telugu", r"telugu|tilugu|telgu|telugulo|tilugulo"), ("Hindi", r"hindi"), ("English", r"english"),
         ("Kannada", r"kannada"), ("Tamil", r"tamil"), ("Urdu", r"urdu")]
COURSES = [("Nails", r"\bnails?\b|nail art|nail extension"), ("Magic finger", r"magic finger"),
           ("Bridal makeup", r"bridal"), ("Makeup", r"\bmake ?up\b"), ("Hair", r"\bhair\b|haircut|keratin"),
           ("Facials / skin", r"facial|skin"), ("Mehendi", r"mehe?ndi"), ("Lashes / brows", r"lash|brow")]
WANTS = [("Seminar / workshop", r"seminar|workshop|register now|masterclass"),
         ("Course / training", r"other courses|course details|\bcourse\b|class|training|learn"),
         ("A salon job", r"\bjob\b|vacancy|work in (a|your) salon"),
         ("Sell their salon", r"sell (my|our) salon|salon for sale"),
         ("Buy / invest in a salon", r"invest|buy a salon|franchise"),
         ("Staff for their salon", r"need staff|staff required|hiring")]
PAID = re.compile(r"payment of .{0,20}successful|i'?ve paid|i have paid|payment (is )?done|\bpaid\b", re.I)
NOT_PAID = re.compile(r"not paid|didn'?t pay|not yet paid", re.I)
PLACE = re.compile(r"\b(?:state|city|place|from|area|location|town|district|village)\s*[-:–]?\s*([a-z][a-z .]{2,30})",
                   re.I)
TOWNS = ["Hyderabad", "Secunderabad", "Warangal", "Karimnagar", "Nizamabad", "Khammam", "Nalgonda", "Mahbubnagar",
         "Vijayawada", "Visakhapatnam", "Vizag", "Guntur", "Nellore", "Kurnool", "Anantapur", "Anantpur", "Tirupati",
         "Kadapa", "Rajahmundry", "Kakinada", "Ongole", "Eluru", "Chittoor", "Srikakulam", "Vizianagaram",
         "Bangalore", "Bengaluru", "Chennai", "Mumbai", "Pune"]
SALON_NAME = re.compile(r"salon|parlou?r|studio|beauty|makeover|spa\b|academy|zone|lounge|unisex", re.I)
ARTIST_NAME = re.compile(r"make ?up|artist|beautician|mua\b|nail", re.I)


def read(text: str) -> dict:
    """What one WhatsApp message tells us, in the lead's own fields (only what is clear)."""
    t = (text or "").strip()
    low = t.lower()
    out: dict = {}
    if not t or DEFAULT_TEXT.match(low):
        return out
    asked = [label for label, rx in ASKED if re.search(rx, low)]
    if asked:
        out["asked_about"] = asked
    langs = [name for name, rx in LANGS if re.search(rx, low)]
    if len(langs) == 1:
        out["language"] = langs[0]
    courses = [name for name, rx in COURSES if re.search(rx, low)]
    if courses:
        out["course_interest"] = ", ".join(courses)
    wants = [label for label, rx in WANTS if re.search(rx, low)]
    if wants:
        out["wants"] = wants
    if PAID.search(low) and not NOT_PAID.search(low):
        out["seminar_paid"] = "Says paid — check the payment"
    town = next((tw for tw in TOWNS if re.search(rf"\b{tw.lower()}\b", low)), None)
    if not town:
        m = PLACE.search(t)
        if m and len(m.group(1).split()) <= 3:
            town = m.group(1).strip().title()
    if town:
        out["_city"] = {"Anantpur": "Anantapur", "Vizag": "Visakhapatnam", "Bangalore": "Bengaluru"}.get(town, town)
    return out


def from_name(profile_name: str | None) -> dict:
    """A WhatsApp name like "Renuka Beauty Parlour" is a business: a likely salon owner (the call confirms)."""
    name = (profile_name or "").strip()
    if SALON_NAME.search(name):
        return {"who": "Salon / parlour owner", "business_name": name[:80]}
    if ARTIST_NAME.search(name):
        return {"who": "Freelance / home beautician"}
    return {}


# -- the lead ------------------------------------------------------------------------------------------------------
def open_lead(db, phone: str | None) -> dict | None:
    if not phone:
        return None
    r = db.one("SELECT * FROM inquiries WHERE kind = 'lead' AND phone_normalized = ? AND status IN (%s) "
               "ORDER BY id DESC LIMIT 1" % ",".join("?" * len(Q.OPEN_STATUSES)), (phone, *Q.OPEN_STATUSES))
    if r:
        r["a"] = Q.answers_of(r)
    return r


def _summary_cols(ans: dict) -> dict:
    s = Q.SUMMARY["lead"]
    return {"interest": Q.show(ans.get(s[0])) or None, "experience": Q.show(ans.get(s[1])) or None,
            "budget_or_salary": Q.show(ans.get(s[2])) or None, "join_when": Q.show(ans.get(s[3])) or None}


def make(db, phone: str, profile_name: str | None, came_from: str, owner_id: int | None = None,
         academy_lead_id: int | None = None, at: str | None = None, due_minutes: int = 10) -> int | None:
    """A "to sort" lead for this number (once while one is open), with a first call on the owner's list."""
    have = open_lead(db, phone)
    if have:
        if academy_lead_id and not have["a"].get("_academy_lead_id"):     # the seminar enquiry came after the chat
            a = {**have["a"], "_academy_lead_id": academy_lead_id}
            if "Seminar / workshop" not in (a.get("wants") or []):
                a["wants"] = list(a.get("wants") or []) + ["Seminar / workshop"]
            db.execute("UPDATE inquiries SET answers = ?, interest = ?, temperature = 'hot' WHERE id = ?",
                       (json.dumps(a, ensure_ascii=False), Q.show(a["wants"]), have["id"]))
        return have["id"]
    from .progress import round_robin
    admin = db.one("SELECT * FROM users WHERE role = 'super_admin' AND is_active = 1 ORDER BY id LIMIT 1")
    if not admin:
        return None
    owner = owner_id or round_robin(db, "seller") or admin["id"]
    name = re.sub(r"[^\w .&'()-]", "", (profile_name or "").strip())[:80].strip(" .") or "WhatsApp enquiry"
    ans = {**from_name(profile_name), "came_from": came_from[:120]}
    if re.search(r"seminar", came_from, re.I):
        ans["wants"] = ["Seminar / workshop"]
    if academy_lead_id:
        ans["_academy_lead_id"] = academy_lead_id
    now = now_iso()
    iid = db.insert("inquiries", {"kind": "lead", "full_name": name, "phone_normalized": phone, "source": "whatsapp",
                                  "answers": json.dumps(ans, ensure_ascii=False), **_summary_cols(ans),
                                  "temperature": "hot" if academy_lead_id else "warm", "status": "new",
                                  "owner_id": owner, "created_by": None, "created_at": at or now, "updated_at": now})
    db.execute("UPDATE inquiries SET ref_code = ? WHERE id = ?", (f"LD-{iid:05d}", iid))
    T.add_activity(db, None, ENTITY, iid, "system", f"New lead from WhatsApp — {came_from}. Call, then sort it "
                   "(salon owner, buyer, job or academy).")
    if "who" in ans:
        T.add_activity(db, None, ENTITY, iid, "system", f"Their WhatsApp name “{profile_name}” looks like a business "
                       f"— marked “{ans['who']}” for now; confirm on the call.")
    T.create_task(db, None, title=f"Call {name} and sort this lead (WhatsApp)", assignee_id=owner,
                  due_at=T.first_contact_due(due_minutes), task_type="call", priority="high", entity_type=ENTITY,
                  entity_id=iid)
    from .team_alerts import new_lead
    new_lead(db, owner, name, "new lead to sort", "WhatsApp", f"/others/{iid}")
    return iid


def fill(db, phone: str | None, text: str, profile_name: str | None = None, at: str | None = None) -> list[str]:
    """A WhatsApp message from someone with an open "to sort" lead: its fields get what the message makes clear.
    Never overwrites what the team filled; lists only grow. Returns the labels saved."""
    lead = open_lead(db, phone)
    if not lead:
        return []
    got = read(text)
    if not got:
        return []
    ans = dict(lead["a"])
    labels = {k: lbl for _s, qs in Q.LEAD_QUESTIONS for k, lbl, *_r in qs}
    saved = []
    for key, val in got.items():
        if key == "_city":
            if not lead.get("city"):
                db.execute("UPDATE inquiries SET city = ? WHERE id = ?", (val, lead["id"]))
                saved.append(f"City: {val}")
            continue
        old = ans.get(key)
        if isinstance(val, list):
            merged = list(old or []) + [v for v in val if v not in (old or [])]
            if merged != list(old or []):
                ans[key] = merged
                saved.append(f"{labels[key]}: {', '.join(v for v in val if v not in (old or []))}")
        elif key == "course_interest" and old:
            extra = [c for c in val.split(", ") if c not in old]
            if extra:
                ans[key] = old + ", " + ", ".join(extra)
                saved.append(f"{labels[key]}: {', '.join(extra)}")
        elif old in (None, "", []):
            ans[key] = val
            saved.append(f"{labels[key]}: {val}")
    if not saved:
        return []
    temp = "hot" if "Asked for a call" in (got.get("asked_about") or []) or got.get("seminar_paid") else None
    db.execute("UPDATE inquiries SET answers = ?, interest = ?, experience = ?, budget_or_salary = ?, join_when = ?, "
               "temperature = COALESCE(?, temperature), updated_at = ? WHERE id = ?",
               (json.dumps(ans, ensure_ascii=False), *_summary_cols(ans).values(), temp, now_iso(), lead["id"]))
    T.add_activity(db, None, ENTITY, lead["id"], "data_update", "From WhatsApp — " + "; ".join(saved)
                   + f" (“{(text or '')[:120]}”)")
    if got.get("seminar_paid") and not _seat_booked(db, ans):
        T.create_task(db, None, title=f"{lead['full_name']} says they paid for the seminar — check the payment and "
                      "book the seat", assignee_id=lead["owner_id"], due_at=T.first_contact_due(30), task_type="call",
                      priority="high", entity_type=ENTITY, entity_id=lead["id"])
    return saved


def _seat_booked(db, ans: dict) -> bool:
    lid = ans.get("_academy_lead_id")
    return bool(lid and db.scalar("SELECT COUNT(*) FROM academy_enrolments WHERE lead_id = ? AND status IN "
                                  "('active', 'completed')", (lid,)))


# -- sorting ---------------------------------------------------------------------------------------------------------
SORT_TO = {"seller": "Salon owner", "buyer": "Buyer / investor", "job": "Job seeker", "academy": "Academy student"}


def what_we_know(inq: dict) -> str:
    a = inq.get("a") or Q.answers_of(inq)
    bits = [f"{lbl}: {Q.show(a.get(k))}" for _s, qs in Q.LEAD_QUESTIONS for k, lbl, *_r in qs
            if a.get(k) not in (None, "", [])]
    if inq.get("city"):
        bits.append(f"City: {inq['city']}")
    if inq.get("notes"):
        bits.append(f"Remarks: {inq['notes']}")
    return "; ".join(bits)


def sort(db, actor, inq: dict, to: str, note: str = "") -> str:
    """Make the record where this lead belongs (or link the one that exists) and mark the lead "Sorted".
    Returns the link of the record."""
    from .errors import ValidationError
    Q._need(db, actor, "crm.create")
    if inq["kind"] != "lead":
        raise ValidationError("Only new leads are sorted.")
    if to not in SORT_TO:
        raise ValidationError("Choose what this lead is.")
    if inq["status"] == "sorted":
        raise ValidationError("This lead is already sorted.")
    a = Q.answers_of(inq)
    phone = inq["phone_normalized"]
    conv = db.one("SELECT * FROM conversations WHERE phone = ?", (phone,)) if phone else None
    conv = conv or {"id": None, "phone": phone}
    with db:
        if to in ("seller", "buyer"):
            link = _to_opportunity(db, actor, inq, a, to, conv)
        elif to == "academy":
            from . import academy as AC
            lid = a.get("_academy_lead_id") or AC.lead_from_whatsapp(db, conv, inq["full_name"], None)
            if not lid:
                raise ValidationError("Could not make the Academy record.")
            db.execute("UPDATE academy_leads SET next_follow_up_at = COALESCE(next_follow_up_at, ?), updated_at = ? "
                       "WHERE id = ?", (T.first_contact_due(24 * 60), now_iso(), lid))
            link, etype, eid = f"/academy/leads/{lid}", "academy_lead", lid
            T.add_activity(db, actor["id"], etype, eid, "note", f"Sorted from {inq['ref_code']} as an Academy student. "
                           + what_we_know(inq))
        else:
            from . import staff as ST
            cid = ST.from_whatsapp(db, conv, inq["full_name"], None)
            if not cid:
                raise ValidationError("Could not make the Staff record.")
            link = f"/staff/candidates/{cid}"
            T.add_activity(db, actor["id"], "staff_candidate", cid, "note",
                           f"Sorted from {inq['ref_code']} as a job seeker. " + what_we_know(inq))
        a["_moved_to"] = link
        a["_sorted_as"] = to
        db.execute("UPDATE inquiries SET status = 'sorted', answers = ?, updated_at = ? WHERE id = ?",
                   (json.dumps(a, ensure_ascii=False), now_iso(), inq["id"]))
        db.execute("UPDATE tasks SET status = 'done', outcome = ?, completed_at = ?, updated_at = ? WHERE "
                   "entity_type = ? AND entity_id = ? AND status = 'open'",
                   (f"Sorted as {SORT_TO[to]}", now_iso(), now_iso(), ENTITY, inq["id"]))
        T.add_activity(db, actor["id"], ENTITY, inq["id"], "note", f"Sorted as {SORT_TO[to]} → {link}"
                       + (f" · {note.strip()[:500]}" if note and note.strip() else ""))
        audit.record(db, actor["id"], "inquiry.sorted", ENTITY, inq["id"], {"to": to, "link": link})
    return link


def _to_opportunity(db, actor, inq, a, to, conv) -> str:
    """A salon-owner or buyer record (or the one this number already has), with everything known so far."""
    from .errors import ValidationError
    have = db.one("SELECT o.id, o.kind FROM opportunities o JOIN contacts c ON c.id = o.contact_id WHERE "
                  "(c.phone_normalized = ? OR c.alt_phone_normalized = ?) AND o.kind = ? ORDER BY o.id DESC LIMIT 1",
                  (inq["phone_normalized"], inq["phone_normalized"], to))
    if have:
        opp_id = have["id"]
    else:
        base = {"full_name": inq["full_name"], "phone": (inq["phone_normalized"] or "")[-10:], "source": "whatsapp",
                "source_note": f"Sorted from {inq['ref_code']}", "consent_contact": "1",
                "owner_id": str(inq["owner_id"] or actor["id"])}
        if to == "seller":
            from . import sellers as S
            base.update({"salon_name": a.get("business_name") or "Salon name not given",
                         "city": inq.get("city") or "City not given", "locality": inq.get("locality") or "Area not given"})
            res = S.create_lead(db, actor, base, dedupe_decision="new_flagged", first_task_due=T.first_contact_due(60))
        else:
            from . import buyers as B
            base.update({"city": inq.get("city") or "City not given"})
            res = B.create_lead(db, actor, base, dedupe_decision="new_flagged", first_task_due=T.first_contact_due(60))
        opp_id = res.get("opportunity_id")
        if not opp_id:
            raise ValidationError("Could not make the record: " + "; ".join(
                str(v) for v in (res.get("errors") or {}).values()) if isinstance(res, dict) else "")
        cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (opp_id,))
        if conv.get("id"):
            db.execute("UPDATE conversations SET contact_id = COALESCE(contact_id, ?) WHERE id = ?", (cid, conv["id"]))
    T.add_activity(db, actor["id"], "opportunity", opp_id, "note",
                   f"Sorted from {inq['ref_code']} as {SORT_TO[to].lower()}. " + what_we_know(inq))
    return f"/{'sellers' if to == 'seller' else 'buyers'}/{opp_id}"


# -- the seminar leads already in the Academy ------------------------------------------------------------------------
def seminar_backfill(db, since: str) -> int:
    """Seminar enquiries since `since` that have no "to sort" lead yet: one each, filled from their WhatsApp chat."""
    rows = db.all("SELECT l.* FROM academy_leads l JOIN academy_courses c ON c.id = l.course_id WHERE c.is_seminar = 1 "
                  "AND l.created_at >= ? AND l.phone_normalized IS NOT NULL ORDER BY l.created_at", (since,))
    made = 0
    for lead in rows:
        if db.scalar("SELECT COUNT(*) FROM inquiries WHERE kind = 'lead' AND phone_normalized = ?",
                     (lead["phone_normalized"],)):
            continue
        from .lead_digest import team_member
        if team_member(db, lead["phone_normalized"]):
            continue                                   # a team member testing the seminar flow
        iid = make(db, lead["phone_normalized"], lead["full_name"], lead.get("source_detail") or "Seminar enquiry",
                   owner_id=lead["counsellor_id"], academy_lead_id=lead["id"], at=lead["created_at"], due_minutes=30)
        if not iid:
            continue
        made += 1
        conv = db.one("SELECT id FROM conversations WHERE phone = ?", (lead["phone_normalized"],))
        for m in db.all("SELECT body FROM messages WHERE conversation_id = ? AND direction = 'in' ORDER BY id",
                        (conv["id"],)) if conv else []:
            fill(db, lead["phone_normalized"], m["body"] or "")
        if _seat_booked(db, {"_academy_lead_id": lead["id"]}):
            r = open_lead(db, lead["phone_normalized"])
            if r:
                r["a"]["seminar_paid"] = "Paid — seat booked"
                db.execute("UPDATE inquiries SET answers = ?, join_when = ? WHERE id = ?",
                           (json.dumps(r["a"], ensure_ascii=False), "Paid — seat booked", r["id"]))
    return made

