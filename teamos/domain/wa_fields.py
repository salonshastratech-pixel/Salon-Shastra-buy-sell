"""What a prospect tells us on WhatsApp goes into the same fields the team uses — never only a note.

* Investors / buyers: city (contact), preferred areas (Requirements → preferred localities), budget (Hard maximum
  ALL-IN), timeline (Wants to buy within).
* Salon owners: salon name, area, city (the salon), expected price (Approximate asking price), timeline (Sale timeline).
* Job seekers / academy: role or course, experience, when they can join (the inquiry's summary).

A field the team already filled is never overwritten: the answer is then kept as a note for them to review. Every
saved value is written with its source ("whatsapp", declared by the prospect) and logged on the record's timeline.
"""
from __future__ import annotations

import re

from ..timeutil import now_iso
from .common import format_inr

PLACEHOLDERS = {"", "whatsapp enquiry", "whatsapp contact", "salon name not given", "city not given", "area not given"}
MONEY = re.compile(r"(\d+(?:[.,]\d+)?)\s*(lakhs?|lacs?|l\b|cr\b|crores?|k\b|thousand)?", re.I)


def empty(v) -> bool:
    return str(v or "").strip().lower() in PLACEHOLDERS


def money(text: str) -> int | None:
    """'40 lakh', '₹ 25L', 'around 1.2 cr', '3500000' -> rupees."""
    for num, unit in MONEY.findall((text or "").replace(",", "")):
        n = float(num)
        u = (unit or "").lower()
        mult = 1e5 if u.startswith(("l", "lac")) else 1e7 if u.startswith(("cr", "crore")) else \
            1e3 if u in ("k", "thousand") else 1
        if mult == 1 and n < 1000:
            mult = 1e5                                    # "40" on its own in a budget answer means 40 lakh
        val = int(n * mult)
        if 10_000 <= val <= 500_000_000:
            return val
    return None


def timeline(text: str, kind: str) -> str | None:
    t = (text or "").lower()
    if re.search(r"explor|not sure|later|no hurry|no rush|year|dont know|don't know|thinking", t):
        return "later" if kind == "buyer" else "no_rush"
    if re.search(r"immediate|now|asap|this week|this month|urgent|1 month|one month|30 days|next week", t):
        return "30d" if kind == "buyer" else "immediate"
    if re.search(r"(2|3|two|three)\s*month|90 days|quarter", t):
        return "90d" if kind == "buyer" else "within_3m"
    if re.search(r"(4|5|6|four|five|six)\s*month|180 days|half", t):
        return "180d" if kind == "buyer" else "3_6m"
    if re.search(r"(7|8|9|10|11|12)\s*month|next year", t):
        return "later" if kind == "buyer" else "6_12m"
    return None


def save(db, opp: dict | None, inq: dict | None, field: str, answer: str, owner: dict | None) -> list[str]:
    """Put the answer into the record's own fields where they are still empty. Returns what was saved (labels)."""
    if opp:
        return _opp(db, opp, field, answer, owner)
    if inq and inq.get("_entity") == "academy_lead":
        return _academy(db, inq, field, answer)
    if inq and inq.get("_entity") == "staff_candidate":
        return _staff(db, inq, field, answer)
    if inq and inq.get("_entity") == "service_request":
        from . import requests as RQ
        return RQ.save_field(db, inq, field, answer)
    if inq:
        return _inquiry(db, inq, field, answer)
    return []


