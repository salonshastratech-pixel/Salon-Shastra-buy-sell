"""Outbound/inbound messaging providers (PRD §10; Milestone 7).

WhatsApp:
  * MockWhatsAppProvider — default. Records exactly what would be sent; nothing leaves the server.
  * MetaCloudProvider    — official Meta WhatsApp Cloud API adapter. Used ONLY when every credential is configured
                           AND WHATSAPP_LIVE_APPROVED=1. It has not been run against Meta from this codebase yet
                           (no approved account), so the integration page reports it honestly (UAT-48).
E-mail:
  * OutboxEmailProvider  — default. Messages stay in the outbox marked "held" (no mail server configured).
  * SmtpEmailProvider    — used when SMTP_HOST etc. are configured.

A provider acknowledgement is never treated as delivery; a timeout is "uncertain" and is never blindly resent
(§10.3, UAT-25).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import uuid

PROVIDER_NAME = "mock-whatsapp"
PROVIDER_LABEL = "TEST-ONLY mock WhatsApp provider — no message leaves this server"
GRAPH_VERSION = "v21.0"

# Starting template library (PRD §10.4). Seeded into message_templates as LOCAL drafts/approvals; a live account must
# get each one approved by Meta and record its provider name before live use. Text never promises a deal, a return or
# buyer availability.
TEMPLATES = {
    "deep_form_link": ("Detailed form link", "service",
                       "Hello {name}, this is {sender} from Salon Shastra. As discussed, please share your details "
                       "securely using this personal link: {link} . It expires on {expires}. Reply STOP to opt out."),
    "targeted_request": ("Specific details request", "service",
                         "Hello {name}, this is {sender} from Salon Shastra. To move forward we need a few specific "
                         "details. Please use this personal link: {link} (expires {expires}). Reply STOP to opt out."),
    "teaser_share": ("Confidential salon summary", "service",
                     "Hello {name}, this is {sender} from Salon Shastra. Here is a confidential summary of a salon that "
                     "may fit your requirements: {link} (valid till {expires}). Reply STOP to opt out."),
    "enquiry_ack": ("Enquiry acknowledgement", "service",
                    "Hello {name}, thank you for contacting Salon Shastra. {sender} from our team will call you shortly. "
                    "Reply STOP to opt out."),
    "callback_request": ("Call-back request", "service",
                         "Hello {name}, this is {sender} from Salon Shastra. We tried to reach you about your enquiry. "
                         "When is a good time to call? Reply STOP to opt out."),
    "incomplete_form": ("Incomplete form reminder", "service",
                        "Hello {name}, a gentle reminder from Salon Shastra: your form is not complete yet. You can "
                        "continue with the same link we shared earlier. Reply STOP to opt out."),
    "visit_confirm": ("Visit confirmation", "service",
                      "Hello {name}, this is {sender} from Salon Shastra confirming your visit on {when}. Reply here if "
                      "you need to change it. Reply STOP to opt out."),
    "inactive_followup": ("Polite follow-up", "marketing",
                          "Hello {name}, this is {sender} from Salon Shastra checking in. Are you still exploring your "
                          "salon plans? Reply STOP to opt out."),
    "call_thanks_seller": ("After call — seller thank-you", "service",
                           "Hello {name}, this is {sender} from Salon Shastra. Thank you for speaking with me today. As "
                           "discussed, we handle your salon sale confidentially: your salon's name is never shared without "
                           "your approval. Save this number to reach me directly. Reply STOP to opt out."),
    "call_thanks_buyer": ("After call — buyer thank-you", "service",
                          "Hello {name}, this is {sender} from Salon Shastra. Thank you for your time today. I will "
                          "shortlist salons that fit your budget and preferred areas and share confidential summaries "
                          "with you. Save this number to reach me directly. Reply STOP to opt out."),
    "callback_confirm": ("Call-back confirmation", "service",
                         "Hello {name}, this is {sender} from Salon Shastra. As requested, I will call you back on "
                         "{when}. Reply here if another time suits you better. Reply STOP to opt out."),
    "docs_checklist": ("Seller documents checklist", "service",
                       "Hello {name}, this is {sender} from Salon Shastra. Thank you for the details. To verify your "
                       "salon and move ahead, please keep these ready: rent agreement, last 6 months' sales summary and "
                       "the equipment list. Reply STOP to opt out."),
    "funds_proof": ("Buyer proof-of-funds request", "service",
                    "Hello {name}, this is {sender} from Salon Shastra. To show you serious options first, please keep "
                    "proof of funds ready (bank statement or loan sanction letter). I will share a secure link to upload "
                    "it. Reply STOP to opt out."),
    "listing_live": ("Listing is live (seller)", "service",
                     "Hello {name}, this is {sender} from Salon Shastra. Your salon is now listed confidentially with us. "
                     "We will speak to you before any detail is shared with a buyer. Reply STOP to opt out."),
    "shortlist_update": ("Shortlist in progress (buyer)", "service",
                         "Hello {name}, this is {sender} from Salon Shastra. I am shortlisting salons in {area} within "
                         "your budget and will send confidential summaries soon. Reply STOP to opt out."),
    "next_steps": ("After call — next steps", "service",
                   "Hello {name}, this is {sender} from Salon Shastra. Thank you for your time today. I will follow up "
                   "with the next steps as discussed. Reply STOP to opt out."),
    "welcome_direct": ("New enquiry welcome (with advisor's number)", "service",
                       "Hello {name}, thank you for contacting Salon Shastra. I am {sender}, your advisor. I will call "
                       "you shortly. You can also call or WhatsApp me directly on {phone}. Reply STOP to opt out."),
    "missed_call_direct": ("Missed call (with advisor's number)", "service",
                           "Hello {name}, this is {sender} from Salon Shastra. I just tried calling you about your "
                           "enquiry. Please reply here with a good time to talk, or call me directly on {phone}. "
                           "Reply STOP to opt out."),
    "thanks_direct_seller": ("After call - seller thank-you (with advisor's number)", "service",
                             "Hello {name}, this is {sender} from Salon Shastra. Thank you for speaking with me today. "
                             "Your salon sale stays confidential: your salon's name is never shared without your "
                             "approval. For anything, call or WhatsApp me directly on {phone}. Reply STOP to opt out."),
    "thanks_direct_buyer": ("After call - investor thank-you (with advisor's number)", "service",
                            "Hello {name}, this is {sender} from Salon Shastra. Thank you for your time today. I will "
                            "share options that fit your budget and preferred areas. For anything, call or WhatsApp me "
                            "directly on {phone}. Reply STOP to opt out."),
    "form_link_direct": ("Detailed form link (with advisor's number)", "service",
                         "Hello {name}, this is {sender} from Salon Shastra. As discussed, please share your details "
                         "securely using this personal link: {link} . It is valid till {expires}. If you need any help "
                         "filling it, call or WhatsApp me on {phone}. Reply STOP to opt out."),
    "form_reminder_direct": ("Form reminder with link (with advisor's number)", "service",
                             "Hello {name}, a gentle reminder from {sender} at Salon Shastra: your form is not complete "
                             "yet. Your answers so far are saved - please continue here: {link} (valid till {expires}). "
                             "Need help? Call or WhatsApp me on {phone}. Reply STOP to opt out."),
    "callback_confirm_direct": ("Call-back confirmation (with advisor's number)", "service",
                                "Hello {name}, this is {sender} from Salon Shastra. As requested, I will call you back "
                                "on {when}. If you need me before that, call or WhatsApp me on {phone}. Reply STOP to "
                                "opt out."),
    "visit_reminder_direct": ("Visit / meeting reminder (with advisor's number)", "service",
                              "Hello {name}, this is {sender} from Salon Shastra. A reminder of your visit on {when}. "
                              "If anything changes, call or WhatsApp me on {phone}. Reply STOP to opt out."),
    "next_steps_direct": ("Next steps (with advisor's number)", "service",
                          "Hello {name}, this is {sender} from Salon Shastra. Thank you for your time today. I will "
                          "follow up with the next steps as discussed. You can reach me directly on {phone}. Reply STOP "
                          "to opt out."),
    "docs_checklist_direct": ("Seller documents checklist (with advisor's number)", "service",
                              "Hello {name}, this is {sender} from Salon Shastra. To verify your salon and move ahead, "
                              "please keep these ready: rent agreement, last 6 months' sales summary and the equipment "
                              "list. Questions? Call or WhatsApp me on {phone}. Reply STOP to opt out."),
    "funds_proof_direct": ("Buyer proof-of-funds request (with advisor's number)", "service",
                           "Hello {name}, this is {sender} from Salon Shastra. To show you serious options first, please "
                           "keep proof of funds ready (bank statement or loan sanction letter). Questions? Call or "
                           "WhatsApp me on {phone}. Reply STOP to opt out."),
    "listing_live_direct": ("Listing is live (with advisor's number)", "service",
                            "Hello {name}, this is {sender} from Salon Shastra. Your salon is now listed confidentially "
                            "with us. We will speak to you before any detail is shared with a buyer. For anything, call "
                            "or WhatsApp me on {phone}. Reply STOP to opt out."),
    "shortlist_update_direct": ("Shortlist in progress (with advisor's number)", "service",
                                "Hello {name}, this is {sender} from Salon Shastra. I am shortlisting salons in {area} "
                                "within your budget and will send confidential summaries soon. For anything, call or "
                                "WhatsApp me on {phone}. Reply STOP to opt out."),
    "enquiry_followup_direct": ("Follow-up on a WhatsApp enquiry (with advisor's number)", "service",
                                "Hello {name}, this is {sender} from Salon Shastra. You asked us about {topic} on "
                                "WhatsApp. Shall we continue? Reply here, or call me directly on {phone}. Reply STOP "
                                "to opt out."),
    "details_pending_direct": ("Details half-shared (with advisor's number)", "service",
                               "Hello {name}, this is {sender} from Salon Shastra. Thank you for the details you "
                               "shared about {topic}. A few more will help me guide you well. Reply here to continue, "
                               "or call me on {phone}. Reply STOP to opt out."),
    "visit_booked_direct": ("Visit / meeting booked (with advisor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra. Your visit is booked for {when}. I will share the'
        ' exact location before that. If anything changes, call or WhatsApp me on {phone}. Reply STOP to opt '
        'out.'),
    "visit_missed_direct": ("Missed visit - rebook (with advisor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra. We missed you at the visit planned for {when}. Sh'
        'all we fix another time? Reply here or call me on {phone}. Reply STOP to opt out.'),
    "buyer_interest_direct": ("Seller - a buyer is interested (with advisor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra. Good news: a verified buyer is interested in a sa'
        "lon like yours. Your salon's name stays confidential. I will call you about the next steps, or reach"
        ' me on {phone}. Reply STOP to opt out.'),
    "interview_booked_direct": ("Job - interview fixed (with advisor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra. Your interview is fixed for {when}. I will share '
        "the salon's address before that. For anything, call or WhatsApp me on {phone}. Reply STOP to opt out"
        '.'),
    "shortlisted_job_direct": ("Job - profile shortlisted (with advisor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra. Your profile is shortlisted for salon openings. I'
        ' will call you with the details, or reach me on {phone}. Reply STOP to opt out.'),
    "demo_booked_direct": ("Academy - demo class booked (with counsellor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra Academy. Your demo class is booked for {when}. If '
        'anything changes, call or WhatsApp me on {phone}. Reply STOP to opt out.'),
    "enrolled_welcome_direct": ("Academy - enrolled welcome (with counsellor's number)", "service",
        'Hello {name}, welcome to Salon Shastra Academy! This is {sender}, your counsellor. Your batch detail'
        's will follow. For anything, call or WhatsApp me on {phone}. Reply STOP to opt out.'),
    "closed_thanks_direct": ("Enquiry paused - door open (with advisor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra. Thank you for your time. We have paused your enqu'
        'iry for now. Whenever you are ready, reply here or call me on {phone}. Reply STOP to opt out.'),
    "closed_won_direct": ("Deal done - thank you (with advisor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra. Congratulations, and thank you for trusting us! F'
        'or anything you need after the handover, call or WhatsApp me on {phone}. Reply STOP to opt out.'),
    "academy_followup_direct": ("Academy - course follow-up (with counsellor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra Academy. You asked about our courses. New batches '
        'are starting soon. Shall I share the details? Reply here or call me on {phone}. Reply STOP to opt ou'
        't.'),
    "seminar_followup_direct": ("Seminar - enquiry follow-up (with counsellor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra Academy. You asked about our online masterclass on {when}'
        '. Would you like to register? Reply here or call me on {phone}. Reply STOP to opt out.'),
    "seminar_registered_direct": ("Seminar - seat confirmed (with counsellor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra Academy. Your seat for the online masterclass on {when} '
        'is confirmed. We will send you the joining link before the class. For anything, call or WhatsApp me on '
        '{phone}. Reply STOP to opt out.'),
    "seminar_reminder_direct": ("Seminar - class reminder with joining link (with counsellor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra Academy. Reminder: your online masterclass is on {when}.'
        ' Join here: {link} . If you need help joining, call or WhatsApp me on {phone}. Reply STOP to opt out.'),
    "seminar_thanks_direct": ("Seminar - thank you and e-certificate (with counsellor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra Academy. Thank you for attending the online masterclass!'
        ' Your e-certificate will be shared with you soon. For any questions, call or WhatsApp me on {phone}. Reply '
        'STOP to opt out.'),
    "job_openings_direct": ("Job - new openings (with advisor's number)", "service",
        'Hello {name}, this is {sender} from Salon Shastra. We have new salon openings that may suit you. Sha'
        'll I share the details? Reply here or call me on {phone}. Reply STOP to opt out.'),
    "franchise_invite": ("Franchise & partnership invite (marketing)", "marketing",
                         "Hello {name}, Salon Shastra is partnering with investors to open and run profitable salons in "
                         "{area}. We handle hiring, training and launch. Reply YES for a short call with our advisor. "
                         "Reply STOP to opt out."),
    "seller_valuation_invite": ("Free confidential salon valuation (marketing)", "marketing",
                                "Hello {name}, thinking of selling your salon or bringing in a partner? Salon Shastra "
                                "gives salon owners a free, confidential valuation and finds serious buyers. Reply YES "
                                "for a call. Reply STOP to opt out."),
    "optout_confirm": ("Opt-out confirmation", "service",
                       "You will not receive further messages from Salon Shastra. Reply START if you change your mind."),
    "market_update": ("Market update (marketing)", "marketing",
                      "Hello {name}, Salon Shastra has new salons available in {area}. Reply YES if you would like a "
                      "call. Reply STOP to opt out."),
}
from .domain.utility_msgs import TEMPLATES as _UTILITY_TEMPLATES  # noqa: E402 — the utility versions (utility_msgs.py)
TEMPLATES.update(_UTILITY_TEMPLATES)
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def placeholders(body: str) -> list[str]:
    return sorted(set(PLACEHOLDER.findall(body or "")))


def ordered_placeholders(body: str) -> list[str]:
    """Placeholders in order of first appearance = Meta's {{1}}, {{2}} … parameter order for the approved template."""
    return list(dict.fromkeys(PLACEHOLDER.findall(body or "")))


