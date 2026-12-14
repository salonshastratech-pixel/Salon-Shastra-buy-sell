"""The live lead card beside a chat (PRD v2, Phase 1 — behind the "inbox_workspace_v2" switch).

Finds the person's record in whichever module they live in (salon owner, buyer, academy, job seeker, Others / to-sort,
service request) and lets the team do the daily job from the chat: log the call, set hot / warm / cold and sort a new
lead. Every action goes through the module's own domain function, so the rules (next step required, WhatsApp after a
call, consent) stay exactly the same as on the record page. Nothing here sends WhatsApp by itself.
"""
from __future__ import annotations

from flask import url_for

from ..timeutil import now_iso, parse_local_input
from . import tasks as T
from .errors import ValidationError

TEMPS = [("hot", "🔥 Hot"), ("warm", "Warm"), ("cold", "Cold")]
OPEN_INQ = ("new", "contacted", "screened", "interview", "counselled", "demo", "on_hold")


def _records(db, conv: dict) -> list[dict]:
    from . import chat_tools as CT
    recs = CT.person(db, conv)
    for q in db.all("SELECT i.id, i.ref_code, i.kind, i.status, i.interest, i.temperature, u.full_name AS owner "
                    "FROM inquiries i LEFT JOIN users u ON u.id = i.owner_id WHERE i.phone_normalized = ? "
                    "ORDER BY i.id DESC LIMIT 3", (conv["phone"],)):
        from . import inquiries as Q
        rec = {"etype": "inquiry", "id": q["id"], "ref": q["ref_code"], "stage": q["status"], "owner": q["owner"],
               "kind": Q.KINDS.get(q["kind"], q["kind"]), "what": q["interest"], "inq_kind": q["kind"],
               "url": url_for("others.detail", iid=q["id"])}
        rec["task"] = db.one("SELECT t.title, t.due_at, u.full_name AS who FROM tasks t LEFT JOIN users u ON u.id = "
                             "t.assignee_id WHERE t.entity_type = 'inquiry' AND t.entity_id = ? AND t.status = 'open' "
                             "ORDER BY t.due_at LIMIT 1", (q["id"],))
        rec["notes"] = db.all("SELECT a.body, a.at, u.full_name AS who FROM activities a LEFT JOIN users u ON u.id = "
                              "a.actor_id WHERE a.entity_type = 'inquiry' AND a.entity_id = ? AND a.kind IN "
                              "('note', 'call') ORDER BY a.at DESC LIMIT 3", (q["id"],))
        recs.append(rec)
    return recs


def _is_open(db, rec: dict) -> bool:
    from . import buyers as B
    from . import sellers as S
    st = rec.get("stage") or ""
    if rec["etype"] == "opportunity":
        return st not in (B.CLOSED_STAGES if rec["kind"] == "Buyer" else S.CLOSED_STAGES)
    if rec["etype"] == "academy_lead":
        from . import academy as AC
        return st in AC.OPEN_STAGES
    if rec["etype"] == "staff_candidate":
        from . import staff as ST
        return st in ST.OPEN_STAGES
    if rec["etype"] == "inquiry":
        return st in OPEN_INQ
    return st not in ("done", "closed", "cancelled")


def _stage_label(rec: dict) -> str:
    st = rec.get("stage") or ""
    if rec["etype"] == "opportunity":
        from . import buyers as B
        from . import sellers as S
        return (B.STAGE_LABELS if rec["kind"] == "Buyer" else S.STAGE_LABELS).get(st, st.replace("_", " "))
    if rec["etype"] == "academy_lead":
        from . import academy as AC
        return AC.STAGE_LABELS.get(st, st)
    if rec["etype"] == "staff_candidate":
        from . import staff as ST
        return ST.STAGE_LABELS.get(st, st)
    if rec["etype"] == "inquiry":
        from . import inquiries as Q
        return Q.status_label(rec.get("inq_kind") or "lead", st)
    return st.replace("_", " ")


