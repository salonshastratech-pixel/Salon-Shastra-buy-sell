"""The Franchise & Partnership Models deck for investors: one click on a Buyers & investors record opens WhatsApp with a
personal message and the investor's own link to the deck (PDF). When they open it, the record says so and the owner
is told - a good moment to call. Salon owners, job and academy inquiries never see this.
"""
from __future__ import annotations

from datetime import timedelta

from flask import current_app
from itsdangerous import BadData, URLSafeSerializer

from ..timeutil import IST, now_utc, to_iso
from . import tasks as T

DECK_FILE = "brand/salon-shastra-franchise-models.pdf"
DECK_NAME = "Salon Shastra - Franchise and Partnership Models.pdf"
TITLE = "Franchise & Partnership Models"
SENT = f"Sent the {TITLE} on WhatsApp"
OPENED = f"Opened the {TITLE}"
FOLLOW_UP = f"Follow up on the {TITLE} sent"


def for_record(opp: dict) -> bool:
    """Only the investor side (Buyers & investors)."""
    return (opp or {}).get("kind") == "buyer"


def _signer():
    return URLSafeSerializer(current_app.config["SECRET_KEY"], salt="offer-deck")


def token(opp_id: int) -> str:
    return _signer().dumps(int(opp_id))


def opp_from_token(tok: str) -> int | None:
    try:
        return int(_signer().loads(tok))
    except (BadData, TypeError, ValueError):
        return None


def message(opp: dict, sender: str, link: str) -> str:
    first = ((opp.get("contact_name") or "").split() or ["there"])[0]
    return (f"Hello {first}, this is {sender} from Salon Shastra. Thank you for your time today.\n\n"
            f"As discussed, here are our *{TITLE}* - two ways to own a salon with us:\n"
            "• *Model A - Your Salon, Powered by Salon Shastra:* we run it with you - hiring, training, operations "
            "and launch marketing.\n"
            "• *Model B - Your own brand:* we plan, set up and launch it with you, with no monthly fee.\n\n"
            f"Fees, the launch roadmap and our case studies are here: {link}\n\n"
            "When would suit you for a short business diagnosis call to choose the right model?\n"
            "- Salon Shastra, +91 86868 78090")


def status(db, opp_id: int) -> dict:
    """When it was last sent and last opened (for the button)."""
    row = db.one("SELECT MAX(CASE WHEN body = ? THEN at END) AS sent, MAX(CASE WHEN body = ? THEN at END) AS opened, "
                 "SUM(CASE WHEN body = ? THEN 1 ELSE 0 END) AS opens FROM activities WHERE entity_type = 'opportunity' "
                 "AND entity_id = ? AND body IN (?, ?)", (SENT, OPENED, OPENED, opp_id, SENT, OPENED))
    return {"sent": row["sent"] if row else None, "opened": row["opened"] if row else None,
            "opens": (row["opens"] or 0) if row else 0}


def mark_sent(db, actor: dict, opp: dict) -> None:
    """Record the send, and plan a follow-up call two days later (11:00) unless one is already planned."""
    with db:
        T.add_activity(db, actor["id"], "opportunity", opp["id"], "note", SENT)
        if not db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'opportunity' AND entity_id = ? AND "
                         "status = 'open' AND title = ?", (opp["id"], FOLLOW_UP)):
            due = (now_utc().astimezone(IST) + timedelta(days=2)).replace(hour=11, minute=0, second=0, microsecond=0)
            T.create_task(db, actor, title=FOLLOW_UP, assignee_id=opp.get("primary_owner_id") or actor["id"],
                          due_at=to_iso(due), task_type="call", priority="normal", entity_type="opportunity",
                          entity_id=opp["id"])


def mark_opened(db, opp_id: int) -> None:
    """The investor opened their link: noted on the record (at most once an hour) and the owner is told the first
    time after each send."""
    opp = db.one("SELECT o.id, o.ref_code, o.primary_owner_id, c.full_name AS contact_name FROM opportunities o "
                 "JOIN contacts c ON c.id = o.contact_id WHERE o.id = ? AND o.kind = 'buyer'", (opp_id,))
    if not opp:
        return
    st = status(db, opp_id)
    hour_ago = to_iso(now_utc() - timedelta(hours=1))
    if st["opened"] and st["opened"] >= hour_ago:
        return
    first_since_send = not st["opened"] or (st["sent"] and st["opened"] < st["sent"])
    with db:
        T.add_activity(db, None, "opportunity", opp_id, "note", OPENED)
        if first_since_send and opp["primary_owner_id"]:
            T.notify(db, opp["primary_owner_id"], "hot_lead",
                     f"{opp['contact_name']} ({opp['ref_code']}) just opened the {TITLE} — a good time to call",
                     f"/buyers/{opp_id}")
