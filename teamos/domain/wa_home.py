"""WhatsApp Home: one simple screen for everyone — is WhatsApp working, what needs me now, how today went, and the
four things people actually do (answer chats, send to many, see who to message, fix the set-up)."""
from __future__ import annotations

from datetime import datetime, timedelta

from ..permissions import user_can
from ..timeutil import IST, now_utc, to_iso


def _n(db, sql, *p) -> int:
    try:
        return db.scalar(sql, p) or 0
    except Exception:  # noqa: BLE001 — a missing table on an old database never breaks the page
        return 0


def _many(db, queries: dict) -> dict:
    """All the numbers on this screen in one trip to the database (one at a time only if that fails)."""
    try:
        return dict(zip(queries, db.counts(list(queries.values()))))
    except Exception:  # noqa: BLE001
        return {k: _n(db, q, *p) for k, (q, p) in queries.items()}


def summary(db, user: dict, config=None) -> dict:
    from .. import messaging
    admin = user_can(db, user, "settings.manage")
    t0 = to_iso(datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0))
    day = to_iso(now_utc() - timedelta(hours=24))
    wa = messaging.whatsapp_status(config)
    st = messaging.standing(db) or {}
    q = {
        "sent": ("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND created_at >= ?", (t0,)),
        "mine": ("SELECT COUNT(*) FROM conversations WHERE status = 'open' AND assigned_to = ? AND unread > 0",
                 (user["id"],)),
        "unassigned": ("SELECT COUNT(*) FROM conversations WHERE status = 'open' AND assigned_to IS NULL AND "
                       "unread > 0", ()),
        "failed24": ("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND status = 'failed' AND created_at >= ?",
                     (day,)),
        "stopped": ("SELECT COUNT(*) FROM conversations WHERE flow_step IS NOT NULL AND flow_step NOT IN "
                    "('details_thanks', 'callback_booked', 'advisor', 'not_interested', 'after_hours') AND "
                    "last_inbound_at < ? AND last_inbound_at >= ?",
                    (to_iso(now_utc() - timedelta(hours=2)), to_iso(now_utc() - timedelta(hours=72)))),
        "drafts": ("SELECT COUNT(*) FROM batches WHERE status IN ('draft', 'submitted')", ()),
        "delivered": ("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND status IN ('delivered', 'read') "
                      "AND created_at >= ?", (t0,)),
        "read": ("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND status = 'read' AND created_at >= ?", (t0,)),
        "replies": ("SELECT COUNT(*) FROM messages WHERE direction = 'in' AND created_at >= ?", (t0,)),
        "auto": ("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND sent_by IS NULL AND created_at >= ?", (t0,)),
        "failed": ("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND status = 'failed' AND created_at >= ?",
                   (t0,)),
        "templates_ok": ("SELECT COUNT(*) FROM message_templates WHERE meta_status = 'APPROVED'", ()),
        "flows": ("SELECT COUNT(*) FROM wa_flow_steps WHERE is_active = 1", ()),
    }
    if admin:
        q["bad_t"] = ("SELECT COUNT(*) FROM message_templates WHERE meta_status IN ('REJECTED', 'DISABLED', 'PAUSED')",
                      ())
        q["no_num"] = ("SELECT COUNT(*) FROM users WHERE is_active = 1 AND (wa_number IS NULL OR wa_number = '') AND "
                       "role IN ('team_member', 'team_lead')", ())
    N = _many(db, q)
    sent_today = N["sent"]
    cap = st.get("cap") or 250
    needs = []

    def need(n, title, why, link, label, tone="warn"):
        if n:
            needs.append({"n": n, "title": title, "why": why, "link": link, "label": label, "tone": tone})
    mine = N["mine"]
    need(mine, "chats waiting for your reply", "People wrote to us — answer within the hour while the chat window is "
         "open (replies are free for 24 hours).", "/inbox/?q=mine", "Answer now", "bad")
    unassigned = N["unassigned"]
    need(unassigned, "new chats nobody has picked up", "Take one, or give it to the right person.",
         "/inbox/?q=unassigned", "Pick up")
    from . import wa_health
    prob = wa_health.problem(db)
    failed = N["failed24"]
    if not prob:
        need(failed, "messages failed in the last 24 hours", "Usually a wrong number or the person blocked us — open "
             "the chat to see why and call them instead.", "/inbox/?q=open", "See them")
    stopped = N["stopped"]
    need(stopped, "people stopped half-way in the auto-reply", "TeamOS nudges them once by itself; a quick call "
         "converts more.", "/inbox/?q=open", "Look", "info")
    drafts = N["drafts"]
    need(drafts, "bulk messages not sent yet", "Check, approve and send — or delete what you don't need.",
         "/inbox/batches", "Open")
    if admin:
        bad_t = N["bad_t"]
        need(bad_t, "templates Meta rejected or paused", "Messages that use them cannot go out. Change the wording "
             "and send again for approval.", "/admin/templates", "Fix wording", "bad")
        no_num = N["no_num"]
        need(no_num, "team members without their WhatsApp number", "Automatic messages carry the responsible "
             "person's number — without it customers get the company number.", "/admin/whatsapp#numbers",
             "Add numbers", "info")
        if not wa["live"]:
            needs.insert(0, {"n": "!", "title": "WhatsApp is in test mode", "why": "Nothing reaches customers until "
                             "it is connected and switched to live.", "link": "/admin/whatsapp#steps",
                             "label": "Open settings", "tone": "bad"})
    if prob:
        needs.insert(0, {"n": prob["failed"], "title": f"messages not going out — {prob['title']}",
                         "why": (prob["fix"] if admin else "An admin needs to fix this in WhatsApp settings.") +
                         " Meanwhile the WhatsApp buttons open your own WhatsApp with a ready message.",
                         "link": "/admin/whatsapp#steps" if admin else "/inbox/", "label": "Fix it" if admin else
                         "Chats", "tone": "bad"})
    today = {"sent": sent_today, **{k: N[k] for k in ("delivered", "read", "replies", "auto", "failed")}}
    try:
        from . import smart
        ideas = smart.broadcast_ideas(db)
    except Exception:  # noqa: BLE001
        ideas = []
    ideas = [i for i in ideas if i.get("count")]
    return {"wa": wa, "problem": prob, "standing": st, "cap": cap, "left": max(cap - sent_today, 0), "needs": needs, "today": today,
            "ideas": ideas[:4], "admin": admin,
            "templates_ok": N["templates_ok"], "flows": N["flows"]}
