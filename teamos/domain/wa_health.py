"""Is WhatsApp actually working? One place that answers it in plain words for every screen.

- `explain(detail)` turns Meta's raw error ("Meta error 400: {...code 200, subcode 5258005...}") into what happened
  and what to do.
- `problem(db)` looks at what really happened to the last messages sent through Meta: if the newest ones failed with
  an account-wide error (API blocked, token expired, number not registered …), WhatsApp is *not usable* right now.
- `usable(db)` is what the WhatsApp buttons ask before using the company number: when it isn't usable, they open
  the team member's own WhatsApp (phone or WhatsApp Web) instead of silently failing.
- `checklist(db, config)` is the set-up page: each step with ✅ / ⚠️ and the one thing to do next.
Nothing here calls Meta; it reads what TeamOS already recorded (the "Check connection" button records Meta's answer).
"""
from __future__ import annotations

import json
import re
from datetime import timedelta

from ..timeutil import now_utc, parse_iso, to_iso

LAST_CHECK_KEY = "WHATSAPP_LAST_CHECK"

# (match on code/subcode/text, title, what to do, blocks every message?)
_RULES = [
    (r"API access blocked|5258005", "Meta has blocked this app's API access",
     "This is on Meta's side, not TeamOS. Open developers.facebook.com → My Apps → SalonshastraOS and fix any red "
     "alert on the app dashboard (often: app review, data-use check-up, or a policy notice). Also check "
     "business.facebook.com → Account quality. When the alert is cleared, press “Check connection” here.", True),
    (r"code\W+190|Error validating access token|Session has expired|access token .*(expired|invalid)|"
     r"has been invalidated|OAuthException.*190", "The access token no longer works",
     "Make a new permanent token: business.facebook.com → Settings → System users → TeamOS → Generate new token "
     "(app SalonshastraOS, expiry Never, both WhatsApp permissions). Paste it in step 1 and save.", True),
    (r"code\W+(10|200)\b.*permission|does not have permission|(#10)|(#200)|requires .*permission|"
     r"missing permission", "The token is missing a permission",
     "Generate the token again and tick both whatsapp_business_messaging and whatsapp_business_management. "
     "In System users → TeamOS → Assign assets, give the app and the WhatsApp account Full control.", True),
    (r"131031|account (has been )?locked|Business account is restricted|368\b|temporarily blocked",
     "Meta has restricted the WhatsApp account",
     "Open business.facebook.com → WhatsApp Manager → Account quality / Overview to see why and request a review.",
     True),
    (r"133010|not registered|133000|133005", "The company number is not registered on the WhatsApp Cloud API",
     "In WhatsApp Manager → Phone numbers, finish the number's registration (two-step PIN) and make sure it is "
     "not still used in the WhatsApp Business app.", True),
    (r"code\W+100\b.*(Unsupported|does not exist|Object with ID)|Unsupported post request|Object with ID",
     "The phone number ID or account ID is wrong",
     "Press “Find my numbers” in step 1 — TeamOS fills the right IDs from the token.", True),
    (r"131047|re-engagement|more than 24 hours", "Outside the 24-hour window",
     "Only approved message wording (templates) can be sent when the person hasn't written in 24 hours. "
     "Use a template, or call them.", False),
    (r"131026|undeliverable|not a valid WhatsApp|incapable", "This number can't receive WhatsApp messages",
     "The person may not use WhatsApp on this number, or blocked the business. Call them instead.", False),
    (r"131049|healthy ecosystem engagement", "Meta held the message back (too many marketing messages to this person)",
     "Try again in a day or two, or call them.", False),
    (r"132001|template name does not exist|132000|132012|132015|132016",
     "The message wording (template) isn't approved or doesn't match",
     "Open Message wording, check the template is approved by Meta, and send it for approval again if needed.",
     False),
    (r"130429|131056|131048|rate limit|Too many messages", "Sending too fast",
     "Meta asked TeamOS to slow down. Messages are retried; bulk sends continue in smaller batches.", False),
    (r"Network error|timed out|timeout|Name or service not known", "TeamOS couldn't reach Meta",
     "Usually a short internet problem. Messages are retried automatically.", False),
]


def explain(detail: str | None) -> dict:
    """Plain words for a Meta error. Always returns {title, fix, blocking}."""
    d = detail or ""
    for pat, title, fix, blocking in _RULES:
        if re.search(pat, d, re.I):
            return {"title": title, "fix": fix, "blocking": blocking}
    m = re.search(r'"message"\s*:\s*"([^"]+)"', d)
    return {"title": (m.group(1) if m else d[:140]) or "Meta did not accept the message",
            "fix": "Open the chat to see the details, or press “Check connection” in WhatsApp settings.",
            "blocking": False}


