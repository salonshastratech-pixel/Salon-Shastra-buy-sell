"""PRD v2 Phase 2 — tags on any lead (switch "lead_buckets_tags", off by default).

A tag is a short label the team chooses ("Seminar 14 Dec", "Kukatpally", "Needs loan"). It can sit on a salon owner,
buyer, academy learner, job seeker or an Others lead, and is added or removed in one tap from the chat's lead card.
Tags never message anyone; they are for finding and grouping people.
"""
from __future__ import annotations

import re

from flask import url_for

from ..permissions import user_can
from ..timeutil import now_iso
from . import tasks as T
from .errors import PermissionDenied, ValidationError

ETYPES = {"opportunity": "opportunities", "academy_lead": "academy_leads", "staff_candidate": "staff_candidates",
          "inquiry": "inquiries"}
COLORS = ["#c2410c", "#0f766e", "#7c3aed", "#b45309", "#1d4ed8", "#be185d", "#15803d", "#475569"]


def clean(name: str) -> str:
    name = re.sub(r"\s+", " ", (name or "").strip().lstrip("#"))[:40]
    if not name:
        raise ValidationError({"tag": "Type the tag."})
    return name


def all_tags(db) -> list[dict]:
    return db.all("SELECT t.*, (SELECT COUNT(*) FROM record_tags r WHERE r.tag_id = t.id) AS n FROM tags t "
                  "ORDER BY lower(t.name)")


def of(db, etype: str, eid: int) -> list[dict]:
    return db.all("SELECT t.id, t.name, t.color FROM record_tags r JOIN tags t ON t.id = r.tag_id WHERE r.entity_type = ? "
                  "AND r.entity_id = ? ORDER BY lower(t.name)", (etype, eid))


def _need(db, actor):
    if not user_can(db, actor, "crm.log_activity"):
        raise PermissionDenied("crm.log_activity")


def add(db, actor, etype: str, eid: int, name: str) -> dict:
    _need(db, actor)
    if etype not in ETYPES or not db.one(f"SELECT id FROM {ETYPES[etype]} WHERE id = ?", (eid,)):
        raise ValidationError({"tag": "Record not found."})
    name = clean(name)
    now = now_iso()
    with db:
        tag = db.one("SELECT * FROM tags WHERE lower(name) = lower(?)", (name,))
        if not tag:
            n = db.scalar("SELECT COUNT(*) FROM tags") or 0
            tid = db.insert("tags", {"name": name, "color": COLORS[n % len(COLORS)], "created_by": actor["id"],
                                     "created_at": now})
            tag = db.one("SELECT * FROM tags WHERE id = ?", (tid,))
        if not db.one("SELECT 1 FROM record_tags WHERE tag_id = ? AND entity_type = ? AND entity_id = ?",
                      (tag["id"], etype, eid)):
            db.insert("record_tags", {"tag_id": tag["id"], "entity_type": etype, "entity_id": eid,
                                      "created_by": actor["id"], "created_at": now})
            T.add_activity(db, actor["id"], etype, eid, "note", f"Tagged: {tag['name']}")
    return tag


def remove(db, actor, etype: str, eid: int, tag_id: int) -> None:
    _need(db, actor)
    tag = db.one("SELECT * FROM tags WHERE id = ?", (tag_id,))
    if not tag:
        return
    with db:
        if db.one("SELECT 1 FROM record_tags WHERE tag_id = ? AND entity_type = ? AND entity_id = ?", (tag_id, etype, eid)):
            db.execute("DELETE FROM record_tags WHERE tag_id = ? AND entity_type = ? AND entity_id = ?",
                       (tag_id, etype, eid))
            T.add_activity(db, actor["id"], etype, eid, "note", f"Tag removed: {tag['name']}")


def tagged(db, tag_id: int) -> list[dict]:
    """Everyone with this tag, whatever module they are in (newest first)."""
    from . import buckets as BK
    out = []
    for r in db.all("SELECT entity_type, entity_id FROM record_tags WHERE tag_id = ? ORDER BY id DESC LIMIT 500",
                    (tag_id,)):
        et, eid = r["entity_type"], r["entity_id"]
        if et == "opportunity":
            o = db.one("SELECT o.id, o.kind, o.ref_code, o.stage, o.lead_temperature AS temp, c.full_name, "
                       "c.phone_normalized AS phone FROM opportunities o JOIN contacts c ON c.id = o.contact_id "
                       "WHERE o.id = ?", (eid,))
            if o:
                typ = "buyer" if o["kind"] == "buyer" else "seller"
                out.append({**o, "type": typ, "url": url_for("buyers.detail" if typ == "buyer" else "sellers.detail",
                                                             opp_id=eid)})
        elif et == "academy_lead":
            a = db.one("SELECT id, ref_code, stage, temperature AS temp, full_name, phone_normalized AS phone FROM "
                       "academy_leads WHERE id = ?", (eid,))
            if a:
                out.append({**a, "type": "academy", "url": url_for("academy.lead", lead_id=eid)})
        elif et == "staff_candidate":
            s = db.one("SELECT id, ref_code, stage, temperature AS temp, full_name, phone_normalized AS phone FROM "
                       "staff_candidates WHERE id = ?", (eid,))
            if s:
                out.append({**s, "type": "staff", "url": url_for("staff.candidate", cid=eid)})
        elif et == "inquiry":
            q = db.one("SELECT id, ref_code, status AS stage, temperature AS temp, full_name, phone_normalized AS phone "
                       "FROM inquiries WHERE id = ?", (eid,))
            if q:
                out.append({**q, "type": "inquiry", "url": url_for("others.detail", iid=eid)})
    for x in out:
        x["bucket"] = BK.bucket(x["type"], x["stage"], x["temp"])
        x["type_label"] = BK.TYPE_LABEL[x["type"]]
    return out


def chat_phones_sql(tag_id: int) -> str:
    """SQL condition on conversations v: the person has this tag (for the inbox filter). tag_id is an int."""
    t = int(tag_id)
    return ("(v.phone IN (SELECT c.phone_normalized FROM record_tags r JOIN opportunities o ON o.id = r.entity_id JOIN "
            f"contacts c ON c.id = o.contact_id WHERE r.tag_id = {t} AND r.entity_type = 'opportunity') OR v.phone IN "
            "(SELECT a.phone_normalized FROM record_tags r JOIN academy_leads a ON a.id = r.entity_id WHERE r.tag_id = "
            f"{t} AND r.entity_type = 'academy_lead') OR v.phone IN (SELECT s.phone_normalized FROM record_tags r JOIN "
            f"staff_candidates s ON s.id = r.entity_id WHERE r.tag_id = {t} AND r.entity_type = 'staff_candidate') OR "
            "v.phone IN (SELECT i.phone_normalized FROM record_tags r JOIN inquiries i ON i.id = r.entity_id WHERE "
            f"r.tag_id = {t} AND r.entity_type = 'inquiry'))")
