"""Keep what customers send: photos, voice notes, videos, documents.

Meta's download links expire within days, so each file is fetched right away by a background job and stored
encrypted (FILES_KEY) in the database; the chat shows the photo, plays the voice note, or offers the file."""
from __future__ import annotations

import logging
import urllib.request

from .. import messaging
from ..timeutil import now_iso

log = logging.getLogger(__name__)
KINDS = ("image", "audio", "video", "document", "sticker")
MAX_BYTES = 16 * 1024 * 1024
LABEL = {"image": "image", "sticker": "image", "audio": "audio", "video": "video", "document": "document"}


def from_webhook(body: dict) -> tuple[str, dict] | None:
    """(kind, {id, mime_type, caption, filename}) for a media message, else None."""
    kind = body.get("type")
    if kind not in KINDS or not isinstance(body.get(kind), dict) or not body[kind].get("id"):
        return None
    return kind, body[kind]


def text_for(kind: str, meta: dict) -> str:
    """How the message reads in the chat: "[image] caption" (the chat view shows the picture itself)."""
    cap = (meta.get("caption") or meta.get("filename") or "").strip()
    return f"[{LABEL[kind]}] {cap}".strip()


def register(db, message_id: int, kind: str, meta: dict) -> int:
    from ..jobs import enqueue
    mid = db.insert("wa_inbound_media", {"message_id": message_id, "provider_media_id": str(meta["id"]),
                                         "kind": kind, "mime": meta.get("mime_type"),
                                         "filename": (meta.get("filename") or "")[:120] or None,
                                         "status": "pending", "created_at": now_iso()})
    enqueue(db, "wa_media_fetch", {"id": mid}, dedupe_key=f"wa_media_fetch:{mid}")
    return mid


def _download(token: str, media_id: str) -> tuple[bytes, str]:
    ok, info = messaging._graph("GET", media_id, token)
    if not ok or not info.get("url"):
        raise RuntimeError(info.get("error") or "Meta gave no download link")
    if int(info.get("file_size") or 0) > MAX_BYTES:
        raise OverflowError("too big")
    req = urllib.request.Request(info["url"], headers={"Authorization": f"Bearer {token}",
                                                       "User-Agent": "TeamOS/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise OverflowError("too big")
    return data, info.get("mime_type") or ""


def fetch(db, media_row_id: int) -> str:
    from ..files import _fernet
    row = db.one("SELECT * FROM wa_inbound_media WHERE id = ?", (media_row_id,))
    if not row or row["status"] == "stored":
        return "nothing to do"
    f = _fernet()
    prov = messaging.provider(_config())
    token = getattr(prov, "token", None)
    if not f or not token:
        db.execute("UPDATE wa_inbound_media SET status = 'failed', error = ? WHERE id = ?",
                   ("WhatsApp is not live or FILES_KEY is missing", media_row_id))
        return "not live"
    try:
        data, mime = _download(token, row["provider_media_id"])
    except OverflowError:
        db.execute("UPDATE wa_inbound_media SET status = 'too_big', error = 'over 16 MB' WHERE id = ?", (media_row_id,))
        return "too big"
    except Exception as e:  # noqa: BLE001 — recorded and shown in the chat; the job does not retry forever
        db.execute("UPDATE wa_inbound_media SET status = 'failed', error = ? WHERE id = ?", (str(e)[:300], media_row_id))
        return "failed: " + str(e)[:100]
    db.execute("UPDATE wa_inbound_media SET status = 'stored', data = ?, size_bytes = ?, mime = ?, fetched_at = ?, "
               "error = NULL WHERE id = ?", (f.encrypt(data).decode("ascii"), len(data), mime or row["mime"],
                                             now_iso(), media_row_id))
    return f"stored {len(data)} bytes"


def read(db, media_row_id: int) -> tuple[bytes, str, str] | None:
    from ..files import _fernet
    row = db.one("SELECT * FROM wa_inbound_media WHERE id = ? AND status = 'stored'", (media_row_id,))
    f = _fernet()
    if not row or not f:
        return None
    return f.decrypt(row["data"].encode("ascii")), row["mime"] or "application/octet-stream", row["filename"] or ""


def for_messages(db, ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    return {r["message_id"]: r for r in db.all(
        f"SELECT id, message_id, kind, mime, filename, size_bytes, status FROM wa_inbound_media WHERE message_id IN "
        f"({marks})", ids)}


def _config():
    from .inbox import _config as cfg
    return cfg()