def _n(db, sql, p=()):
    try:
        return db.scalar(sql, p) or 0
    except Exception:  # noqa: BLE001
        return 0


def problem(db) -> dict | None:
    """An account-wide problem seen on the newest messages sent through Meta, or None when sending works.
    {title, fix, since, failed} — `since` is the first failure of the current run."""
    try:
        # only the company number's own sends: a team member's own number failing is their number's problem
        # (see team_number_problem), not the company account's
        rows = db.all("SELECT status, error, created_at FROM messages WHERE direction = 'out' AND "
                      "provider = 'meta-cloud' AND (from_number_id IS NULL OR from_number_id = '') "
                      "ORDER BY id DESC LIMIT 40")
    except Exception:  # noqa: BLE001
        return None
    run, info = [], None
    for r in rows:
        if r["status"] != "failed":
            break
        e = explain(r["error"])
        if not e["blocking"]:
            if run:
                continue          # a one-person failure inside a blocked run doesn't end it
            return None
        if info and e["title"] != info["title"]:
            break
        info = info or e
        run.append(r)
    if not run:
        return None
    return {**info, "since": run[-1]["created_at"], "failed": len(run)}


def team_number_problem(db, number_id: str | None) -> dict | None:
    """A team member's own API number that Meta refused on its latest send (e.g. not registered), until a later
    successful send from it or a "Check connection" that finds it fine. {title, fix, since} or None."""
    if not number_id:
        return None
    try:
        r = db.one("SELECT status, error, created_at FROM messages WHERE direction = 'out' AND provider = 'meta-cloud' "
                   "AND from_number_id = ? AND status <> 'uncertain' ORDER BY id DESC LIMIT 1", (number_id,))
    except Exception:  # noqa: BLE001
        return None
    if not r or r["status"] != "failed":
        return None
    e = explain(r["error"])
    if not e["blocking"]:
        return None
    lc = last_check(db) or {}
    u = db.one("SELECT full_name FROM users WHERE wa_phone_number_id = ?", (number_id,))
    line = next((ln for ln in lc.get("lines", []) if u and ln[0] == f"Team number {u['full_name']}"), None)
    if line and line[1] and lc.get("at", "") > r["created_at"]:
        return None
    title = e["title"].replace("The company number", "This number")
    return {"title": title, "since": r["created_at"],
            "fix": e["fix"] + " Until then their messages go from the company number. Or remove the API number "
                              "from their profile to stop using it."}


def last_check(db) -> dict | None:
    raw = _n(db, "SELECT value FROM integration_settings WHERE key = ?", (LAST_CHECK_KEY,))
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def save_check(db, lines: list) -> None:
    from ..timeutil import now_iso
    val = json.dumps({"at": now_iso(), "ok": all(ln[1] for ln in lines),
                      "lines": [[ln[0], bool(ln[1]), ln[2]] for ln in lines]})
    ex = db.one("SELECT id FROM integration_settings WHERE key = ?", (LAST_CHECK_KEY,))
    with db:
        if ex:
            db.update("integration_settings", ex["id"], {"value": val, "updated_at": now_iso()})
        else:
            db.insert("integration_settings", {"key": LAST_CHECK_KEY, "value": val, "is_secret": 0,
                                               "updated_at": now_iso()})


def usable(db, config=None) -> bool:
    """Can messages go out through the company WhatsApp API right now?"""
    from .. import messaging
    if not messaging.whatsapp_status(config)["live"]:
        return False
    if problem(db):
        lc = last_check(db)
        p = problem(db)
        # a successful "Check connection" after the failures means the admin fixed it: try again
        return bool(lc and lc.get("ok") and p and lc["at"] > p["since"])
    return True