def render(body_or_key: str, variables: dict) -> str:
    body = TEMPLATES[body_or_key][2] if body_or_key in TEMPLATES else body_or_key
    return PLACEHOLDER.sub(lambda m: str(variables.get(m.group(1), m.group(0))), body)


class ProviderTimeout(Exception):
    """The provider did not answer in time: the message MAY have been sent (status 'uncertain')."""


class MockWhatsAppProvider:
    name = PROVIDER_NAME
    label = PROVIDER_LABEL
    is_live = False

    def send(self, to_phone: str, body: str, template: str | None = None, **_live_only) -> dict:
        if not to_phone:
            return {"status": "failed", "detail": "No phone number"}
        return {"status": "provider_accepted", "provider_message_id": f"mock-{uuid.uuid4().hex[:16]}",
                "detail": PROVIDER_LABEL}

    def send_payload(self, to_phone: str, payload: dict, from_number_id: str | None = None) -> dict:
        self.last_payload = payload          # tests look at what would have gone to Meta
        return self.send(to_phone, json.dumps(payload)[:200])

    # backwards-compatible helper used by earlier milestones
    def send_template(self, to_phone: str, template_key: str, variables: dict) -> dict:
        if template_key not in TEMPLATES:
            return {"status": "failed", "detail": f"Unknown template {template_key}"}
        return self.send(to_phone, render(template_key, variables), template_key)


