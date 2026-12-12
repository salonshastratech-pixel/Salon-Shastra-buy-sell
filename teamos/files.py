"""Encrypted document storage (PRD §13, §14.1, FR-013).

Files are written outside the web root under a random name, encrypted with Fernet (AES-128-CBC + HMAC)
using FILES_KEY from the environment. There is no static URL: the only way to read a file is the
authorised download route, which checks permissions on every request.

If FILES_KEY is not configured, uploads are refused rather than stored in plain text.
"""
from __future__ import annotations

import hashlib
import os
import secrets
from pathlib import Path

from flask import current_app

MAX_BYTES = 5 * 1024 * 1024
# Only formats we can recognise by their first bytes; the extension and browser-supplied type are not trusted.
SIGNATURES = {
    "application/pdf": (b"%PDF-",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
}
EXTENSIONS = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg"}


class UploadRejected(Exception):
    pass


def _clean_key() -> str:
    key = current_app.config.get("FILES_KEY") or os.environ.get("FILES_KEY")
    if isinstance(key, bytes):
        key = key.decode()
    # a key pasted into a dashboard often picks up spaces, a line break, quote marks, or invisible characters
    # (zero-width space, byte-order mark, non-breaking space) that a browser copies along with it
    import unicodedata
    key = "".join(ch for ch in (key or "") if unicodedata.category(ch) not in ("Cf", "Zs", "Zl", "Zp", "Cc")
                  or ch in " \t\r\n")
    key = key.strip().strip("\"'\u201c\u201d\u2018\u2019").strip()
    if key.upper().startswith("FILES_KEY="):
        key = key.split("=", 1)[1].strip().strip("\"'\u201c\u201d\u2018\u2019").strip()
    return url_safe(key)


def url_safe(key: str) -> str:
    """A key written in standard base64 (+ and /) is the same key as its URL-safe form (- and _). Older versions
    of the encryption library accepted both; newer ones accept only the URL-safe form, so convert it here."""
    return (key or "").replace("+", "-").replace("/", "_")


def _fernet():
    key = _clean_key()
    if not key:
        return None
    from cryptography.fernet import Fernet
    return Fernet(key.encode())


def key_problem() -> str | None:
    """What is wrong with this server's FILES_KEY, in plain words, without ever revealing the key itself.
    None when it is fine (or not set)."""
    key = _clean_key()
    if not key:
        return None
    try:
        _fernet()
        return None
    except Exception:  # noqa: BLE001
        pass
    import re
    bits = [f"it is {len(key)} characters long but must be exactly 44 (letters, digits, - and _, "
            "usually ending with =)"] if len(key) != 44 else []
    if re.search(r"\s", key):
        bits.append("it has a space or line break in the middle")
    if "•" in key or "*" in key:
        bits.append("it contains hidden-value dots or stars — the masked value was copied instead of the real one "
                    "(click the eye icon in Render first)")
    else:
        odd = [(i + 1, ch) for i, ch in enumerate(key) if not re.match(r"[A-Za-z0-9_\-=+/\s]", ch)]
        if odd:
            import unicodedata
            kinds = sorted({("a curly quote" if ch in "\u201c\u201d\u2018\u2019" else
                             "a dash that is not a plain hyphen" if unicodedata.category(ch) == "Pd" else
                             "a non-English letter or symbol (" + unicodedata.name(ch, "unknown").title() + ")")
                            for _, ch in odd})
            bits.append(f"it contains {', '.join(kinds)} at position {', '.join(str(i) for i, _ in odd[:3])} — "
                        "type or paste the key again from Render (a plain text editor such as Notepad helps)")
    return "; ".join(bits) or "it is not a valid key"


def uploads_enabled() -> bool:
    return _fernet() is not None


def storage_dir() -> Path:
    d = Path(current_app.config.get("UPLOAD_DIR") or os.path.join(current_app.instance_path, "uploads"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def sniff(data: bytes) -> str | None:
    for ctype, sigs in SIGNATURES.items():
        if any(data.startswith(s) for s in sigs):
            return ctype
    return None


def store(data: bytes, original_name: str) -> dict:
    """Validate and encrypt. Returns metadata for the documents table."""
    f = _fernet()
    if f is None:
        raise UploadRejected("Secure uploads are not configured on this server (FILES_KEY missing).")
    if not data:
        raise UploadRejected("The file is empty.")
    if len(data) > MAX_BYTES:
        raise UploadRejected("Files must be 5 MB or smaller.")
    ctype = sniff(data)
    if not ctype:
        raise UploadRejected("Only PDF, PNG or JPG files can be uploaded.")
    stored = secrets.token_hex(16) + ".bin"
    from .db import get_db
    from .timeutil import now_iso
    # kept in the database (survives deploys; the server disk on free hosting does not)
    get_db().insert("document_blobs", {"stored_name": stored, "data": f.encrypt(data).decode("ascii"),
                                       "created_at": now_iso()})
    name = os.path.basename(original_name or "document")[:120] or "document"
    return {"stored_name": stored, "content_type": ctype, "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "original_name": name, "encrypted": 1}


def read(stored_name: str) -> bytes:
    f = _fernet()
    if f is None:
        raise UploadRejected("FILES_KEY missing — cannot decrypt.")
    if "/" in stored_name or "\\" in stored_name or ".." in stored_name:
        raise UploadRejected("Invalid file reference.")
    from cryptography.fernet import InvalidToken

    from .db import get_db
    token = get_db().scalar("SELECT data FROM document_blobs WHERE stored_name = ?", (stored_name,))
    try:
        if token:
            return f.decrypt(token.encode("ascii"))
        path = storage_dir() / stored_name          # files saved before documents moved into the database
        if path.exists():
            return f.decrypt(path.read_bytes())
    except InvalidToken:
        raise UploadRejected("This file cannot be opened with the server's current key (FILES_KEY changed).")
    raise UploadRejected("This file is no longer available on the server.")