def _outcomes(rec: dict) -> list[tuple[str, str]]:
    if rec["etype"] == "opportunity":
        return T.CALL_OUTCOMES
    if rec["etype"] == "academy_lead":
        from . import academy as AC
        return AC.OUTCOMES
    if rec["etype"] == "staff_candidate":
        from . import staff as ST
        return ST.OUTCOMES
    if rec["etype"] == "inquiry":
        return [("connected", "Connected"), ("no_answer", "Not answering"), ("busy", "Busy / call back"),
                ("switched_off", "Switched off"), ("wrong_number", "Wrong number")]
    return []


_TEMP_SQL = {"opportunity": ("opportunities", "lead_temperature"), "academy_lead": ("academy_leads", "temperature"),
             "staff_candidate": ("staff_candidates", "temperature"), "inquiry": ("inquiries", "temperature")}


def card(db, conv: dict) -> dict:
    """{'main': the record to work on (or None), 'others': the rest, 'linked_opp': id}. The record linked to this chat
    comes first, then any open record (newest first), then a closed one."""
    recs = _records(db, conv)
    linked = db.scalar("SELECT opportunity_id FROM conversation_links WHERE conversation_id = ? ORDER BY linked_at "
                       "DESC LIMIT 1", (conv["id"],))
    for r in recs:
        r["open"] = _is_open(db, r)
        r["stage_label"] = _stage_label(r)
        r["outcomes"] = _outcomes(r)
        r["can_call"] = bool(r["outcomes"]) and r["open"]
        t = _TEMP_SQL.get(r["etype"])
        r["temp"] = db.scalar(f"SELECT {t[1]} FROM {t[0]} WHERE id = ?", (r["id"],)) if t else None
        r["can_temp"] = bool(t) and r["open"]
        r["to_sort"] = r["etype"] == "inquiry" and r.get("inq_kind") == "lead" and r["open"]
        r["tasks"] = db.all("SELECT t.id, t.title, t.due_at, t.priority, u.full_name AS who FROM tasks t LEFT JOIN "
                            "users u ON u.id = t.assignee_id WHERE t.entity_type = ? AND t.entity_id = ? AND t.status = "
                            "'open' ORDER BY t.due_at LIMIT 3", (r["etype"], r["id"]))
        r["overdue"] = any(t["due_at"] and t["due_at"] < now_iso() for t in r["tasks"])
        r["is_buyer"] = r["kind"] == "Buyer"
        from . import features as FT
        if FT.is_on(db, "lead_buckets_tags"):
            from . import buckets as BK
            from . import tags as TG
            r["bucket"] = BK.bucket(BK.type_of(r["etype"], r["kind"]) or "", r["stage"], r["temp"])
            r["tags"] = TG.of(db, r["etype"], r["id"])
            r["can_lose"] = r["open"] and r["etype"] in ("opportunity", "inquiry")
    ranked = sorted(recs, key=lambda r: (0 if (r["etype"] == "opportunity" and r["id"] == linked) else 1,
                                         0 if r["open"] else 1, 0 if not r["to_sort"] else 1))
    return {"main": ranked[0] if ranked else None, "others": ranked[1:], "linked_opp": linked}


def _load(db, etype: str, rid: int) -> dict:
    """The record as its own module loads it (salon owners / buyers carry their listing / requirement too)."""
    if etype == "opportunity":
        kind = db.scalar("SELECT kind FROM opportunities WHERE id = ?", (rid,))
        from . import buyers as B
        from . import sellers as S
        row = (B if kind == "buyer" else S).load(db, rid) if kind else None
        if not row:
            raise ValidationError({"record": "That record was not found."})
        return row
    table = {"opportunity": "opportunities", "academy_lead": "academy_leads", "staff_candidate": "staff_candidates",
             "inquiry": "inquiries"}.get(etype)
    row = db.one(f"SELECT * FROM {table} WHERE id = ?", (rid,)) if table else None
    if not row:
        raise ValidationError({"record": "That record was not found."})
    return row


def belongs(db, conv: dict, etype: str, rid: int) -> bool:
    """Only a record of this chat's own number may be changed from this chat."""
    return any(r["etype"] == etype and r["id"] == rid for r in _records(db, conv))