class MetaCloudProvider:
    """Official WhatsApp Cloud API (graph.facebook.com). Templates must be approved by Meta; free text only inside the
    24-hour customer-service window (checked by the caller)."""
    name = "meta-cloud"
    is_live = True

    def __init__(self, phone_number_id: str, token: str, timeout: float = 10):
        self.phone_number_id, self.token, self.timeout = phone_number_id, token, timeout
        self.label = f"Meta WhatsApp Cloud API (number id …{phone_number_id[-4:]})"

    def send(self, to_phone: str, body: str, template: str | None = None, template_name: str | None = None,
             language: str = "en", params: list[str] | None = None, from_number_id: str | None = None) -> dict:
        import socket
        import urllib.error
        import urllib.request
        if template_name:
            payload = {"messaging_product": "whatsapp", "to": to_phone.lstrip("+"), "type": "template",
                       "template": {"name": template_name, "language": {"code": language}}}
            if params:
                payload["template"]["components"] = [{"type": "body", "parameters": [{"type": "text", "text": p}
                                                                                      for p in params]}]
        else:
            payload = {"messaging_product": "whatsapp", "to": to_phone.lstrip("+"), "type": "text",
                       "text": {"body": body}}
        return self._post(payload, from_number_id)

    def send_payload(self, to_phone: str, payload: dict, from_number_id: str | None = None) -> dict:
        """Any message type inside the 24-hour window: interactive buttons / list, image, video, audio, document."""
        return self._post({"messaging_product": "whatsapp", "recipient_type": "individual",
                           "to": to_phone.lstrip("+"), **payload}, from_number_id)

    def _post(self, payload: dict, from_number_id: str | None = None) -> dict:
        import socket
        import urllib.error
        import urllib.request
        req = urllib.request.Request(
            f"https://graph.facebook.com/{GRAPH_VERSION}/{from_number_id or self.phone_number_id}/messages",
            data=json.dumps(payload).encode(), method="POST",
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = json.loads(r.read().decode())
            return {"status": "provider_accepted", "provider_message_id": data["messages"][0]["id"],
                    "detail": "Accepted by Meta (not yet delivered)"}
        except (socket.timeout, TimeoutError) as e:
            raise ProviderTimeout(str(e))
        except urllib.error.HTTPError as e:
            return {"status": "failed", "detail": f"Meta error {e.code}: {e.read().decode()[:300]}"}
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)):
                raise ProviderTimeout(str(e.reason))
            return {"status": "failed", "detail": f"Network error: {e.reason}"}


