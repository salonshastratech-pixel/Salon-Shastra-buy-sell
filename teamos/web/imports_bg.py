"""Big sheet imports (Academy, Staff) run in the background so the page never times out; the person who started it
gets a notification with the counts when it finishes. Small ones run at once and return their counts."""
from __future__ import annotations

import logging

from flask import current_app, g

from .. import background
from ..db import get_db

INLINE_ROWS = 1500


def start(kind: str, runner, upload: dict, tabs: list[str], owner_id: int | None, link: str) -> dict | None:
    """Run runner(db, actor, upload, tabs, owner_id). Returns the report when done inline, None when backgrounded."""
    rows = sum(len(t["rows"]) for t in upload["tabs"] if t["name"] in tabs)
    app = current_app._get_current_object()
    if rows <= INLINE_ROWS or app.config.get("TESTING"):
        return runner(get_db(), g.user, upload, tabs, owner_id)
    user_id = g.user["id"]

    def work(db):
        from ..domain import tasks as T
        actor = db.one("SELECT * FROM users WHERE id = ?", (user_id,))
        try:
            rep = runner(db, actor, upload, tabs, owner_id)
            text = ", ".join(f"{v:,} {k}" for k, v in rep.items())
            with db:
                T.notify(db, user_id, "import_done", f"{kind.title()} import finished: {text}", link)
        except Exception as e:  # noqa: BLE001 — tell the person instead of failing silently
            logging.getLogger("teamos.imports").exception("%s import failed", kind)
            with db:
                T.notify(db, user_id, "import_done", f"{kind.title()} import stopped: {str(e)[:150]}", link)

    if not background.run(app, f"import:{kind}:{upload['id']}", work):
        from ..domain.errors import ValidationError
        raise ValidationError({"import": "This sheet is already being imported — wait for the notification."})
    return None
