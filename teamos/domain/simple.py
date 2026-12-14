"""Simple mode — one way to work every lead (docs/SIMPLE_MODE_DESIGN_2026-12-15.md). Switch "simple_mode", off by default.

Salon owners, buyers, academy learners, job seekers and Others leads are shown and worked the same way: one list, one
page, 5 statuses (New · Talking · Interested · Done · Not interested), Call / WhatsApp / Form buttons, "what happened on
the call", notes, next call date and tags. Every action goes through the record's own module functions, so the rules
(next step, consent, the after-call WhatsApp, audit) are exactly those of the full record pages.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from urllib.parse import quote

from flask import url_for

from ..permissions import user_can
from ..timeutil import IST, now_iso, now_utc, parse_local_input, to_iso
from . import buckets as BK
from . import tasks as T
from .errors import PermissionDenied, ValidationError

# type → (etype used by tasks/activities/tags, table, stage col, temperature col, owner col, name / phone SQL)
TYPES = {
    "seller": ("opportunity", "Salon owner", "🏪"),
    "buyer": ("opportunity", "Buyer", "💼"),
    "academy": ("academy_lead", "Academy", "🎓"),
    "staff": ("staff_candidate", "Job seeker", "🧑‍🔧"),
    "inquiry": ("inquiry", "To sort", "🆕"),
}
# 5 statuses everybody uses (Telugu hints are a first draft for a native speaker on the team to check)
STATUSES = [("new", "New", "కొత్త", "🆕"), ("warm", "Talking", "మాట్లాడుతున్నాం", "📞"),
            ("hot", "Interested", "ఆసక్తి ఉంది", "🔥"), ("converted", "Done", "పూర్తైంది", "✅"),
            ("lost", "Not interested", "ఆసక్తి లేదు", "❌")]
STATUS = {k: {"label": lab, "te": te, "icon": ic} for k, lab, te, ic in STATUSES}
OUTCOMES = [("talked", "Talked", "మాట్లాడారు", "✅"), ("no_answer", "No answer", "ఎత్తలేదు", "📵"),
            ("busy", "Busy", "బిజీ", "⏳"), ("wrong_number", "Wrong number", "తప్పు నంబర్", "❌")]
WHEN = [("evening", "Today evening", "ఈ రోజు సాయంత్రం"), ("tomorrow", "Tomorrow", "రేపు"),
        ("3d", "In 3 days", "3 రోజుల్లో"), ("week", "Next week", "వచ్చే వారం")]
LOST_REASONS = ["Not interested", "Wrong number", "Already bought / joined elsewhere", "Too costly", "Not reachable"]

_SQL = {
    "seller": ("SELECT o.id, o.ref_code, o.stage, o.lead_temperature AS temp, c.full_name AS name, c.phone_normalized "
               "AS phone, o.primary_owner_id AS owner_id, u.full_name AS owner, o.source, o.created_at, o.updated_at, "
               "b.name AS what, (SELECT MIN(t.due_at) FROM tasks t WHERE t.entity_type = 'opportunity' AND t.entity_id "
               "= o.id AND t.status = 'open') AS next_at FROM opportunities o JOIN contacts c ON c.id = o.contact_id "
               "LEFT JOIN users u ON u.id = o.primary_owner_id LEFT JOIN salon_businesses b ON b.id = o.business_id "
               "WHERE o.kind = 'seller'", "o.stage", "o.lead_temperature", "o.primary_owner_id", "o"),
    "buyer": ("SELECT o.id, o.ref_code, o.stage, o.lead_temperature AS temp, c.full_name AS name, c.phone_normalized "
              "AS phone, o.primary_owner_id AS owner_id, u.full_name AS owner, o.source, o.created_at, o.updated_at, "
              "NULL AS what, (SELECT MIN(t.due_at) FROM tasks t WHERE t.entity_type = 'opportunity' AND "
              "t.entity_id = o.id AND t.status = 'open') AS next_at FROM opportunities o JOIN contacts c ON c.id = "
              "o.contact_id LEFT JOIN users u ON u.id = o.primary_owner_id WHERE o.kind = 'buyer'", "o.stage",
              "o.lead_temperature", "o.primary_owner_id", "o"),
    "academy": ("SELECT a.id, a.ref_code, a.stage, a.temperature AS temp, a.full_name AS name, a.phone_normalized AS "
                "phone, a.counsellor_id AS owner_id, u.full_name AS owner, a.source, a.created_at, a.updated_at, "
                "a.city AS what, a.next_follow_up_at AS next_at FROM academy_leads a LEFT JOIN users u ON u.id = "
                "a.counsellor_id WHERE 1 = 1", "a.stage", "a.temperature", "a.counsellor_id", "a"),
    "staff": ("SELECT s.id, s.ref_code, s.stage, s.temperature AS temp, s.full_name AS name, s.phone_normalized AS "
              "phone, s.recruiter_id AS owner_id, u.full_name AS owner, s.source, s.created_at, s.updated_at, "
              "s.role_text AS what, s.next_follow_up_at AS next_at FROM staff_candidates s LEFT JOIN users u ON u.id = "
              "s.recruiter_id WHERE 1 = 1", "s.stage", "s.temperature", "s.recruiter_id", "s"),
    "inquiry": ("SELECT i.id, i.ref_code, i.status AS stage, i.temperature AS temp, i.full_name AS name, "
                "i.phone_normalized AS phone, i.owner_id, u.full_name AS owner, i.source, i.created_at, i.updated_at, "
                "i.interest AS what, (SELECT MIN(t.due_at) FROM tasks t WHERE t.entity_type = 'inquiry' AND t.entity_id "
                "= i.id AND t.status = 'open') AS next_at FROM inquiries i LEFT JOIN users u ON u.id = i.owner_id "
                "WHERE 1 = 1", "i.status", "i.temperature", "i.owner_id", "i"),
}
FULL_URL = {"seller": ("sellers.detail", "opp_id"), "buyer": ("buyers.detail", "opp_id"),
            "academy": ("academy.lead", "lead_id"), "staff": ("staff.candidate", "cid"), "inquiry": ("others.detail", "iid")}


def _eod() -> str:
    return to_iso(datetime.combine(datetime.now(IST).date(), datetime.max.time().replace(microsecond=0), IST))


def _decorate(r: dict, typ: str) -> dict:
    r["type"] = typ
    r["etype"], r["type_label"], r["type_icon"] = TYPES[typ]
    r["status"] = BK.bucket(typ, r["stage"], r["temp"]) or "converted"
    r["digits"] = "".join(ch for ch in (r.get("phone") or "") if ch.isdigit())
    r["due"] = bool(r.get("next_at") and r["next_at"] <= _eod() and r["status"] not in ("lost", "converted"))
    r["overdue"] = bool(r.get("next_at") and r["next_at"] < now_iso() and r["status"] not in ("lost", "converted"))
    ep, arg = FULL_URL[typ]
    r["full_url"] = url_for(ep, **{arg: r["id"]})
    r["url"] = url_for("simple.lead", typ=typ, rid=r["id"])
    return r


def leads(db, user, f) -> tuple[list[dict], dict]:
    """The one list. f: view (today/new/warm/hot/lost/converted/all), type, tag, q, who (me / all / user id)."""
    view = f.get("view") or "today"
    who = f.get("who") or ("all" if user_can(db, user, "users.manage") else "me")
    types = [f.get("type")] if f.get("type") in TYPES else list(TYPES)
    tag = f.get("tag", type=int) if hasattr(f, "getlist") else None
    q = (f.get("q") or "").strip().lower()
    eod = _eod()
    rows, counts = [], {k: 0 for k in ("today", "new", "warm", "hot", "lost", "converted", "all")}
    for typ in types:
        sql, sc, tc, oc, al = _SQL[typ]
        case = BK.case_sql(typ, sc, tc)
        where, params = [f"({case}) IS NOT NULL"], []
        if typ == "inquiry":
            where.append("i.kind = 'lead'")                     # old job / academy inquiries live in their modules
        if who == "me":
            where.append(f"{oc} = ?")
            params.append(user["id"])
        elif str(who).isdigit():
            where.append(f"{oc} = ?")
            params.append(int(who))
        if q:
            like = f"%{q}%"
            namecol = "c.full_name" if al == "o" else f"{al}.full_name"
            phonecol = "c.phone_normalized" if al == "o" else f"{al}.phone_normalized"
            where.append(f"(lower({namecol}) LIKE ? OR {phonecol} LIKE ? OR lower({al}.ref_code) LIKE ?)")
            params += [like, like, like]
        if tag:
            etype = TYPES[typ][0]
            where.append(f"{al}.id IN (SELECT entity_id FROM record_tags WHERE tag_id = ? AND entity_type = ?)")
            params += [tag, etype]
        base = sql + " AND " + " AND ".join(where)
        cx = BK.case_sql(typ, "x.stage", "x.temp")
        for r in db.all(f"SELECT {cx} AS b, COUNT(*) AS n FROM ({base}) x GROUP BY 1", params):
            if r["b"]:
                counts[r["b"]] = counts.get(r["b"], 0) + r["n"]
                counts["all"] += r["n"]
        todo = f"({cx}) IN ('new', 'warm', 'hot') AND (x.next_at <= ? OR (x.next_at IS NULL AND ({cx}) = 'new'))"
        counts["today"] += db.scalar(f"SELECT COUNT(*) FROM ({base}) x WHERE {todo}", params + [eod]) or 0
        if view == "today":
            pick = (f"SELECT * FROM ({base}) x WHERE {todo}", params + [eod])
        elif view in BK.LABEL:
            pick = (f"SELECT * FROM ({base}) x WHERE ({cx}) = ?", params + [view])
        else:
            pick = (f"SELECT * FROM ({base}) x", params)
        for r in db.all(pick[0] + " ORDER BY x.updated_at DESC LIMIT 300", pick[1]):
            rows.append(_decorate(r, typ))
    big = "9999"
    if view == "today":
        rows.sort(key=lambda r: (r["next_at"] or big, r["created_at"] or ""))
    else:
        rows.sort(key=lambda r: (0 if r["due"] else 1, r["next_at"] or big, -(len(r["updated_at"] or "")),
                                 r["updated_at"] or ""), reverse=False)
    return rows[:300], counts


def load(db, typ: str, rid: int) -> dict | None:
    if typ not in TYPES:
        return None
    sql, *_rest, al = _SQL[typ]
    r = db.one(sql + f" AND {al}.id = ?", (rid,))
    return _decorate(r, typ) if r else None


def history(db, lead: dict) -> list[dict]:
    """Calls, notes and WhatsApp messages, newest first."""
    out = []
    for a in db.all("SELECT a.kind, a.body, a.call_outcome, a.at, u.full_name AS who FROM activities a LEFT JOIN users u ON "
                    "u.id = a.actor_id WHERE a.entity_type = ? AND a.entity_id = ? AND a.kind IN ('call', 'note', "
                    "'stage_change') ORDER BY a.at DESC LIMIT 40", (lead["etype"], lead["id"])):
        icon = {"call": "📞", "note": "📝", "stage_change": "➡️"}[a["kind"]]
        text = a["body"] or ""
        if a["kind"] == "call" and a["call_outcome"]:
            text = T.CALL_OUTCOME_LABELS.get(a["call_outcome"], a["call_outcome"]) + (" — " + text if text else "")
        out.append({"at": a["at"], "icon": icon, "who": a["who"], "text": text, "kind": a["kind"]})
    if lead.get("phone"):
        for m in db.all("SELECT m.direction, m.body, m.created_at, m.provider FROM messages m JOIN conversations v ON "
                        "v.id = m.conversation_id WHERE v.phone = ? AND m.provider <> 'internal' ORDER BY m.id DESC "
                        "LIMIT 15", (lead["phone"],)):
            out.append({"at": m["created_at"], "icon": "💬" if m["direction"] == "in" else "↪️",
                        "who": "They wrote" if m["direction"] == "in" else "WhatsApp sent",
                        "text": (m["body"] or "")[:300], "kind": "wa"})
    return sorted(out, key=lambda x: x["at"] or "", reverse=True)[:50]


def facts(db, lead: dict) -> list[tuple[str, str]]:
    """What we know, in a few lines (form answers from any record with this mobile included)."""
    out = [("Mobile", lead.get("phone") or "—"), ("Came from", (lead.get("source") or "—").replace("_", " "))]
    if lead.get("what"):
        out.append(({"seller": "Salon", "buyer": "Looking for", "academy": "City", "staff": "Work",
                     "inquiry": "Interested in"}[lead["type"]], lead["what"]))
    if lead.get("phone"):
        from . import inquiries as Q
        for q in db.all("SELECT * FROM inquiries WHERE phone_normalized = ? ORDER BY id DESC LIMIT 2", (lead["phone"],)):
            for k, v in list(Q.answers_of(q).items())[:12]:
                if k.startswith("_") or not v:
                    continue
                out.append((k.replace("_", " ").capitalize(), Q.show(v)))
    return out[:16]


def _need(db, actor):
    if not user_can(db, actor, "crm.log_activity"):
        raise PermissionDenied("crm.log_activity")


def when_to_input(choice: str | None, custom: str | None) -> str:
    """Quick next-call choice → the local "YYYY-MM-DDTHH:MM" the modules expect."""
    now = datetime.now(IST)
    if choice == "evening":
        t = now.replace(hour=18, minute=0, second=0, microsecond=0)
        if t <= now + timedelta(minutes=30):
            t = (now + timedelta(days=1)).replace(hour=11, minute=0, second=0, microsecond=0)
    elif choice == "tomorrow":
        t = (now + timedelta(days=1)).replace(hour=11, minute=0, second=0, microsecond=0)
    elif choice == "3d":
        t = (now + timedelta(days=3)).replace(hour=11, minute=0, second=0, microsecond=0)
    elif choice == "week":
        t = (now + timedelta(days=7)).replace(hour=11, minute=0, second=0, microsecond=0)
    else:
        return (custom or "").strip()
    return t.strftime("%Y-%m-%dT%H:%M")


def _row(db, typ, rid):
    if typ in ("seller", "buyer"):
        from . import buyers as B
        from . import sellers as S
        r = (B if typ == "buyer" else S).load(db, rid)
    elif typ == "academy":
        from . import academy as AC
        r = AC.load(db, rid)
    elif typ == "staff":
        from . import staff as ST
        r = ST.load(db, rid)
    else:
        from . import inquiries as Q
        r = Q.load(db, rid)
    if not r:
        raise ValidationError({"record": "That lead was not found."})
    return r


def consent_needed(db, lead: dict) -> bool:
    """Owners and buyers: has nobody yet recorded that they agreed to WhatsApp about their enquiry?"""
    if lead["type"] not in ("seller", "buyer"):
        return False
    from . import sellers as S
    cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (lead["id"],))
    sc = S.contact_consent_state(db, cid).get("service_contact") if cid else None
    return not (sc and sc["granted"])


def log_call(db, actor, typ: str, rid: int, outcome: str, note: str, when: str, interested: bool = False,
             next_title: str | None = None, complete_task_id: int | None = None, agreed: bool = False) -> list:
    """What happened on the call. Returns the automatic-WhatsApp results to show (may be empty)."""
    _need(db, actor)
    if outcome not in dict((k, v) for k, v, *_ in OUTCOMES):
        raise ValidationError({"outcome": "Tap what happened on the call."})
    note = (note or "").strip()
    row = _row(db, typ, rid)
    mod_outcome = "connected" if outcome == "talked" else outcome
    if outcome == "talked" and not when:
        raise ValidationError({"when": "Pick when to call next — or mark them Not interested."})
    from . import wa_auto as W
    res = []
    if typ in ("seller", "buyer"):
        from . import buyers as B
        from . import sellers as S
        mod = B if typ == "buyer" else S
        title = (next_title or "").strip() or ("Call back" if when else None)
        if complete_task_id is None:          # this call covers the call that was due (one open call-back at a time)
            complete_task_id = db.scalar("SELECT id FROM tasks WHERE entity_type = 'opportunity' AND entity_id = ? AND "
                                         "status = 'open' AND due_at <= ? ORDER BY due_at LIMIT 1", (rid, _eod()))
        mod.log_call(db, actor, row, mod_outcome, note, complete_task_id, title if when else None,
                     parse_local_input(when) if when else None)
        if agreed:
            from . import inbox as _I
            _I.grant_contact(db, actor, row["contact_id"], "verbal_on_call")
        r = W.after_call(db, actor, rid, mod_outcome)
        res = r if isinstance(r, list) else [r]
    elif typ in ("academy", "staff"):
        from . import academy as AC
        from . import staff as ST
        r = (AC if typ == "academy" else ST).log_call(db, actor, row, {"outcome": mod_outcome, "note": note,
                                                                         "next_follow_up_at": when,
                                                                         "lost_reason": "Wrong number"
                                                                         if outcome == "wrong_number" else ""})
        res = [r.get("whatsapp") or {}]
    else:
        from . import inquiries as Q
        from . import sellers as S
        label = dict((k, v) for k, v, *_ in OUTCOMES)[outcome]
        status = row["status"]
        if outcome == "talked" and status == "new":
            status = "contacted"
        if outcome == "wrong_number":
            status = "not_interested"
        due = when
        title = (next_title or "").strip() or "Call back"
        if not due and outcome in ("no_answer", "busy"):
            title, iso = S.retry_slot(outcome)
            due = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(IST).strftime("%Y-%m-%dT%H:%M")
        if due:                                    # one open call-back at a time
            with db:
                db.execute("UPDATE tasks SET status = 'done', outcome = 'Called', updated_at = ? WHERE entity_type = "
                           "'inquiry' AND entity_id = ? AND status = 'open'", (now_iso(), rid))
        Q.log(db, actor, row, {"note": f"Call: {label}" + (f" — {note}" if note else ""), "was_call": "1",
                               "status": status, "follow_up_due": due, "follow_up_title": title})
    if interested:
        set_status(db, actor, typ, rid, "hot")
    return res


def add_note(db, actor, typ: str, rid: int, body: str) -> None:
    _need(db, actor)
    body = (body or "").strip()
    if not body:
        raise ValidationError({"note": "Write the note."})
    row = _row(db, typ, rid)
    if typ in ("seller", "buyer"):
        from . import buyers as B
        from . import sellers as S
        (B if typ == "buyer" else S).add_note(db, actor, row, body)
    elif typ == "academy":
        from . import academy as AC
        AC.add_note(db, actor, row, body)
    elif typ == "staff":
        from . import staff as ST
        ST.add_note(db, actor, row, body)
    else:
        from . import inquiries as Q
        Q.log(db, actor, row, {"note": body})


_TEMP = {"seller": ("opportunities", "lead_temperature"), "buyer": ("opportunities", "lead_temperature"),
         "academy": ("academy_leads", "temperature"), "staff": ("staff_candidates", "temperature"),
         "inquiry": ("inquiries", "temperature")}


def set_status(db, actor, typ: str, rid: int, status: str, reason: str = "") -> None:
    """Talking / Interested (a hot / warm mark) or Not interested (closed through the module, with a reason)."""
    _need(db, actor)
    row = _row(db, typ, rid)
    if status in ("warm", "hot"):
        table, col = _TEMP[typ]
        if row.get(col if typ not in ("seller", "buyer") else "lead_temperature") == status:
            return
        with db:
            db.execute(f"UPDATE {table} SET {col} = ?, updated_at = ? WHERE id = ?", (status, now_iso(), rid))
            T.add_activity(db, actor["id"], TYPES[typ][0], rid, "note",
                           f"Marked {STATUS[status]['label'].lower()}")
        return
    if status != "lost":
        raise ValidationError({"status": "Choose Talking, Interested or Not interested."})
    reason = (reason or "").strip()[:300]
    if not reason:
        raise ValidationError({"reason": "Tap the reason."})
    if typ in ("seller", "buyer"):
        from . import buyers as B
        from . import sellers as S
        (B if typ == "buyer" else S).change_stage(db, actor, row, "closed_lost", reason)
    elif typ in ("academy", "staff"):
        from . import academy as AC
        from . import staff as ST
        (AC if typ == "academy" else ST).log_call(
            db, actor, row, {"outcome": "wrong_number" if reason == "Wrong number" else "connected",
                             "note": f"Not interested: {reason}", "stage": "lost" if typ == "academy" else "not_fit",
                             "lost_reason": reason})
    else:
        from . import inquiries as Q
        Q.log(db, actor, row, {"note": f"Not interested: {reason}", "status": "not_interested"})


def form_link(db, actor, typ: str, rid: int, base: str) -> str:
    """One tap: the WhatsApp link (wa.me) with this person's form ready to send. Logged on the record."""
    _need(db, actor)
    row = _row(db, typ, rid)
    phone = row.get("phone_normalized") or ""
    if row.get("do_not_contact"):
        raise ValidationError({"form": "They asked not to be contacted."})
    first = actor["full_name"].split()[0]
    if typ in ("seller", "buyer"):
        from . import investor as INV
        from . import pilot as P
        token = P.create_link(db, actor, row)
        url = f"{base}/s/{token}"
        mod = INV if typ == "buyer" else P
        text = mod.form_message(row, url)
        if mod.profile(db, rid)["form_status"] in ("not_sent", "not_filled"):
            mod.set_form_status(db, actor, row, "sent")
        T.add_activity(db, actor["id"], "opportunity", rid, "note", "Form link sent on WhatsApp")
    elif typ in ("academy", "staff"):
        kind = "academy" if typ == "academy" else "job"
        url = f"{base}/f/{kind}"
        name = (row.get("full_name") or "").split(" ")[0] or "there"
        what = "our academy courses" if kind == "academy" else "salon jobs"
        text = (f"Hello {name}, this is {first} from Salon Shastra. To help you with {what}, please fill this short "
                f"form (2 minutes):\n{url}\n\nYou can also reply here with any question.")
        T.add_activity(db, actor["id"], TYPES[typ][0], rid, "note", f"Sent the {kind} form on WhatsApp")
    else:
        from . import inquiries as Q
        if row["kind"] not in ("academy", "job"):
            raise ValidationError({"form": "First choose who they are (Salon owner, Buyer, Academy or Job) — then "
                                           "send that form."})
        url = f"{base}/f/{row['kind']}"
        text = Q.form_message(row, url, first)
        T.add_activity(db, actor["id"], "inquiry", rid, "note", "Sent the form on WhatsApp")
    digits = "".join(ch for ch in phone if ch.isdigit())
    return f"https://wa.me/{digits}?text={quote(text)}"