WA_SETTINGS = ["WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_ACCESS_TOKEN", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN"]


def _graph(method: str, path: str, token: str, timeout: float = 15) -> tuple[bool, dict]:
    """One Graph API call with the saved token (never shown). Returns (ok, json or {'error': text})."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(f"https://graph.facebook.com/{GRAPH_VERSION}/{path}", method=method,
                                 data=b"" if method == "POST" else None,
                                 headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode()).get("error", {})
            return False, {"error": f"{err.get('message', e.code)} (code {err.get('code', e.code)})"}
        except Exception:  # noqa: BLE001
            return False, {"error": f"HTTP {e.code}"}
    except Exception as e:  # noqa: BLE001 — network trouble is reported, never raised to the page
        return False, {"error": str(e)[:200]}


NEEDED_SCOPES = ("whatsapp_business_messaging", "whatsapp_business_management")


def token_info(token: str) -> dict:
    """What Meta says about a token: valid?, expiry, permissions, and the WhatsApp accounts it can reach.
    {ok, error?, expires ('never' / ISO date), missing [scopes], wabas [ids]}"""
    from urllib.parse import quote
    ok, d = _graph("GET", f"debug_token?input_token={quote(token)}", token)
    if not ok:
        return {"ok": False, "error": d.get("error", "Meta did not answer")}
    d = d.get("data") or {}
    if not d.get("is_valid"):
        return {"ok": False, "error": ((d.get("error") or {}).get("message") or "Meta says the token is not valid "
                                       "(code 190)")}
    scopes = set(d.get("scopes") or [])
    wabas = []
    for g in d.get("granular_scopes") or []:
        if g.get("scope") == "whatsapp_business_management":
            wabas += [str(t) for t in g.get("target_ids") or []]
    exp = d.get("expires_at") or 0
    import datetime as _dt
    return {"ok": True, "missing": [s for s in NEEDED_SCOPES if s not in scopes], "wabas": wabas,
            "expires": "never" if not exp else _dt.datetime.fromtimestamp(exp, _dt.timezone.utc).strftime("%Y-%m-%d"),
            "app": d.get("application")}


def discover(token: str) -> dict:
    """From the token alone: the WhatsApp accounts and their numbers, so nobody has to copy IDs by hand.
    {ok, error?, token: token_info, accounts: [{id, name, numbers: [{id, number, name, platform, status}]}]}"""
    info = token_info(token)
    if not info["ok"]:
        return {"ok": False, "error": info["error"], "token": info, "accounts": []}
    accounts = []
    for waba in info["wabas"]:
        ok, acc = _graph("GET", f"{waba}?fields=name", token)
        ok2, nums = _graph("GET", f"{waba}/phone_numbers?fields=id,display_phone_number,verified_name,platform_type,"
                                  "status,quality_rating", token)
        accounts.append({"id": waba, "name": acc.get("name") if ok else None,
                         "numbers": [{"id": n.get("id"), "number": n.get("display_phone_number"),
                                      "name": n.get("verified_name"), "platform": n.get("platform_type"),
                                      "status": n.get("status")} for n in (nums.get("data") or [])] if ok2 else [],
                         "error": None if ok2 else nums.get("error")})
    return {"ok": True, "token": info, "accounts": accounts,
            "error": None if accounts else "The token can't see any WhatsApp account — in System users → TeamOS → "
            "Assign assets, add the WhatsApp account with Full control, then make the token again."}


def connect_and_check(config=None, team: list | None = None) -> list[tuple[str, bool, str]]:
    """Admin button: make sure Meta sends this WhatsApp account's messages to our app (subscribed_apps), and report
    the token, the number's state and each team member's own API number. Only uses the saved IDs and token; returns
    readable lines (label, ok, detail)."""
    token = _cfg("WHATSAPP_ACCESS_TOKEN", config)
    waba = _cfg("WHATSAPP_BUSINESS_ACCOUNT_ID", config)
    pid = _cfg("WHATSAPP_PHONE_NUMBER_ID", config)
    if not token:
        return [("Access token", False, "No access token saved yet — paste it in step 1.")]
    out = []
    ti = token_info(token)
    if not ti["ok"]:
        return [("Access token", False, ti["error"])]
    out.append(("Access token", not ti["missing"],
                f"valid · expires {ti['expires']}" + (f" · missing permission: {', '.join(ti['missing'])}"
                                                      if ti["missing"] else " · both WhatsApp permissions")))
    if ti["expires"] != "never":
        out.append(("Token lasts forever", False, f"This token expires on {ti['expires']} — make a system-user token "
                    "with expiry “Never” so WhatsApp doesn't stop by itself."))
    if not (waba and pid):
        out.append(("Account and number IDs", False, "Not filled in — press “Find my numbers”."))
        return out
    if ti["wabas"] and waba not in ti["wabas"]:
        out.append(("Account ID", False, f"This token can't reach WhatsApp account {waba} — press “Find my numbers” "
                    "or give the system user access to it (Assign assets → Full control)."))
    ok, num = _graph("GET", f"{pid}?fields=display_phone_number,verified_name,name_status,quality_rating,"
                            "platform_type,code_verification_status,status", token)
    if ok:
        plat = num.get("platform_type")
        out.append(("Number", True, f"{num.get('display_phone_number')} · {num.get('verified_name')} · name "
                    f"{(num.get('name_status') or '').lower().replace('_', ' ') or '—'} · quality "
                    f"{(num.get('quality_rating') or '—').lower()}"))
        out.append(("On the Cloud API", plat == "CLOUD_API",
                    "Yes" if plat == "CLOUD_API" else f"No ({plat or 'unknown'}) — the number is registered elsewhere "
                    "(e.g. another provider's system or the WhatsApp Business app). It must be moved to the Cloud API."))
    else:
        out.append(("Number", False, num["error"] + " — check the phone number ID and that the token has "
                    "whatsapp_business_management and whatsapp_business_messaging."))
    ok, sub = _graph("POST", f"{waba}/subscribed_apps", token)
    out.append(("Messages sent to TeamOS", ok and sub.get("success", False),
                "Yes — this WhatsApp account's messages now come to TeamOS" if ok and sub.get("success")
                else (sub.get("error") or "Meta did not confirm")))
    ok, apps = _graph("GET", f"{waba}/subscribed_apps", token)
    if ok:
        names = [(a.get("whatsapp_business_api_data") or {}).get("name") or (a.get("whatsapp_business_api_data") or {}).get("id")
                 for a in apps.get("data", [])]
        out.append(("Apps receiving this account's messages", True, ", ".join(n for n in names if n) or "none"))
    st = meta_standing(config)
    if not st.get("error"):
        out.append(("Meta standing", (st.get("quality") or "").upper() != "RED",
                    f"quality {(st.get('quality') or 'unknown').lower()} · limit "
                    f"{TIER_LABEL.get(st.get('tier'), st.get('tier') or 'not reported')} · business verification "
                    f"{(st.get('verification') or 'unknown').lower().replace('_', ' ')}"))
        out.append(("_standing", True, json.dumps(st)))
    for u in team or []:
        nid = u.get("wa_phone_number_id")
        if not nid:
            continue
        ok, n = _graph("GET", f"{nid}?fields=display_phone_number,platform_type,status", token)
        if not ok:
            out.append((f"Team number {u['full_name']}", False, f"Meta doesn't know number ID {nid} for this token "
                        f"({n.get('error')}). If this is their WhatsApp Business app on the phone, clear the Meta "
                        "phone number ID and keep only the number."))
        else:
            good = n.get("platform_type") == "CLOUD_API" and (n.get("status") or "CONNECTED") in ("CONNECTED",)
            out.append((f"Team number {u['full_name']}", good,
                        f"{n.get('display_phone_number')} works on the company API" if good else
                        f"{n.get('display_phone_number')} is not ready on the Cloud API "
                        f"({n.get('platform_type') or '?'} · {(n.get('status') or '?').lower()}). Messages from "
                        "this person go wrong until it is — or clear the Meta phone number ID to use the company "
                        "number."))
    return out


# Meta's daily limit on business-started conversations (unique people in 24 hours) for each tier
TIER_CAP = {"TIER_50": 50, "TIER_250": 250, "TIER_1K": 1000, "TIER_2K": 2000, "TIER_10K": 10000,
            "TIER_100K": 100000, "TIER_UNLIMITED": None}
TIER_LABEL = {"TIER_50": "50 people a day", "TIER_250": "250 people a day", "TIER_1K": "1,000 people a day",
              "TIER_2K": "2,000 people a day", "TIER_10K": "10,000 people a day",
              "TIER_100K": "100,000 people a day", "TIER_UNLIMITED": "unlimited"}
STANDING_KEY = "WHATSAPP_STANDING"


def meta_standing(config=None) -> dict:
    """The account's standing with Meta: quality rating, daily messaging limit, throughput, display-name and business
    verification. Read-only; uses the saved IDs and token."""
    token = _cfg("WHATSAPP_ACCESS_TOKEN", config)
    waba = _cfg("WHATSAPP_BUSINESS_ACCOUNT_ID", config)
    pid = _cfg("WHATSAPP_PHONE_NUMBER_ID", config)
    if not (token and pid):
        return {"error": "WhatsApp is not set up yet"}
    ok, num = _graph("GET", f"{pid}?fields=display_phone_number,verified_name,name_status,quality_rating,"
                            "messaging_limit_tier,throughput,platform_type,status", token)
    if not ok:
        return {"error": num.get("error", "Meta did not answer")}
    out = {"number": num.get("display_phone_number"), "name": num.get("verified_name"),
           "name_status": num.get("name_status"), "quality": num.get("quality_rating"),
           "tier": num.get("messaging_limit_tier"), "throughput": (num.get("throughput") or {}).get("level"),
           "status": num.get("status"), "platform": num.get("platform_type"), "checked_at": __import__(
               "teamos.timeutil", fromlist=["now_iso"]).now_iso()}
    if waba:
        ok, acc = _graph("GET", f"{waba}?fields=name,business_verification_status,account_review_status", token)
        if ok:
            out.update({"verification": acc.get("business_verification_status"),
                        "review": acc.get("account_review_status"), "account": acc.get("name")})
        ok, h = _graph("GET", f"{waba}?fields=health_status", token)
        if ok and h.get("health_status"):
            out["can_send"] = (h["health_status"] or {}).get("can_send_message")
        if not out.get("tier"):
            # Meta now sets the daily limit for the whole business portfolio, not per number
            ok, ob = _graph("GET", f"{waba}?fields=owner_business_info", token)
            biz = ((ob or {}).get("owner_business_info") or {}).get("id") if ok else None
            if biz:
                ok, lim = _graph("GET", f"{biz}?fields=whatsapp_business_manager_messaging_limit", token)
                if ok and lim.get("whatsapp_business_manager_messaging_limit"):
                    out["tier"] = lim["whatsapp_business_manager_messaging_limit"]
                    out["tier_source"] = "business portfolio"
    return out


def save_standing(db, st: dict) -> None:
    from .timeutil import now_iso
    val = json.dumps(st)
    ex = db.one("SELECT id FROM integration_settings WHERE key = ?", (STANDING_KEY,))
    with db:
        if ex:
            db.update("integration_settings", ex["id"], {"value": val, "updated_at": now_iso()})
        else:
            db.insert("integration_settings", {"key": STANDING_KEY, "value": val, "is_secret": 0,
                                               "updated_at": now_iso()})


LIMIT_KEY = "WHATSAPP_DAILY_LIMIT"      # entered by an admin from WhatsApp Manager when Meta's API doesn't say
LIMIT_CHOICES = ["TIER_250", "TIER_1K", "TIER_2K", "TIER_10K", "TIER_100K", "TIER_UNLIMITED"]


def manual_limit(db) -> str | None:
    v = db.scalar("SELECT value FROM integration_settings WHERE key = ?", (LIMIT_KEY,))
    return v if v in TIER_CAP else None


def set_manual_limit(db, actor, tier: str | None) -> None:
    from . import audit
    from .timeutil import now_iso
    if tier and tier not in LIMIT_CHOICES:
        raise ValueError("Choose a limit from the list.")
    ex = db.one("SELECT id FROM integration_settings WHERE key = ?", (LIMIT_KEY,))
    with db:
        if ex:
            db.update("integration_settings", ex["id"], {"value": tier or "", "updated_by": actor["id"],
                                                         "updated_at": now_iso()})
        else:
            db.insert("integration_settings", {"key": LIMIT_KEY, "value": tier or "", "is_secret": 0,
                                               "updated_by": actor["id"], "updated_at": now_iso()})
        audit.record(db, actor["id"], "integration.whatsapp_limit", None, None, {"tier": tier})


def standing(db) -> dict | None:
    """Last saved standing, with plain-language labels and the daily limit (Meta's figure first, else the one an
    admin entered from WhatsApp Manager, else Meta's starting 250)."""
    raw = db.scalar("SELECT value FROM integration_settings WHERE key = ?", (STANDING_KEY,))
    manual = manual_limit(db)
    try:
        st = json.loads(raw) if raw else {}
    except ValueError:
        st = {}
    if not st and not manual:
        return None
    tier = st.get("tier")
    st["manual"] = manual
    if tier:
        st["cap"], st["tier_label"] = TIER_CAP.get(tier, 250), TIER_LABEL.get(tier, tier)
    elif manual:
        st["cap"], st["tier_label"] = TIER_CAP[manual], TIER_LABEL[manual] + " (entered from WhatsApp Manager)"
    else:
        st["cap"], st["tier_label"] = 250, "not reported by Meta (assuming 250 a day)"
    st["from_meta"] = bool(tier)
    return st


def daily_cap(db) -> int | None:
    st = standing(db)
    return st["cap"] if st else 250


def send_test(to_phone: str, config=None) -> dict:
    """The admin's own test - goes through Meta for real once the settings are filled in, even before 'live'
    (nothing reaches customers). Inside 24 h of the admin messaging the number: a text; otherwise Meta's
    hello_world template."""
    missing = [k for k in ("WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_ACCESS_TOKEN") if not _cfg(k, config)]
    if missing:
        r = MockWhatsAppProvider().send(to_phone, "TeamOS test message", None)
        return {**r, "status": "simulated_only", "detail": "not sent: " + ", ".join(missing) + " can't be read "
                "on this server — nothing went to WhatsApp"}
    p = MetaCloudProvider(_cfg("WHATSAPP_PHONE_NUMBER_ID", config), _cfg("WHATSAPP_ACCESS_TOKEN", config))
    res = p.send(to_phone, "✅ TeamOS test message — Salon Shastra WhatsApp is connected.", None)
    if res["status"] == "failed" and ("131047" in res.get("detail", "") or "re-engagement" in res.get("detail", "").lower()
                                      or "24 hours" in res.get("detail", "")):
        res = p.send(to_phone, "", None, template_name="hello_world", language="en_US")
    return res


def _cfg(key, config=None):
    """Server config / environment first (operators can always override), then values saved by an admin in
    Admin → Integrations (secrets decrypted only here)."""
    if config is not None and config.get(key) not in (None, ""):
        return config.get(key)
    if os.environ.get(key):
        return os.environ.get(key)
    return _admin_setting(key)


def _admin_setting(key):
    try:
        from flask import g, has_app_context
        if not has_app_context():
            return None
        if "_integration_overlay" not in g:
            from .db import get_db
            from .integrations import overlay
            g._integration_overlay = overlay(get_db())
        return g._integration_overlay.get(key) or None
    except Exception:  # never let settings lookup break a page
        return None


def setting(key):
    """Current value of an integration setting for this request (app config → env → admin-saved)."""
    from flask import current_app, has_app_context
    return _cfg(key, current_app.config if has_app_context() else None)


def public_base(request) -> str:
    """Address used in customer links: the configured public address, else the address of this request."""
    return (setting("PUBLIC_BASE_URL") or request.host_url).rstrip("/")


def whatsapp_status(config=None) -> dict:
    missing = [k for k in WA_SETTINGS if not _cfg(k, config)]
    approved = _cfg("WHATSAPP_LIVE_APPROVED", config) == "1"
    live = not missing and approved
    if live:
        label = "LIVE — Meta WhatsApp Cloud API"
        note = "Messages are sent to real customers. Only Meta-approved templates can start a conversation."
    elif not missing:
        label = "Configured but NOT approved for live use — test-only mock in use"
        note = "Credentials are present, but WHATSAPP_LIVE_APPROVED is not set. Nothing is sent to customers."
    else:
        label = "Test-only — mock provider (not connected to WhatsApp)"
        note = "No Meta account is connected. Every 'sent' message is a simulation recorded for testing."
    return {"live": live, "label": label, "note": note, "missing": missing, "approved_flag": approved,
            "provider": "meta-cloud" if live else PROVIDER_NAME}


class StoppedWhatsAppProvider:
    """An admin pressed "Stop sending": nothing goes to the WhatsApp API; each attempt is recorded as not sent."""
    name = "stopped"
    label = "WhatsApp sending is stopped by an admin"
    is_live = False
    DETAIL = "Not sent — WhatsApp sending is stopped by an admin (WhatsApp → Start sending)."

    def send(self, to_phone: str, body: str, template: str | None = None, **_live_only) -> dict:
        return {"status": "suppressed", "detail": self.DETAIL}

    def send_payload(self, to_phone: str, payload: dict, from_number_id: str | None = None) -> dict:
        return {"status": "suppressed", "detail": self.DETAIL}


def provider(config=None):
    from .domain.wa_switch import stopped_now
    if stopped_now():
        return StoppedWhatsAppProvider()
    st = whatsapp_status(config)
    if st["live"]:
        return MetaCloudProvider(_cfg("WHATSAPP_PHONE_NUMBER_ID", config), _cfg("WHATSAPP_ACCESS_TOKEN", config))
    return MockWhatsAppProvider()


def verify_signature(app_secret: str | None, raw_body: bytes, header: str | None) -> bool:
    """Meta signs webhook bodies with X-Hub-Signature-256: sha256=<hmac>. Reject anything unsigned or wrong."""
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


# -- E-mail ---------------------------------------------------------------------------------
class OutboxEmailProvider:
    name = "outbox"
    is_live = False
    label = "Test-only — e-mails are kept in the outbox (no mail server configured)"

    def send(self, to_addr, subject, body) -> dict:
        return {"status": "held", "detail": self.label}


class SmtpEmailProvider:
    name = "smtp"
    is_live = True

    def __init__(self, host, port, user, password, sender):
        self.host, self.port, self.user, self.password, self.sender = host, int(port or 587), user, password, sender
        self.label = f"SMTP via {host}"

    def send(self, to_addr, subject, body) -> dict:
        import smtplib
        from email.message import EmailMessage
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, to_addr, subject
        msg.set_content(body)
        try:
            if self.port == 465:  # implicit TLS (Hostinger, Zoho, …)
                conn = smtplib.SMTP_SSL(self.host, self.port, timeout=15)
            else:
                conn = smtplib.SMTP(self.host, self.port, timeout=15)
            with conn as s:
                if self.port != 465:
                    s.starttls()
                if self.user:
                    s.login(self.user, self.password)
                s.send_message(msg)
            return {"status": "sent"}
        except Exception as e:  # noqa: BLE001 — provider failures must be visible, not crash the job
            return {"status": "failed", "detail": str(e)[:300]}


def email_provider(config=None):
    host = _cfg("SMTP_HOST", config)
    # a username without its password is not usable yet — keep e-mails in the outbox instead of failing them
    if host and _cfg("SMTP_FROM", config) and (not _cfg("SMTP_USER", config) or _cfg("SMTP_PASSWORD", config)):
        return SmtpEmailProvider(host, _cfg("SMTP_PORT", config), _cfg("SMTP_USER", config),
                                 _cfg("SMTP_PASSWORD", config), _cfg("SMTP_FROM", config))
    return OutboxEmailProvider()
