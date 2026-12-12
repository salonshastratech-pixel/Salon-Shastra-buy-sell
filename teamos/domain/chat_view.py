"""The chat drawn like WhatsApp: what we sent (with its buttons / list), what they tapped, links and *bold* as on the
phone, the time and ticks on every bubble.

Messages are stored as plain text; a flow message keeps its options as a trailing "[A | B | C]" line, and a tap comes
in as the option's title. So a reply that matches an option of the message just before it is shown as a tap — this
works for old chats too, with no change to how messages are saved."""
from __future__ import annotations

import re

from markupsafe import Markup, escape

OPTS = re.compile(r"\n\[([^\[\]\n]+)\]\s*$")
MEDIA = re.compile(r"^\[(image|video|document|audio)\]\s*")
URL = re.compile(r"(https?://[^\s<]+[^\s<.,;:!?)\]'\"])")
BOLD = re.compile(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])")
ITALIC = re.compile(r"(?<![\w_])_([^_\n]+)_(?![\w_])")
TICKS = {"queued": ("🕓", "Waiting to send"), "provider_accepted": ("✓", "Accepted by WhatsApp"),
         "sent": ("✓", "Sent"), "delivered": ("✓✓", "Delivered"), "read": ("✓✓", "Read"), "failed": ("!", "Not sent"),
         "uncertain": ("?", "Not sure it was sent — check"), "suppressed": ("⊘", "Not sent (blocked)")}
MEDIA_ICON = {"image": "🖼 Photo", "video": "🎬 Video", "document": "📄 Document", "audio": "🎤 Voice note"}


def rich(text: str) -> Markup:
    """WhatsApp formatting, safely: escape first, then links, *bold* and _italic_."""
    s = str(escape(text or ""))
    s = URL.sub(lambda m: f'<a href="{m.group(1)}" target="_blank" rel="noopener">{m.group(1)}</a>', s)
    s = BOLD.sub(r"<strong>\1</strong>", s)
    s = ITALIC.sub(r"<em>\1</em>", s)
    return Markup(s)


def tick(status: str | None) -> tuple[str, str]:
    return TICKS.get(status or "", ("", status or ""))


def who(m: dict) -> str:
    if m.get("direction") == "in":
        return ""
    if m.get("by_name"):
        return m["by_name"]
    key = m.get("template_key") or ""
    return "🤖 Auto-reply" if key.startswith("flow:") else "🤖 Automatic"


def shape(msgs: list[dict], before: dict | None = None, db=None) -> list[dict]:
    """Adds to each message: text (without the options line), options, media, tapped (a tap on our button / list),
    chosen (the option they tapped, on our message), html, tick, tick_title, who, label."""
    kept = {}
    if db is not None:
        from .wa_media_in import for_messages
        kept = for_messages(db, [m["id"] for m in msgs if m.get("direction") == "in" and m.get("id")])
    prev = before and dict(before)
    if prev:
        _split(prev)
    for m in msgs:
        _split(m)
        m["tapped"] = False
        if m.get("direction") == "in" and prev and prev.get("direction") == "out" and prev.get("options"):
            if (m.get("body") or "").strip() in prev["options"]:
                m["tapped"] = True
                prev["chosen"] = m["body"].strip()
        m["file"] = kept.get(m.get("id"))
        m["html"] = rich(m["text"])
        m["tick"], m["tick_title"] = tick(m.get("status")) if m.get("direction") == "out" else ("", "")
        m["who"] = who(m)
        key = m.get("template_key") or ""
        m["label"] = "" if not key or key.startswith("flow:") else "Template · " + key
        prev = m
    return msgs


def _split(m: dict) -> None:
    body = m.get("body") or ""
    m.setdefault("chosen", "")
    mo = OPTS.search(body) if m.get("direction") == "out" else None
    m["options"] = [o.strip() for o in mo.group(1).split("|")] if mo else []
    body = body[:mo.start()] if mo else body
    md = MEDIA.match(body)
    m["media"] = MEDIA_ICON.get(md.group(1), "") if md else ""
    m["text"] = body[md.end():] if md else body