def _staff(db, ref, field, answer) -> list[str]:
    from . import staff as ST
    c = db.one("SELECT * FROM staff_candidates WHERE id = ?", (ref["id"],))
    upd, saved = {}, []
    if field == "name" and c["full_name"] in ("Job seeker", "WhatsApp job seeker", "WhatsApp enquiry"):
        upd["full_name"], _ = answer[:120], saved.append("Name")
    elif field in ("city", "area") and empty(c.get("current_location")):
        upd.update(ST.clean({"current_location": answer}))
        saved.append("Location")
    elif field == "job_role" and empty(c.get("role")):
        upd.update(ST.clean({"role_text": answer}))
        saved.append("Role")
    elif field == "experience":
        got = ST.clean({"experience_years": answer, "current_location": answer.split(",")[-1] if "," in answer
                        else ""})
        if got.get("experience_years") is not None and c.get("experience_years") is None:
            upd["experience_years"] = got["experience_years"]
            saved.append("Experience")
        if got.get("current_location") and empty(c.get("current_location")):
            upd.update({k: got[k] for k in ("current_location", "area", "city") if k in got})
            saved.append("Location")
    elif field == "salary" and not c.get("expected_salary"):
        m = ST.money(answer)
        if m:
            upd["expected_salary"], _ = m, saved.append("Expected salary")
    if upd:
        upd["updated_at"] = now_iso()
        db.update("staff_candidates", c["id"], upd)
    return saved


def _academy(db, ref, field, answer) -> list[str]:
    from . import academy as AC
    lead = db.one("SELECT * FROM academy_leads WHERE id = ?", (ref["id"],))
    upd, saved = {}, []
    if field == "name" and (empty(lead["full_name"]) or lead["full_name"] in ("Academy enquiry", "WhatsApp enquiry")):
        upd["full_name"], _ = answer[:120], saved.append("Name")
    elif field in ("city", "area") and empty(lead.get("city")):
        upd["city"], _ = answer.split(",")[0].strip()[:80], saved.append("City")
    elif field == "course" and not lead.get("course_id"):
        upd["course_text"] = answer[:120]
        cid = AC.course_for_text(db, answer)
        if cid:
            upd["course_id"] = cid
        saved.append("Course")
    elif field == "experience" and empty(lead.get("experience")):
        upd["experience"], _ = answer[:120], saved.append("Experience")
    elif field == "timeline" and empty(lead.get("batch_text")):
        upd["batch_text"], _ = answer[:80], saved.append("Wants to join")
    if upd:
        upd["updated_at"] = now_iso()
        db.update("academy_leads", lead["id"], upd)
    return saved


def _opp(db, opp, field, answer, owner) -> list[str]:
    saved = []
    now = now_iso()
    c = db.one("SELECT * FROM contacts WHERE id = ?", (opp["contact_id"],))
    biz = db.one("SELECT * FROM salon_businesses WHERE id = ?", (opp["business_id"],)) if opp.get("business_id") else None
    area, _sep, rest = answer.partition(",")
    area, rest = area.strip()[:80], rest.strip()[:80]
    if field == "name" and empty(c["full_name"]):
        db.update("contacts", c["id"], {"full_name": answer[:120], "updated_at": now})
        saved.append("Name")
    elif field == "salon_name" and biz and empty(biz["name"]):
        db.update("salon_businesses", biz["id"], {"name": answer[:120], "updated_at": now})
        saved.append("Salon name")
    elif field == "city":
        if biz and empty(biz["city"]):
            db.update("salon_businesses", biz["id"], {"city": answer[:80], "updated_at": now})
            saved.append("Salon city")
        if empty(c["city"]):
            db.update("contacts", c["id"], {"city": answer[:80], "updated_at": now})
            saved.append("City")
    elif field == "area":
        if opp["kind"] == "seller":
            if biz and empty(biz["locality"]):
                upd = {"locality": area, "updated_at": now}
                if rest and empty(biz["city"]):
                    upd["city"] = rest
                db.update("salon_businesses", biz["id"], upd)
                saved.append("Salon area")
        else:
            saved += _buyer_areas(db, opp, c, answer, owner)
        if empty(c["locality"]):
            db.update("contacts", c["id"], {"locality": area, "updated_at": now})
    elif field in ("budget", "asking_price"):
        val = money(answer)
        if val:
            key = "all_in_max" if opp["kind"] == "buyer" else "asking_price"
            if _set_record_field(db, opp, key, val, owner):
                saved.append(("Budget (all-in max) " if key == "all_in_max" else "Asking price ") + format_inr(val))
    elif field == "timeline":
        val = timeline(answer, opp["kind"])
        if val:
            key = "purchase_window" if opp["kind"] == "buyer" else "sale_timeline"
            if _set_record_field(db, opp, key, val, owner):
                saved.append("Timeline")
    return saved


