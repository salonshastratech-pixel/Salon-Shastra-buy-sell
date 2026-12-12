"""Service requests: WhatsApp enquiries that are not sellers, investors, learners or job seekers — salons that need
staff, salons that want help, ChairPe, and anything else. Each one goes to the person set for its topic
(routing.py), with a call task within 10 minutes; answers from the WhatsApp questions are kept on it."""
from __future__ import annotations

from .. import audit
from ..permissions import user_can
from ..timeutil import now_iso
from . import tasks as T
from .errors import PermissionDenied, ValidationError

ENTITY = "service_request"
KINDS = {"hire": "Staff for a salon", "salon_help": "Help for a salon", "chairpe": "ChairPe", "other": "Other enquiry"}
PREFIX = {"hire": "ST", "salon_help": "SH", "chairpe": "CP", "other": "OT"}
STATUSES = [("new", "New"), ("contacted", "Contacted"), ("in_progress", "In progress"), ("won", "Done / won"),
            ("closed", "Closed")]
STATUS_LABELS = dict(STATUSES)
OPEN = ("new", "contacted", "in_progress")
PLACEHOLDER_NAMES = {"whatsapp enquiry", ""}


def find(db, phone: str, kind: str | None = None) -> dict | None:
    """The latest open request from this number (of this kind)."""
    if not phone:
        return None
    return db.one("SELECT * FROM service_requests WHERE phone_normalized = ? AND status IN ('new', 'contacted', "
                  "'in_progress')" + (" AND kind = ?" if kind else "") + " ORDER BY id DESC LIMIT 1",
                  (phone, kind) if kind else (phone,))


def bits(db, phone: str, kind: str | None = None) -> dict | None:
    """The request shaped like an inquiry for the WhatsApp flows."""
    r = find(db, phone, kind)
    if not r:
        return None
    return {"_entity": ENTITY, "id": r["id"], "kind": r["kind"], "owner_id": r["owner_id"],
            "full_name": r["full_name"], "phone_normalized": r["phone_normalized"], "city": r.get("city")}


def create_from_whatsapp(db, conv: dict, kind: str, profile_name: str | None, from_ad: str | None = None) -> int:
    """A new request of this kind for this number (once while one is open), to the person set for the topic."""
    from . import routing
    kind = kind if kind in KINDS else "other"
    existing = find(db, conv["phone"], kind)
    if existing:
        return existing["id"]
    owner = routing.owner_for(db, kind) or routing.chosen(db, kind) or db.scalar(
        "SELECT id FROM users WHERE role = 'super_admin' AND is_active = 1 ORDER BY id LIMIT 1")
    name = (profile_name or "").strip()[:80] or "WhatsApp enquiry"
    now = now_iso()
    rid = db.insert("service_requests", {"kind": kind, "full_name": name, "phone_normalized": conv["phone"],
                                         "status": "new", "owner_id": owner, "source": "meta_ad" if from_ad else
                                         "whatsapp", "source_detail": ("Click-to-WhatsApp ad: " + from_ad) if from_ad
                                         else "WhatsApp chat", "created_at": now, "updated_at": now})
    db.update("service_requests", rid, {"ref_code": f"{PREFIX[kind]}-{rid:05d}"})
    T.add_activity(db, None, ENTITY, rid, "system", f"{KINDS[kind]} — new on WhatsApp")
    if owner:
        T.create_task(db, None, title=f"Call {name} — {KINDS[kind].lower()} (WhatsApp)", assignee_id=owner,
                      due_at=T.first_contact_due(10), task_type="call", priority="high", entity_type=ENTITY,
                      entity_id=rid)
        from .team_alerts import new_lead
        new_lead(db, owner, name, KINDS[kind].lower(), "WhatsApp ad" if from_ad else "WhatsApp",
                 f"/others/requests/{rid}")
        if conv.get("id"):
            db.execute("UPDATE conversations SET assigned_to = COALESCE(assigned_to, ?) WHERE id = ?",
                       (owner, conv["id"]))
    return rid


