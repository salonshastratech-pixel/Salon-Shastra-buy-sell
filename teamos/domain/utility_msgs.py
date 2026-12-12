"""Utility first. Meta charges much more for MARKETING messages, and files a template as marketing when it reads like a
nudge ("Shall I share the details?", "Good news", "new batches starting soon"). Each of those has a UTILITY version
here, worded as an update on the person's own enquiry — their reference, what happened, when, the next step.

Every send passes `prefer_utility` (in inbox.send): if the chosen template is marketing and its utility version is
approved by Meta (and every blank can be filled), the utility version goes instead. Until Meta approves it, the old one
is used — and, being marketing, it waits for an admin (inbox.hold_for_approval)."""
from __future__ import annotations

from datetime import datetime

from ..timeutil import IST

# marketing-classed template -> its utility version
UTILITY_FOR = {
    "welcome_direct": "enquiry_registered_u", "enquiry_ack": "enquiry_registered_u",
    "missed_call_direct": "call_attempt_u", "callback_request": "call_attempt_u",
    "thanks_direct_seller": "call_summary_u", "thanks_direct_buyer": "call_summary_u",
    "call_thanks_seller": "call_summary_u", "call_thanks_buyer": "call_summary_u",
    "enquiry_followup_direct": "enquiry_open_u", "details_pending_direct": "enquiry_open_u",
    "academy_followup_direct": "enquiry_open_u", "job_openings_direct": "enquiry_open_u",
    "seminar_followup_direct": "seminar_seat_u",
    "closed_thanks_direct": "enquiry_closed_u", "closed_won_direct": "transaction_done_u",
    "enrolled_welcome_direct": "enrolment_confirmed_u",
    "listing_live": "listing_status_u", "listing_live_direct": "listing_status_u",
    "shortlist_update": "shortlist_status_u", "shortlist_update_direct": "shortlist_status_u",
    "buyer_interest_direct": "buyer_request_u", "shortlisted_job_direct": "application_update_u",
    "funds_proof_direct": "funds_proof", "incomplete_form": "form_reminder_direct",
    "teaser_share": "summary_link_u",
}
# what each utility version is a twin of (the repeat windows treat them as the same message)
TWINS: dict[str, list[str]] = {}
for _m, _u in UTILITY_FOR.items():
    TWINS.setdefault(_u, []).append(_m)

TEMPLATES = {
    "enquiry_registered_u": ("Enquiry registered — reference and advisor (utility)", "service",
        "Hello {name}, your enquiry with Salon Shastra is registered under reference {ref}. Your advisor {sender} "
        "will call you shortly from {phone}. You can reply to this message to add any details to your enquiry. "
        "Reply STOP to opt out."),
    "call_attempt_u": ("Call attempt on your enquiry (utility)", "service",
        "Hello {name}, update on your enquiry {ref}: {sender} from Salon Shastra called you on {when} but could not "
        "connect. Please reply with a convenient time for the call, or call back on {phone}. Reply STOP to opt out."),
    "call_summary_u": ("Call summary and next step (utility)", "service",
        "Hello {name}, here is the summary of your call today with {sender} from Salon Shastra about your enquiry "
        "{ref}. The next step is that {next_step}. For any question about your enquiry, call {phone}. Reply STOP to "
        "opt out."),
    "enquiry_open_u": ("Your enquiry is open — waiting for your reply (utility)", "service",
        "Hello {name}, your enquiry {ref} about {topic} is open and is waiting for your reply before we can proceed. "
        "Please reply to this message, or call {sender} on {phone}. If you no longer need it, reply STOP and we will "
        "close it."),
    "seminar_seat_u": ("Seminar seat — payment pending (utility)", "service",
        "Hello {name}, your enquiry {ref} for the online masterclass on {when} is open and your seat is not "
        "confirmed yet, as the payment is pending. Reply to this message to get your payment link, or call {sender} "
        "on {phone}. Reply STOP to opt out."),
    "enquiry_closed_u": ("Enquiry closed (utility)", "service",
        "Hello {name}, your enquiry {ref} with Salon Shastra was closed on {when}, as discussed. Your details stay "
        "saved. To reopen it at any time, reply to this message or call {sender} on {phone}. Reply STOP to opt out."),
    "transaction_done_u": ("Transaction completed (utility)", "service",
        "Hello {name}, your transaction {ref} with Salon Shastra is marked complete on {when}. Your file stays with "
        "us for reference. For any support after the handover, call or WhatsApp {sender} on {phone}. Reply STOP to "
        "opt out."),
    "enrolment_confirmed_u": ("Academy enrolment confirmed (utility)", "service",
        "Hello {name}, your enrolment at Salon Shastra Academy is confirmed under reference {ref}. Your counsellor "
        "{sender} will share your batch schedule here. For any question, call {phone}. Reply STOP to opt out."),
    "listing_status_u": ("Salon listing status (utility)", "service",
        "Hello {name}, status update for {ref}: your salon listing is active and confidential from {when}. No detail "
        "of your salon is shared with any buyer without your approval. For questions call {sender} on {phone}. "
        "Reply STOP to opt out."),
    "shortlist_status_u": ("Shortlist in progress (utility)", "service",
        "Hello {name}, status update for {ref}: we are shortlisting salons in {area} that match your budget. The "
        "confidential summaries will be sent to this number. For questions call {sender} on {phone}. Reply STOP to "
        "opt out."),
    "buyer_request_u": ("A buyer asked about a salon like yours (utility)", "service",
        "Hello {name}, status update for {ref}: a buyer has asked for details of a salon matching yours. Your salon "
        "name has not been shared. {sender} will call you to take your approval, or call {phone}. Reply STOP to opt "
        "out."),
    "application_update_u": ("Job application update (utility)", "service",
        "Hello {name}, update on your job application {ref}: your profile is shortlisted for salon openings. {sender} "
        "will call you with the interview details, or call {phone}. Reply STOP to opt out."),
    "summary_link_u": ("Requested salon summary link (utility)", "service",
        "Hello {name}, as requested for your enquiry {ref}, here is the confidential summary of the salon we "
        "discussed: {link} . The link is personal to you and is valid till {expires}. Please do not forward it. "
        "Reply STOP to opt out."),
}