def log_call(db, actor, conv: dict, etype: str, rid: int, f) -> list:
    """Logs the call through the record's own module. Returns the automatic-WhatsApp results to show."""
    if not belongs(db, conv, etype, rid):
        raise ValidationError({"record": "That record isn't this person's."})
    row = _load(db, etype, rid)
    outcome = f.get("outcome") or ""
    note = (f.get("note") or "").strip()
    due = f.get("next_due") or ""
    nxt = (f.get("next_title") or "").strip()
    from . import wa_auto as W
    if etype == "opportunity":
        from . import buyers as B
        from . import sellers as S
        mod = B if row["kind"] == "buyer" else S
        if nxt and not due:
            raise ValidationError({"next_due": "Choose when the next step is due."})
        if due and not nxt:
            nxt = "Call back"
        task = int(f["complete_task_id"]) if (f.get("complete_task_id") or "").isdigit() else None
        mod.log_call(db, actor, row, outcome, note, task, nxt or None, parse_local_input(due))
        res = W.after_call(db, actor, rid, outcome)
        return res if isinstance(res, list) else [res]
    if etype in ("academy_lead", "staff_candidate"):
        from . import academy as AC
        from . import staff as ST
        mod = AC if etype == "academy_lead" else ST
        data = {"outcome": outcome, "note": note, "next_follow_up_at": due,
                "lost_reason": (f.get("lost_reason") or "").strip() or (note[:120] if note else "")}
        r = mod.log_call(db, actor, row, data)
        return [r.get("whatsapp") or {}]
    if etype == "inquiry":
        if outcome not in dict(_outcomes({"etype": "inquiry"})):
            raise ValidationError({"outcome": "Choose how the call went."})
        from . import inquiries as Q
        label = dict(_outcomes({"etype": "inquiry"}))[outcome]
        status = row["status"]
        if outcome == "connected" and status == "new":
            status = "contacted"
        Q.log(db, actor, Q.load(db, rid), {"note": f"Call: {label}" + (f" — {note}" if note else ""), "was_call": "1",
                                            "status": status, "follow_up_due": due,
                                            "follow_up_title": nxt or "Call back"})
        return []
    raise ValidationError({"record": "Calls for this record are logged on its own page."})


def mark_lost(db, actor, conv: dict, etype: str, rid: int, reason: str) -> None:
    """Bucket "Lost" from the chat: closes the record through its own module (reason required)."""
    if not belongs(db, conv, etype, rid):
        raise ValidationError({"record": "That record isn't this person's."})
    reason = (reason or "").strip()[:300]
    if not reason:
        raise ValidationError({"reason": "Write why it is lost."})
    row = _load(db, etype, rid)
    if etype == "opportunity":
        from . import buyers as B
        from . import sellers as S
        (B if row["kind"] == "buyer" else S).change_stage(db, actor, row, "closed_lost", reason)
    elif etype == "inquiry":
        from . import inquiries as Q
        Q.log(db, actor, Q.load(db, rid), {"note": reason, "status": "not_interested"})
    else:
        raise ValidationError({"record": "For this record, log the call with the outcome on its own page."})


def set_temp(db, actor, conv: dict, etype: str, rid: int, temp: str) -> None:
    if not belongs(db, conv, etype, rid):
        raise ValidationError({"record": "That record isn't this person's."})
    if temp not in dict(TEMPS) and not (etype == "opportunity" and temp == "normal"):
        raise ValidationError({"temp": "Choose hot, warm or cold."})
    from ..permissions import user_can
    from .errors import PermissionDenied
    if not user_can(db, actor, "crm.log_activity"):
        raise PermissionDenied("crm.log_activity")
    table, col = _TEMP_SQL[etype]
    before = db.scalar(f"SELECT {col} FROM {table} WHERE id = ?", (rid,))
    if before == temp:
        return
    with db:
        db.execute(f"UPDATE {table} SET {col} = ?, updated_at = ? WHERE id = ?", (temp, now_iso(), rid))
        T.add_activity(db, actor["id"], etype, rid, "note",
                       f"Marked {dict(TEMPS).get(temp, temp).replace('🔥 ', '').lower()} (from the WhatsApp chat)")