def save_field(db, ref: dict, field: str, answer: str) -> list[str]:
    """A WhatsApp answer into the request's own fields (where still empty). Returns what was saved."""
    r = db.one("SELECT * FROM service_requests WHERE id = ?", (ref["id"],))
    if not r:
        return []
    upd, saved = {}, []
    if field == "name" and (r["full_name"] or "").lower() in PLACEHOLDER_NAMES:
        upd["full_name"], _ = answer[:80], saved.append("Name")
    elif field == "salon_name":
        name, _, area = answer.partition(",")
        if not r["salon_name"]:
            upd["salon_name"], _ = name.strip()[:120], saved.append("Salon name")
        if area.strip() and not r["area"]:
            upd["area"], _ = area.strip()[:120], saved.append("Area")
    elif field in ("area", "city") and not r[field]:
        upd[field], _ = answer[:120], saved.append(field.title())
    elif field == "need":
        upd["need"] = ((r["need"] + " · ") if r["need"] else "") + answer[:500]
        saved.append("What they need")
    if upd:
        upd["updated_at"] = now_iso()
        db.update("service_requests", r["id"], upd)
    return saved


# -- the list and one request ------------------------------------------------------------------------------------
def search(db, args) -> list[dict]:
    w, p = [], []
    kind, status, owner = args.get("kind"), args.get("status") or "open", args.get("owner")
    if kind in KINDS:
        w.append("r.kind = ?"), p.append(kind)
    if status == "open":
        w.append("r.status IN ('new', 'contacted', 'in_progress')")
    elif status in STATUS_LABELS:
        w.append("r.status = ?"), p.append(status)
    if (owner or "").isdigit():
        w.append("r.owner_id = ?"), p.append(int(owner))
    rows = db.all("SELECT r.*, u.full_name AS owner_name FROM service_requests r LEFT JOIN users u ON u.id = r.owner_id"
                  + (" WHERE " + " AND ".join(w) if w else "") + " ORDER BY r.id DESC LIMIT 300", p)
    for r in rows:
        r["kind_label"], r["status_label"] = KINDS.get(r["kind"], r["kind"]), STATUS_LABELS.get(r["status"])
    return rows


def counts(db) -> dict:
    return {r["kind"]: r["n"] for r in db.all("SELECT kind, COUNT(*) AS n FROM service_requests WHERE status IN "
                                               "('new', 'contacted', 'in_progress') GROUP BY kind")}


def load(db, rid: int) -> dict | None:
    r = db.one("SELECT r.*, u.full_name AS owner_name FROM service_requests r LEFT JOIN users u ON u.id = r.owner_id "
               "WHERE r.id = ?", (rid,))
    if r:
        r["kind_label"], r["status_label"] = KINDS.get(r["kind"], r["kind"]), STATUS_LABELS.get(r["status"])
    return r


def update(db, actor, rid: int, f) -> None:
    """Status, owner, details and a note — from the request page."""
    if not user_can(db, actor, "crm.log_activity"):
        raise PermissionDenied("crm.log_activity")
    r = load(db, rid)
    if not r:
        raise ValidationError("Request not found.")
    upd = {}
    for k in ("full_name", "salon_name", "area", "city", "need"):
        if k in f:
            upd[k] = (f.get(k) or "").strip()[:500] or (r["full_name"] if k == "full_name" else None)
    st = f.get("status")
    if st in STATUS_LABELS and st != r["status"]:
        upd["status"] = st
    own = f.get("owner_id") or ""
    if own.isdigit() and int(own) != r["owner_id"]:
        upd["owner_id"] = int(own)
    note = (f.get("note") or "").strip()
    with db:
        if upd:
            upd["updated_at"] = now_iso()
            db.update("service_requests", rid, upd)
        if "status" in upd:
            T.add_activity(db, actor["id"], ENTITY, rid, "stage_change",
                           f"{STATUS_LABELS[r['status']]} → {STATUS_LABELS[upd['status']]}")
            if upd["status"] in ("won", "closed"):
                T.cancel_open_tasks(db, actor["id"], ENTITY, rid, STATUS_LABELS[upd["status"]])
        if "owner_id" in upd:
            T.add_activity(db, actor["id"], ENTITY, rid, "system", "Handed to " + (db.scalar(
                "SELECT full_name FROM users WHERE id = ?", (upd["owner_id"],)) or "someone"))
        if note:
            T.add_activity(db, actor["id"], ENTITY, rid, "note", note[:3000])
        audit.record(db, actor["id"], "request.updated", ENTITY, rid, {k: v for k, v in upd.items()
                                                                      if k != "updated_at"})


def timeline(db, rid: int) -> list[dict]:
    return db.all("SELECT a.*, u.full_name AS actor_name FROM activities a LEFT JOIN users u ON u.id = a.actor_id WHERE "
                  "a.entity_type = ? AND a.entity_id = ? ORDER BY a.at DESC, a.id DESC LIMIT 100", (ENTITY, rid))