NEXT_STEP = {"seller": "we prepare your confidential salon profile and call you before anything is shared",
             "buyer": "we shortlist salons that match your budget and areas and send the summaries here",
             "academy": "we share the batch timings and fee details for your course",
             "job": "we match your profile with salon openings and call you for interviews",
             "hire": "we share suitable candidates for the roles you need",
             "salon_help": "our expert calls you with a plan for your salon",
             "chairpe": "our team explains how ChairPe works for your salon"}
TOPIC = {"seller": "selling your salon", "buyer": "owning a salon", "academy": "our academy courses",
         "job": "salon jobs", "hire": "staff for your salon", "salon_help": "help for your salon",
         "chairpe": "ChairPe", "other": "your request"}
SAMPLES = {"ref": "SL-00123", "next_step": NEXT_STEP["buyer"]}


def _record(db, contact_id: int | None, opportunity_id: int | None) -> tuple[str | None, str | None]:
    """(reference, kind) of the person's record: the lead, else their Academy / job / salon-request record."""
    if opportunity_id:
        r = db.one("SELECT ref_code, kind FROM opportunities WHERE id = ?", (opportunity_id,))
        if r:
            return r["ref_code"], r["kind"]
    phone = db.scalar("SELECT phone_normalized FROM contacts WHERE id = ?", (contact_id,)) if contact_id else None
    if phone:
        for sql, kind in (("SELECT ref_code, kind FROM opportunities o JOIN contacts c ON c.id = o.contact_id WHERE "
                           "c.phone_normalized = ? AND o.status <> 'closed' ORDER BY o.id DESC LIMIT 1", None),
                          ("SELECT ref_code FROM academy_leads WHERE phone_normalized = ? ORDER BY id DESC LIMIT 1",
                           "academy"),
                          ("SELECT ref_code FROM staff_candidates WHERE phone_normalized = ? ORDER BY id DESC LIMIT 1",
                           "job"),
                          ("SELECT ref_code, kind FROM service_requests WHERE phone_normalized = ? ORDER BY id DESC "
                           "LIMIT 1", None),
                          ("SELECT ref_code, kind FROM inquiries WHERE phone_normalized = ? ORDER BY id DESC LIMIT 1",
                           None)):
            r = db.one(sql, (phone,))
            if r and r.get("ref_code"):
                return r["ref_code"], kind or r.get("kind")
    return (f"SS-{contact_id:05d}" if contact_id else None), None


def fill(db, contact_id, opportunity_id, variables: dict) -> dict:
    """The blanks the utility versions add, from the person's own record (the caller's values win)."""
    ref, kind = _record(db, contact_id, opportunity_id)
    return {"ref": ref or "your enquiry", "when": datetime.now(IST).strftime("%a %d %b, %I:%M %p"),
            "topic": TOPIC.get(kind or "", "your enquiry"),
            "next_step": NEXT_STEP.get(kind or "", "we call you with the next step"), **variables}


def prefer_utility(db, t: dict, variables: dict, contact_id, opportunity_id, live: bool):
    """(template, variables): the approved utility version of a marketing template, when there is one."""
    from . import inbox as I
    if not t or not I.is_marketing(t):
        return t, variables
    key = UTILITY_FOR.get(t["key"])
    t2 = I.template(db, key) if key else None
    if not t2 or I.is_marketing(t2):
        return t, variables
    if live and (t2["status"] != "provider_approved" or (t2.get("meta_status") or "") != "APPROVED"):
        return t, variables                     # not approved by Meta yet: the old one (held for an admin)
    v2 = fill(db, contact_id, opportunity_id, variables)
    if I.template_problems(t2, v2, live):
        return t, variables
    return t2, v2


def family(keys: list[str]) -> list[str]:
    """keys plus their utility versions (and the reverse) — one message for the repeat windows."""
    out = list(keys)
    for k in keys:
        for x in [UTILITY_FOR.get(k)] + TWINS.get(k, []):
            if x and x not in out:
                out.append(x)
    return out