def checklist(db, config=None) -> dict:
    """The set-up page: numbered steps, each {key, title, ok, state, detail}. `next` is the first step not done."""
    from .. import messaging
    from ..integrations import secrets_unreadable
    wa = messaging.whatsapp_status(config)
    cfg = lambda k: messaging._cfg(k, config)  # noqa: E731
    lc = last_check(db) or {}
    prob = problem(db)
    steps = []

    def step(key, title, ok, detail, state=None):
        steps.append({"key": key, "title": title, "ok": ok, "state": state or ("done" if ok else "todo"),
                      "detail": detail})

    have_token = bool(cfg("WHATSAPP_ACCESS_TOKEN"))
    have_ids = bool(cfg("WHATSAPP_PHONE_NUMBER_ID") and cfg("WHATSAPP_BUSINESS_ACCOUNT_ID"))
    if secrets_unreadable(db):
        step("token", "Access token from Meta", False, "The token saved earlier was locked with an older key and "
             "can't be opened. Paste the token again below and press “Save & find my numbers” — that replaces it.", "bad")
    else:
        step("token", "Access token from Meta", have_token and have_ids,
             ("Saved · company number " + (cfg("WHATSAPP_DISPLAY_NUMBER") or "ID …" + str(cfg(
                 "WHATSAPP_PHONE_NUMBER_ID"))[-4:])) if have_token and have_ids else
             "Paste a permanent token, then press “Find my numbers” — the account and number IDs fill in by themselves."
             if have_token else "Paste a permanent token from Meta (how-to below).")
    if lc:
        bad = [ln for ln in lc.get("lines", []) if not ln[1]]
        step("check", "Connection to Meta", lc.get("ok", False),
             f"Checked {lc['at'][:16].replace('T', ' ')} UTC — all good" if lc.get("ok") else
             f"Checked {lc['at'][:16].replace('T', ' ')} UTC — " + "; ".join(f"{b[0]}: {explain(b[2])['title']}"
                                                                            for b in bad[:2]), None if lc.get("ok") else "bad")
    else:
        step("check", "Connection to Meta", False, "Press “Check connection”.")
    vt, secret = bool(cfg("WHATSAPP_VERIFY_TOKEN")), bool(cfg("WHATSAPP_APP_SECRET"))
    last_in = _n(db, "SELECT MAX(received_at) FROM webhook_events")
    recent_in = bool(last_in and str(last_in) >= to_iso(now_utc() - timedelta(days=3)))
    step("webhook", "Customer messages come into TeamOS (webhook)", vt and secret and recent_in,
         ("Last message from Meta: " + str(last_in)[:16].replace("T", " ") + " UTC") if recent_in else
         ("Not set up: " + ", ".join(x for x, ok in (("app secret", secret), ("verify token", vt)) if not ok))
         if not (vt and secret) else
         f"Nothing received from Meta since {str(last_in)[:10] if last_in else 'ever'} — check the webhook in Meta "
         "(callback URL, verify token, “messages” field ticked).", None if recent_in or not (vt and secret) else "bad")
    if prob:
        step("send", "Messages go out", False, f"{prob['failed']} failed since {prob['since'][:10]}: {prob['title']}. "
             f"{prob['fix']}", "bad")
    else:
        ok_out = _n(db, "SELECT MAX(created_at) FROM messages WHERE direction = 'out' AND provider = 'meta-cloud' "
                        "AND status IN ('provider_accepted', 'sent', 'delivered', 'read')")
        step("send", "Messages go out", bool(ok_out),
             f"Last accepted by Meta: {str(ok_out)[:16].replace('T', ' ')} UTC" if ok_out else
             "Send yourself a test message.")
    step("live", "Switched to live", wa["live"], "Customers receive messages." if wa["live"] else
         "Type GO LIVE when the steps above are done.")
    nxt = next((s for s in steps if not s["ok"]), None)
    return {"steps": steps, "next": nxt, "problem": prob, "usable": usable(db, config), "wa": wa,
            "all_ok": not nxt}


def team_numbers(db) -> list[dict]:
    """Each active team member's WhatsApp set-up in plain words."""
    rows = db.all("SELECT id, full_name, role, wa_number, wa_phone_number_id FROM users WHERE is_active = 1 AND "
                  "role <> 'finance' ORDER BY full_name")
    lc = last_check(db) or {}
    checked = {ln[0]: ln for ln in lc.get("lines", []) if ln[0].startswith("Team number ")}
    out = []
    for u in rows:
        r = dict(u)
        c = checked.get(f"Team number {u['full_name']}")
        tp = team_number_problem(db, u["wa_phone_number_id"])
        if u["wa_phone_number_id"] and tp:
            r["mode"], r["state"] = "api", "bad"
            r["say"] = f"Meta refused this number on {since_text(tp['since'])}: {tp['title']}. {tp['fix']}"
        elif u["wa_phone_number_id"]:
            r["mode"] = "api"
            r["state"] = ("ok" if c[1] else "bad") if c else "unknown"
            r["say"] = (c[2] if c else "Own number on the company WhatsApp API — press “Check connection” to "
                        "confirm it works.")
        elif u["wa_number"]:
            r["mode"], r["state"] = "phone", "ok"
            r["say"] = ("Their WhatsApp / WhatsApp Business app. Customers see this number in automatic messages; "
                        "the WhatsApp buttons open their own app with a ready greeting.")
        else:
            r["mode"], r["state"] = "none", "warn"
            r["say"] = "No number — customers get the company number in automatic messages."
        out.append(r)
    return out


def since_text(iso: str | None) -> str:
    dt = parse_iso(iso) if iso else None
    return dt.strftime("%d %b") if dt else ""