def find_phone(db, phone: str) -> dict | None:
    """The newest open record with this mobile, in any module (else the newest closed one)."""
    found = []
    for typ, (sql, *_r, al) in _SQL.items():
        col = "c.phone_normalized" if al == "o" else f"{al}.phone_normalized"
        extra = " AND i.kind = 'lead'" if typ == "inquiry" else ""
        for r in db.all(sql + f" AND {col} = ?{extra} ORDER BY {al}.id DESC LIMIT 1", (phone,)):
            found.append(_decorate(r, typ))
    found.sort(key=lambda r: (r["status"] in ("lost", "converted"), r["created_at"] or ""), reverse=False)
    return found[0] if found else None


def add_lead(db, actor, name: str, phone_raw: str, who: str, note: str = "") -> str:
    """Add a lead by hand. "Not sure" stays in To sort; otherwise it is made in its module straight away.
    Returns the simple page URL."""
    from .common import normalize_indian_mobile
    from . import lead_sort as LS
    _need(db, actor)
    name = (name or "").strip()
    phone, err = normalize_indian_mobile(phone_raw)
    if not name or not phone:
        raise ValidationError({"phone": err or "Type a 10-digit mobile number.", **({} if name else
                                                                                   {"name": "Type the name."})})
    if who not in ("seller", "buyer", "academy", "job", "unsure"):
        raise ValidationError({"who": "Tap who they are (or Not sure)."})
    have = find_phone(db, phone)
    if have:
        raise ValidationError({"phone": f"Already in TeamOS: {have['name']} ({have['type_label']} {have['ref_code'] or ''})."
                                        f"|{have['url']}"})
    iid = LS.make(db, phone, name, "Added by " + actor["full_name"], owner_id=actor["id"])
    inq = db.one("SELECT * FROM inquiries WHERE id = ?", (iid,)) if iid else LS.open_lead(db, phone)
    if not inq:
        raise ValidationError({"phone": "This mobile is already a lead — search for it in My leads."})
    if who == "unsure":
        if note.strip():
            from . import inquiries as Q
            Q.log(db, actor, db.one("SELECT * FROM inquiries WHERE id = ?", (inq["id"],)), {"note": note})
        return url_for("simple.lead", typ="inquiry", rid=inq["id"])
    from . import inquiries as Q
    link = LS.sort(db, actor, Q.load(db, inq["id"]), who, note)
    return simple_url_for_link(link) or link