def _link(db, opp: dict) -> dict:
    """The record with its requirements (buyer) / listing (seller) ids."""
    if opp["kind"] == "buyer":
        mid = db.scalar("SELECT id FROM buyer_mandates WHERE opportunity_id = ?", (opp["id"],))
        return {**opp, "mandate_id": mid}
    lid = db.scalar("SELECT id FROM seller_listings WHERE opportunity_id = ?", (opp["id"],))
    return {**opp, "listing_id": lid}


def _set_record_field(db, opp, key, val, owner) -> bool:
    """Only into an empty field, through the record's own update path (provenance + change log)."""
    opp = _link(db, opp)
    if opp["kind"] == "buyer":
        from . import buyers as B
        m = B.load_mandate(db, opp["mandate_id"]) if opp.get("mandate_id") else None
        if not m or m.get(key) not in (None, ""):
            return False
        return bool(B._apply_values(db, owner["id"] if owner else None, m["id"], {key: (val, "value")},
                                    source="whatsapp", evidence="buyer_declared"))
    from . import sellers as S
    if not opp.get("listing_id"):
        return False
    listing = S.load_listing(db, opp["listing_id"])
    if not listing or listing.get(key) not in (None, "") or not owner:
        return False
    return bool(S._apply_values(db, owner, listing["id"], {key: (val, "value")}, source="whatsapp"))


def _buyer_areas(db, opp, contact, answer, owner) -> list[str]:
    """'Kondapur, Gachibowli' -> preferred localities on the buyer's requirements (up to 3, never duplicated)."""
    from . import buyers as B
    from .errors import ValidationError
    opp = _link(db, opp)
    if not opp.get("mandate_id") or not owner:
        return []
    city = contact["city"] if not empty(contact["city"]) else "Hyderabad"
    full = B.load(db, opp["id"])
    added = []
    for loc in [x.strip() for x in re.split(r",|/| and |&", answer) if x.strip()][:3]:
        if len(loc) < 3 or len(loc) > 60:
            continue
        try:
            B.add_locality(db, owner, full, "preferred", city, loc.title(), note="Said on WhatsApp")
            added.append(loc.title())
        except ValidationError:
            continue                                       # already listed (or excluded): left as it is
        except Exception:  # noqa: BLE001 — a field problem never stops the conversation
            continue
    return ["Preferred areas: " + ", ".join(added)] if added else []


def _inquiry(db, inq, field, answer) -> list[str]:
    upd, saved = {}, []
    if field == "name" and empty(inq["full_name"]):
        upd["full_name"], _ = answer[:120], saved.append("Name")
    elif field == "city" and empty(inq.get("city")):
        upd["city"], _ = answer[:80], saved.append("City")
    elif field == "area" and empty(inq.get("locality")):
        upd["locality"], _ = answer.split(",")[0].strip()[:80], saved.append("Area")
    elif field in ("job_role", "course") and empty(inq.get("interest")):
        upd["interest"], _ = answer[:120], saved.append("Role" if inq["kind"] == "job" else "Course")
    elif field == "experience" and empty(inq.get("experience")):
        upd["experience"], _ = answer[:120], saved.append("Experience")
    elif field == "timeline" and empty(inq.get("join_when")):
        upd["join_when"], _ = answer[:80], saved.append("Can join")
    if upd:
        upd["updated_at"] = now_iso()
        db.update("inquiries", inq["id"], upd)
    return saved
