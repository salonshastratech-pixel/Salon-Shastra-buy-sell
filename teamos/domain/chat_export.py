"""Export WhatsApp chats: one chat (WhatsApp-style .txt or Excel .csv) or every chat in a date range (admin: .csv
with one row per message, or a .zip with one .txt per chat). Read-only; every export is written to the audit log."""
from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import datetime, timedelta

from .. import audit
from ..timeutil import IST, to_iso

STATUS = {"queued": "Queued", "provider_accepted": "Sent", "sent": "Sent", "delivered": "Delivered", "read": "Read",
          "failed": "Failed", "uncertain": "Not sure", "suppressed": "Not sent", "received": "Received"}
COLS = ["Date", "Time", "Chat with", "Mobile", "Direction", "Sent by", "Type", "Message", "Status", "Error"]


def _local(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(IST)
    except ValueError:
        return None


def _name(db, conv: dict) -> str:
    n = None
    if conv.get("contact_id"):
        n = db.scalar("SELECT full_name FROM contacts WHERE id = ?", (conv["contact_id"],))
    if not n:
        n = db.scalar("SELECT full_name FROM inquiries WHERE phone_normalized = ? ORDER BY id DESC LIMIT 1",
                      (conv["phone"],))
    return n or conv["phone"]


def _rows(db, conv_ids: list[int] | None, start: str | None, end: str | None) -> list[dict]:
    where, params = [], []
    if conv_ids is not None:
        if not conv_ids:
            return []
        where.append("m.conversation_id IN (%s)" % ",".join("?" * len(conv_ids)))
        params += conv_ids
    if start:
        where.append("m.created_at >= ?")
        params.append(start)
    if end:
        where.append("m.created_at < ?")
        params.append(end)
    sql = ("SELECT m.id, m.conversation_id, m.direction, m.kind, m.template_key, m.body, m.status, m.provider, m.error, "
           "m.created_at, u.full_name AS sender FROM messages m LEFT JOIN users u ON u.id = m.sent_by"
           + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY m.conversation_id, m.created_at, m.id")
    return db.all(sql, params)


def _kind(m: dict) -> str:
    if m["provider"] == "internal":
        return "Team note"
    if m["kind"] == "template":
        return "Template" + (f" ({m['template_key']})" if m["template_key"] else "")
    if m["kind"] == "system":
        return "System"
    return "Text"


def _who(m: dict, name: str) -> str:
    if m["direction"] == "in":
        return name
    return m["sender"] or "Salon Shastra (automatic)"


def _csv(db, msgs: list[dict], convs: dict[int, dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(COLS)
    for m in msgs:
        c = convs[m["conversation_id"]]
        t = _local(m["created_at"])
        w.writerow([t.strftime("%d-%m-%Y") if t else "", t.strftime("%I:%M %p") if t else "", c["name"], c["phone"],
                    "Received" if m["direction"] == "in" else "Sent", _who(m, c["name"]), _kind(m), m["body"] or "",
                    STATUS.get(m["status"], m["status"]), m["error"] or ""])
    return chr(0xFEFF) + buf.getvalue()          # BOM: Excel shows Telugu / Hindi / ₹ correctly


def _txt(conv: dict, msgs: list[dict]) -> str:
    """Like WhatsApp's own "Export chat": 15/12/2026, 10:32 am - Name: message"""
    lines = [f"WhatsApp chat with {conv['name']} ({conv['phone']}) — exported from Salon Shastra TeamOS", ""]
    for m in msgs:
        t = _local(m["created_at"])
        when = t.strftime("%d/%m/%Y, %I:%M %p").lower() if t else ""
        who = _who(m, conv["name"])
        tag = ""
        if m["provider"] == "internal":
            tag = "[Team note] "
        elif m["kind"] == "template":
            tag = "[Template] "
        if m["direction"] == "out" and m["status"] in ("failed", "suppressed"):
            tag += f"[{STATUS[m['status']]}] "
        body = (m["body"] or "").replace("\r\n", "\n")
        lines.append(f"{when} - {who}: {tag}{body}")
    return "\n".join(lines) + "\n"


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")[:40] or "chat"


def _convs(db, ids: list[int]) -> dict[int, dict]:
    out = {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for c in db.all("SELECT id, phone, contact_id FROM conversations WHERE id IN (%s)" % ",".join("?" * len(part)),
                        part):
            c["name"] = _name(db, c)
            out[c["id"]] = c
    return out


def one(db, actor, conv_id: int, fmt: str) -> tuple[str, str, str]:
    """→ (content, mimetype, filename) for one chat."""
    msgs = _rows(db, [conv_id], None, None)
    conv = _convs(db, [conv_id])[conv_id]
    audit.record(db, actor["id"], "chat.exported", "conversation", conv_id, {"format": fmt, "messages": len(msgs)})
    base = f"whatsapp-{_slug(conv['name'])}-{conv['phone'][-4:]}"
    if fmt == "csv":
        return _csv(db, msgs, {conv_id: conv}), "text/csv", base + ".csv"
    return _txt(conv, msgs), "text/plain", base + ".txt"


def day_bounds(d_from: str | None, d_to: str | None) -> tuple[str | None, str | None]:
    """Local dates (YYYY-MM-DD, both included) → UTC ISO [start, end)."""
    def day(s):
        try:
            return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=IST)
        except (TypeError, ValueError):
            return None
    a, b = day(d_from), day(d_to)
    return (to_iso(a) if a else None), (to_iso(b + timedelta(days=1)) if b else None)


def all_chats(db, actor, d_from: str | None, d_to: str | None, fmt: str, include_notes: bool = True
              ) -> tuple[bytes | str, str, str, int]:
    """→ (content, mimetype, filename, message count) for every chat with messages in the range."""
    start, end = day_bounds(d_from, d_to)
    msgs = _rows(db, None, start, end)
    if not include_notes:
        msgs = [m for m in msgs if m["provider"] != "internal"]
    convs = _convs(db, sorted({m["conversation_id"] for m in msgs}))
    audit.record(db, actor["id"], "chat.exported_all", None, None,
                 {"format": fmt, "from": d_from, "to": d_to, "messages": len(msgs), "chats": len(convs)})
    span = f"{d_from or 'start'}-to-{d_to or 'today'}"
    if fmt == "zip":
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            by = {}
            for m in msgs:
                by.setdefault(m["conversation_id"], []).append(m)
            for cid, ms in by.items():
                c = convs[cid]
                z.writestr(f"{_slug(c['name'])}-{c['phone'][-4:]}-{cid}.txt", _txt(c, ms))
            z.writestr("all-messages.csv", _csv(db, msgs, convs))
        return buf.getvalue(), "application/zip", f"whatsapp-chats-{span}.zip", len(msgs)
    return _csv(db, msgs, convs), "text/csv", f"whatsapp-chats-{span}.csv", len(msgs)