def simple_url_for_link(link: str) -> str | None:
    """A full record link ("/sellers/12", "/academy/leads/5" …) → the same person's simple page."""
    path = (link or "").split("?")[0].split("#")[0]
    for typ, (ep, arg) in FULL_URL.items():
        prefix = url_for(ep, **{arg: 0})[:-1]
        if path.startswith(prefix) and path[len(prefix):].isdigit():
            return url_for("simple.lead", typ=typ, rid=int(path[len(prefix):]))
    return None


def assign(db, actor, picks: list[tuple[str, int]], owner_id: int) -> int:
    """Give leads to a team member (admin). Each through its module, so tasks follow the new owner."""
    if not user_can(db, actor, "crm.assign"):
        raise PermissionDenied("crm.assign")
    if not db.one("SELECT id FROM users WHERE id = ? AND is_active = 1", (owner_id,)):
        raise ValidationError({"owner": "Choose who will call them."})
    n = 0
    for typ, rid in picks:
        if typ in ("seller", "buyer"):
            from . import buyers as B
            from . import sellers as S
            row = (B if typ == "buyer" else S).load(db, rid)
            if row and row["primary_owner_id"] != owner_id:
                (B if typ == "buyer" else S).assign_owner(db, actor, row, owner_id, "Assigned in My leads")
                n += 1
        elif typ == "academy":
            from . import academy as AC
            n += AC.assign(db, actor, [rid], owner_id) or 0
        elif typ == "staff":
            from . import staff as ST
            n += ST.assign(db, actor, [rid], owner_id) or 0
        elif typ == "inquiry":
            row = db.one("SELECT * FROM inquiries WHERE id = ?", (rid,))
            if row and row["owner_id"] != owner_id:
                who = db.scalar("SELECT full_name FROM users WHERE id = ?", (owner_id,))
                with db:
                    db.execute("UPDATE inquiries SET owner_id = ?, updated_at = ? WHERE id = ?", (owner_id, now_iso(), rid))
                    db.execute("UPDATE tasks SET assignee_id = ?, updated_at = ? WHERE entity_type = 'inquiry' AND "
                               "entity_id = ? AND status = 'open'", (owner_id, now_iso(), rid))
                    T.add_activity(db, actor["id"], "inquiry", rid, "assignment", f"Given to {who}")
                    T.notify(db, owner_id, "assigned", f"New lead for you: {row['full_name']}", f"/my/inquiry/{rid}")
                n += 1
    return n
