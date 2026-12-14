"""WhatsApp reply flows: what TeamOS answers when a prospect writes in or taps a button — per category (salon owner,
investor / buyer, academy, job seeker), with images, videos, audio and documents an admin uploads.

How it works
* A step = text (with {name}, {advisor}, {phone}) + optional media + up to 3 tap buttons or a pick-list of up to 10.
  Each button does one thing: open another step, choose a category (creates the lead in the right place), send the
  personal form link, send the investor deck, book a call-back with the advisor, show the advisor's number, or a link.
* Unknown numbers get the "start" step (which category are you?). Known people who say hi / menu get their category's
  menu. "Not interested" gets a polite close and a task for the owner. Outside working hours: the after-hours step.
* Replies are inside WhatsApp's 24-hour window after the prospect's own message: free-form and interactive messages,
  no template approval, no charge. Opted-out / do-not-contact people get nothing. Every message is in the inbox.
* Media are sent to Meta as a link to our own unguessable address (/wa/m/<token>), so nothing expires.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import secrets
from datetime import timedelta

from .. import audit, messaging
from ..permissions import user_can
from ..timeutil import IST, now_iso, now_utc, to_iso
from . import inbox as I
from . import tasks as T
from .errors import PermissionDenied, ValidationError

import re

log = logging.getLogger("teamos.wa_flows")
AUTO_REPLY = re.compile(r"thanks? (you )?for (contacting|reaching|your message)|we(\'ve| have)? received your (message|enquiry|inquiry)|will (get back|contact you|be in touch|respond)|auto.?reply|automatic reply|automated (message|reply)|out of (the )?office|currently (unavailable|closed)|business hours|please wait for some time|this is an automated", re.I)
MAX_AUTO_PER_HOUR = 12                # a loop with another business's bot is stopped here

AUTOMATION = "wa_flows"
FLOWS = {"start": "First message (unknown number)", "seller": "Salon owners", "buyer": "Investors / buyers",
         "academy": "Academy", "job": "Job seekers", "hire": "Salons that need staff", "salon_help": "Help for salons",
         "chairpe": "ChairPe", "other": "Something else", "general": "Everyone"}
CATEGORY_MENU = {"seller": "seller_menu", "buyer": "buyer_menu", "academy": "academy_menu", "job": "job_menu",
                 "hire": "hire_menu", "salon_help": "salon_help_menu", "chairpe": "chairpe_menu", "other": "other_q"}
REQUEST_KINDS = ("hire", "salon_help", "chairpe", "other")     # service requests (requests.py)
ACTIONS = {"step": "Open another step", "category": "Choose category (creates the lead)",
           "form": "Send their form link", "deck": "Send the Franchise & Partnership Models (investors)",
           "callback": "Book a call-back with their advisor", "advisor": "Show their advisor's number",
           "url": "Send a web link", "register": "Seminar: send the payment link, then ask if they paid",
           "paid": "Seminar: they paid — book the seat and send the WhatsApp group link"}
MENU_WORDS = {"hi", "hii", "hiii", "hello", "hey", "menu", "start over", "info", "details", "help", "options",
              "namaste", "hai", "helo", "restart", "start", "main menu", "start again", "reset"}
RESTART_WORDS = {"restart", "start", "start over", "start again", "main menu", "reset"}
NOT_INTERESTED = {"not interested", "no thanks", "no thank you", "not now", "no", "not intrested", "dont call",
                  "don't call", "do not call"}
INTERESTED = {"yes", "interested", "call me", "yes please", "call", "please call", "call back", "callback", "ok call"}
WORK_HOURS = (9, 21)                 # IST; outside this the after-hours step answers
REPEAT_H = 12                        # the same automatic step is not repeated to a person within this many hours

LIMITS = {"image": 5, "video": 16, "audio": 16, "document": 16}            # MB, Meta's limits (form upload ≤ 16 MB)
MIME_KIND = {"image/jpeg": "image", "image/png": "image", "video/mp4": "video", "video/3gpp": "video",
             "audio/mpeg": "audio", "audio/mp4": "audio", "audio/aac": "audio", "audio/ogg": "audio",
             "audio/amr": "audio", "application/pdf": "document"}
EXT = {"image/jpeg": ".jpg", "image/png": ".png", "video/mp4": ".mp4", "video/3gpp": ".3gp", "audio/mpeg": ".mp3",
       "audio/mp4": ".m4a", "audio/aac": ".aac", "audio/ogg": ".ogg", "audio/amr": ".amr", "application/pdf": ".pdf"}

DEFAULT_STEPS = [
    # the first menu. Rows keep their positions (a menu already on someone's phone still answers right): new rows
    # are only ever added at the end.
    ("start", "start", "Which category?", "Hello {name} 👋 Welcome to *Salon Shastra* — everything for the salon "
     "business.\n\nWe help salon owners sell, find partners and hire staff, investors own profitable salons, and "
     "people build a career in beauty.\n\n*What are you looking for?* Tap *Choose* 👇", "list", "Choose",
     [("Sell my salon / partner", "category", "seller"), ("Invest in / buy a salon", "category", "buyer"),
      ("Academy courses", "category", "academy"), ("Looking for a job", "category", "job"),
      ("Seminar & workshops", "step", "seminar_info"), ("Need staff for my salon", "category", "hire"),
      ("Help for my salon", "category", "salon_help"), ("ChairPe", "category", "chairpe"),
      ("Something else", "category", "other")]),
    ("seller_menu", "seller", "Salon owner menu", "Great to meet you, {name}! 💈\n\nWe help salon owners *sell "
     "confidentially*, *bring in a partner* and get a *free valuation* — your salon's name is never shared without your "
     "approval.\n\nYour advisor is *{advisor}* ({phone}). How can we help?", "buttons", None,
     [("Share salon details", "step", "seller_q_salon"), ("Talk to my advisor", "callback", ""),
      ("How it works", "step", "seller_how")]),
    ("seller_how", "seller", "How selling works", "How it works, {name}:\n\n1️⃣ Share your salon's details (private "
     "form)\n2️⃣ We value it and verify documents\n3️⃣ We match serious, verified buyers — confidentially\n4️⃣ We "
     "support you till handover\n\nNo listing on public sites. You approve every step.", "buttons", None,
     [("Free valuation", "form", ""), ("Share salon details", "step", "seller_q_salon"),
      ("Talk to my advisor", "callback", "")]),
    ("buyer_menu", "buyer", "Investor menu", "Welcome, {name}! ✨\n\nOwn a profitable salon with *Salon Shastra* — we "
     "find the location, set it up, hire and train the team, and run it with you.\n\nYour advisor is *{advisor}* "
     "({phone}). What would you like?", "buttons", None,
     [("Franchise models", "deck", ""), ("Share requirements", "step", "buyer_q_city"),
      ("Talk to my advisor", "callback", "")]),
    ("academy_menu", "academy", "Academy menu", "Hello {name}! 🎓 *Salon Shastra Academy* trains you in hairdressing, "
     "barbering, colour, skin and nails — with hands-on practice and placement support.\n\nWhat would you like?",
     "buttons", None, [("Course details", "step", "academy_courses"), ("Quick details", "step", "academy_q_course"),
                       ("Talk to a counsellor", "callback", "")]),
    ("academy_courses", "academy", "Academy courses", "Our courses:\n• Hairdressing (cutting & styling)\n• Men's "
     "barbering & grooming\n• Hair colour & chemical treatments\n• Skin & beauty\n• Nail art\n\nBatches every month, "
     "weekday and weekend options.", "buttons", None,
     [("Apply now", "form", ""), ("Talk to a counsellor", "callback", "")]),
    ("job_menu", "job", "Job seeker menu", "Hello {name}! 💼 We place stylists, barbers, beauticians and salon "
     "managers in good salons across the city.\n\nShare your profile and our team will call you with matching "
     "openings.", "buttons", None, [("Quick details", "step", "job_q_role"), ("Full profile form", "form", ""),
                                     ("Talk to our team", "callback", "")]),
    # the online masterclass promoted on Meta ads (Academy; flyer: static/brand/wa/seminar_info.jpg). The date and fee
    # come from the seminar batch (Academy → Courses & batches); "Register now" sends its payment link (or books a
    # call-back while no link is set). Questions go to the seminar_faq list.
    ("seminar_info", "academy", "Seminar details", "Hello {name}! 🎓 Thank you for your interest in our *Online "
     "Masterclass* by *Zion Beauty Solutions & Academy*:\n*Mummy Mask Facial, EMS Microcurrent Fingers & Dark Circles "
     "Treatment*\n\n📅 *{seminar_when}* · 💻 Live online class\n💰 *Now only {seminar_fee}* (regular ₹1,999)\n\n"
     "*What you'll learn*\n✨ Mummy Mask Facial — instant brightening, deep detox & tightening, more collagen\n"
     "⚡ EMS Microcurrent Fingers — non-invasive face lift, lifts & defines facial contours\n"
     "👁️ Dark Circles Treatment — less dark circles & puffiness, brighter eyes\n\n"
     "✅ Live step-by-step demo · professional techniques · live doubt clearing · *e-certificate*\n"
     "🎁 Students get the Mummy Mask, EMS device & Dark Circles device at the best price in the market\n\n"
     "✅ *Reserve your seat by registering:*\n{seminar_register}{seminar_group}📞 Registration help: *78939 30002*\n"
     "⏳ Limited seats — register now.", "buttons", None,
     [("Register now", "register", ""), ("Ask a question", "step", "seminar_faq")]),
    # after the payment link: did they pay? Yes → the joining link at once (a counsellor checks the payment)
    ("seminar_paid_q", "academy", "Seminar: paid?", "Once you have paid, tap *Yes, I've paid* 👇 and we will send your "
     "WhatsApp group link here.", "buttons", None, [("Yes, I've paid", "paid", ""), ("Not yet", "step", "seminar_pay_later")]),
    ("seminar_pay_later", "academy", "Seminar: not paid yet", "No problem, {name}! Your seat is held for now.\n\n"
     "{seminar_register}\nTap *Yes, I've paid* when it is done. ✅", "buttons", None,
     [("Yes, I've paid", "paid", "")]),
    ("seminar_faq", "academy", "Seminar questions", "Sure, {name} — what would you like to know? 👇", "list",
     "Questions", [("Date & time", "step", "seminar_time"), ("Is it online?", "step", "seminar_online"),
                   ("Fee & payment", "step", "seminar_fee"), ("E-certificate", "step", "seminar_cert"),
                   ("Device offer", "step", "seminar_devices"), ("Register now", "register", ""),
                   ("Talk to a counsellor", "callback", ""), ("Other courses", "step", "academy_menu")]),
    ("seminar_time", "academy", "Seminar: date & time", "📅 The masterclass is on *{seminar_when}* — a live online "
     "class.\n\nOnce you register, you join our masterclass WhatsApp group — the class link and updates are shared there, "
     "and we remind you 2 hours before the class. ⏰", "buttons", None, [("Register now", "register", ""), ("Another question", "step", "seminar_faq")]),
    ("seminar_online", "academy", "Seminar: online?", "💻 Yes — it's a *live online class*. Join from your phone or "
     "laptop, from anywhere.\n\nYou watch every treatment demonstrated step by step and can clear your doubts live "
     "with the trainer.", "buttons", None, [("Register now", "register", ""), ("Another question", "step", "seminar_faq")]),
    ("seminar_fee", "academy", "Seminar: fee", "💰 The fee is *{seminar_fee}* (regular ₹1,999).\n\nTap *Register "
     "now* and we send you a secure payment link. As soon as you pay, your seat is confirmed here on WhatsApp. ✅",
     "buttons", None, [("Register now", "register", ""), ("Another question", "step", "seminar_faq")]),
    ("seminar_cert", "academy", "Seminar: certificate", "🎓 Yes — every participant receives an *e-certificate* from "
     "Zion Beauty Solutions & Academy after the class.", "buttons", None,
     [("Register now", "register", ""), ("Another question", "step", "seminar_faq")]),
    ("seminar_devices", "academy", "Seminar: device offer", "🎁 As a participant you can buy the *Mummy Mask*, the "
     "*EMS Microcurrent Fingers* device and the *Dark Circles* device at the *best price in the market* — your "
     "counsellor shares the details after the class.", "buttons", None,
     [("Register now", "register", ""), ("Another question", "step", "seminar_faq")]),
    # salons that need staff, salons that want help, ChairPe and anything else: a service request to the person
    # set for the topic (Shaheen / Harika by default), with two quick questions
    ("hire_menu", "hire", "Salon hiring menu", "Need staff for your salon, {name}? 💇\n\nWe find trained hair "
     "stylists, barbers, beauticians, makeup artists and salon managers — screened and interviewed by our trainers.",
     "buttons", None, [("Share requirement", "step", "hire_q_role"), ("Call me", "callback", ""),
                       ("Main menu", "step", "start")]),
    ("salon_help_menu", "salon_help", "Salon help menu", "We help salon owners grow, {name}! 🤝\n\nMore customers, "
     "better pricing and services, trained staff, a second branch — tell us what you need and our expert will call "
     "you.", "buttons", None, [("Tell us your need", "step", "salon_help_q"), ("Call me", "callback", ""),
                               ("Main menu", "step", "start")]),
    ("chairpe_menu", "chairpe", "ChairPe menu", "Thank you for your interest in *ChairPe*, {name}! 💺\n\nOur team will "
     "explain how it works for you. Share a couple of details or ask for a call.", "buttons", None,
     [("Share details", "step", "chairpe_q"), ("Call me", "callback", ""), ("Main menu", "step", "start")]),
    ("hire_q_role", "hire", "Q: staff needed", "Which roles do you need, and how many? (e.g. 2 women's hair "
     "stylists, 1 beautician)", "none", None, []),
    ("hire_q_salon", "hire", "Q: hiring salon", "And your salon's name and area? (e.g. Glow Salon, Kondapur)", "none",
     None, []),
    ("salon_help_q", "salon_help", "Q: salon help", "What would you like help with? Tell us in a line or two.", "none",
     None, []),
    ("salon_help_q_salon", "salon_help", "Q: salon for help", "Your salon's name and area? (e.g. Glow Salon, "
     "Kondapur)", "none", None, []),
    ("chairpe_q", "chairpe", "Q: ChairPe", "Your name, salon name and area? (e.g. Ravi, Glow Salon, Kondapur)", "none",
     None, []),
    ("other_q", "other", "Something else", "Sure, {name} — tell us in a line what you are looking for, and the right "
     "person from our team will get back to you. 🙏", "none", None, []),
    # questions: the prospect's next message is saved on their record, then the next question follows
    ("seller_q_salon", "seller", "Q: salon name", "Lovely! What is your salon's name? 💇", "none", None, []),
    ("seller_q_area", "seller", "Q: salon area", "Which area and city is it in? (e.g. Kondapur, Hyderabad)", "none",
     None, []),
    ("seller_q_price", "seller", "Q: expected price", "Roughly what price do you expect for it? (e.g. 25 lakh — just "
     "an idea, it stays confidential)", "none", None, []),
    ("seller_q_when", "seller", "Q: seller timeline", "And when would you like to sell or bring in a partner? (this "
     "month / in 3 months / just exploring)", "none", None, []),
    ("buyer_q_city", "buyer", "Q: city", "Great! Which city are you looking in? 📍", "none", None, []),
    ("buyer_q_area", "buyer", "Q: preferred areas", "Which areas do you prefer? (e.g. Kondapur, Gachibowli)", "none",
     None, []),
    ("buyer_q_budget", "buyer", "Q: budget", "What is your total budget? (e.g. 40 lakh)", "none", None, []),
    ("buyer_q_when", "buyer", "Q: buyer timeline", "When would you like to start? (this month / in 3 months / just "
     "exploring)", "none", None, []),
    ("job_q_role", "job", "Q: role", "What role are you looking for? (e.g. women's hair stylist, barber, beautician, "
     "salon manager)", "none", None, []),
    ("job_q_exp", "job", "Q: experience", "How many years of experience do you have, and which area do you live in?",
     "none", None, []),
    ("academy_q_course", "academy", "Q: course", "Which course interests you? (e.g. hairdressing, makeup, "
     "barbering, skin, nails)", "none", None, []),
    ("academy_q_when", "academy", "Q: academy timeline", "When would you like to join? (this month / next month / "
     "just exploring)", "none", None, []),
    ("details_thanks", "general", "Thanks for the details", "Thank you, {name}! ✅ *{advisor}* now has your details "
     "and will call you soon. For anything, call or WhatsApp {phone}.", "buttons", None,
     [("Talk to my advisor", "callback", ""), ("Main menu", "step", "menu")]),
    ("advisor", "general", "Advisor's number", "Your advisor is *{advisor}*. Call or WhatsApp {phone} — or reply "
     "here and we'll get back to you soon.", "none", None, []),
    ("callback_booked", "general", "Call-back booked", "Done, {name} ✅ *{advisor}* will call you shortly (within working "
     "hours, 9 am – 9 pm). You can also reach them on {phone}.", "none", None, []),
    ("not_interested", "general", "Not interested", "No problem, {name} — thank you for letting us know. 🙏 If anything "
     "changes, just reply *menu* here any time.", "none", None, []),
    ("after_hours", "general", "After hours", "Thank you for your message, {name}! 🌙 Our team is back at 9 am. "
     "*{advisor}* will get back to you — or reach them on {phone}.", "none", None, []),
]


# question step -> (what the answer is saved as, the step that follows)
QUESTIONS = {"seller_q_salon": ("salon_name", "seller_q_area"), "seller_q_area": ("area", "seller_q_price"),
             "seller_q_price": ("asking_price", "seller_q_when"), "seller_q_when": ("timeline", "details_thanks"),
             "buyer_q_city": ("city", "buyer_q_area"), "buyer_q_area": ("area", "buyer_q_budget"),
             "buyer_q_budget": ("budget", "buyer_q_when"), "buyer_q_when": ("timeline", "details_thanks"),
             "job_q_role": ("job_role", "job_q_exp"), "job_q_exp": ("experience", "details_thanks"),
             "academy_q_course": ("course", "academy_q_when"), "academy_q_when": ("timeline", "details_thanks"),
             "hire_q_role": ("need", "hire_q_salon"), "hire_q_salon": ("salon_name", "details_thanks"),
             "salon_help_q": ("need", "salon_help_q_salon"), "salon_help_q_salon": ("salon_name", "details_thanks"),
             "chairpe_q": ("salon_name", "details_thanks"), "other_q": ("need", "details_thanks")}
SAVE_FIELDS = {"name": "Name", "city": "City", "area": "Area / locality", "salon_name": "Salon name",
               "course": "Course wanted",
               "asking_price": "Expected price", "budget": "Budget", "timeline": "Timeline", "job_role": "Role wanted",
               "experience": "Experience", "note": "Other details", "need": "What they need"}
PLACEHOLDERS = {"", "whatsapp enquiry", "salon name not given", "city not given", "area not given"}
SKIP_WORDS = {"skip", "next", "pass", "-"}


# -- steps -------------------------------------------------------------------------------------
def _default_row(pos, key, flow, title, body, style, list_button, opts) -> dict:
    save_to, next_key = QUESTIONS.get(key, (None, None))
    return {"key": key, "flow": flow, "title": title, "body": body, "style": style, "list_button": list_button,
            "options": json.dumps([{"label": a, "action": b, "target": c} for a, b, c in opts]),
            "save_to": save_to, "next_key": next_key, "position": pos}


def ensure_steps(db) -> None:
    """Add missing built-in steps, and bring built-in steps nobody has edited up to the current wording."""
    rows = {r["key"]: r for r in db.all("SELECT * FROM wa_flow_steps")}
    now = now_iso()
    todo = []
    for pos, d in enumerate(DEFAULT_STEPS):
        want = _default_row(pos, *d)
        have = rows.get(d[0])
        if not have:
            todo.append(("insert", None, want))
        elif have["updated_by"] is None and any(str(have.get(k) or "") != str(want[k] or "") for k in
                                                ("title", "body", "style", "options", "save_to", "next_key",
                                                 "list_button", "position")):
            todo.append(("update", have["id"], want))
    if not todo:
        return
    with db:
        for kind, sid, want in todo:
            if kind == "insert":
                db.insert("wa_flow_steps", {**want, "is_active": 1, "updated_at": now})
            else:
                db.update("wa_flow_steps", sid, {k: v for k, v in want.items() if k != "key"})


def steps(db) -> list[dict]:
    ensure_steps(db)
    rows = db.all("SELECT s.*, m.kind AS media_kind, m.title AS media_title, m.token AS media_token, m.mime AS media_mime "
                  "FROM wa_flow_steps s LEFT JOIN wa_media m ON m.id = s.media_id ORDER BY s.position, s.id")
    for r in rows:
        r["opts"] = json.loads(r["options"] or "[]")
    return rows


def step(db, key: str) -> dict | None:
    ensure_steps(db)
    r = db.one("SELECT s.*, m.kind AS media_kind, m.token AS media_token, m.mime AS media_mime, m.filename AS "
               "media_filename FROM wa_flow_steps s LEFT JOIN wa_media m ON m.id = s.media_id WHERE s.key = ?", (key,))
    if r:
        r["opts"] = json.loads(r["options"] or "[]")
    return r


def save_step(db, actor, step_id: int, form) -> None:
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    s = db.one("SELECT * FROM wa_flow_steps WHERE id = ?", (step_id,))
    if not s:
        raise ValidationError("Step not found.")
    body = (form.get("body") or "").strip()
    if not body:
        raise ValidationError({"body": "Write the message."})
    if len(body) > 1024:
        raise ValidationError({"body": f"WhatsApp allows 1,024 characters here ({len(body)} now)."})
    keys = {r["key"] for r in db.all("SELECT key FROM wa_flow_steps")}
    save_to, next_key = None, None
    if form.get("style") == "question":
        save_to = form.get("save_to")
        if save_to not in SAVE_FIELDS:
            raise ValidationError({"save_to": "Choose what their answer is saved as."})
        next_key = form.get("next_key") or None
        if next_key and next_key not in keys:
            raise ValidationError({"next_key": "Choose the step that follows."})
    style = form.get("style") if form.get("style") in ("buttons", "list", "none") else (
        "none" if form.get("style") == "question" else "buttons")
    opts = []
    for i in range(10):
        label = (form.get(f"opt_label_{i}") or "").strip()
        if not label:
            continue
        action = form.get(f"opt_action_{i}") if form.get(f"opt_action_{i}") in ACTIONS else "advisor"
        target = (form.get(f"opt_target_{i}") or "").strip()
        limit = 20 if style == "buttons" else 24
        if len(label) > limit:
            raise ValidationError({"options": f"“{label}” is too long — WhatsApp allows {limit} characters."})
        if action == "step" and target not in keys | {"menu"}:
            raise ValidationError({"options": f"“{label}” opens a step — choose which one."})
        if action == "category" and target not in CATEGORY_MENU:
            raise ValidationError({"options": f"“{label}” chooses a category — pick one."})
        if action == "url" and not target.startswith("https://"):
            raise ValidationError({"options": f"“{label}” sends a link — enter an address starting with https://"})
        opts.append({"label": label, "action": action, "target": target})
    if style == "buttons" and len(opts) > 3:
        raise ValidationError({"options": "Tap buttons: at most 3. Use a pick-list for up to 10."})
    if style == "list" and not opts:
        raise ValidationError({"options": "A pick-list needs at least one option."})
    if style == "none":
        opts = []
    media = form.get("media_id")
    media_id = int(media) if media and str(media).isdigit() and db.scalar(
        "SELECT id FROM wa_media WHERE id = ?", (int(media),)) else None
    with db:
        db.update("wa_flow_steps", step_id, {
            "title": (form.get("title") or s["title"]).strip()[:80], "body": body, "style": style,
            "options": json.dumps(opts), "media_id": media_id, "save_to": save_to, "next_key": next_key,
            "list_button": ((form.get("list_button") or "Choose").strip()[:20]) if style == "list" else None,
            "is_active": 1 if form.get("is_active", "1") == "1" else 0, "updated_by": actor["id"],
            "updated_at": now_iso()})
        audit.record(db, actor["id"], "wa_flow.step_saved", "wa_flow_step", step_id, {"key": s["key"]})


# -- media library --------------------------------------------------------------------------------
def sniff(data: bytes) -> str | None:
    h = data[:16]
    if h.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if h.startswith(b"\x89PNG"):
        return "image/png"
    if h.startswith(b"%PDF"):
        return "application/pdf"
    if h[4:8] == b"ftyp":
        brand = h[8:12]
        if brand.startswith(b"3g"):
            return "video/3gpp"
        if brand in (b"M4A ", b"M4B "):
            return "audio/mp4"
        return "video/mp4"
    if h.startswith(b"OggS"):
        return "audio/ogg"
    if h.startswith(b"ID3") or h[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio/mpeg"
    if h.startswith(b"#!AMR"):
        return "audio/amr"
    if h[:2] in (b"\xff\xf1", b"\xff\xf9"):
        return "audio/aac"
    return None


def upload(db, actor, data: bytes, filename: str, title: str | None) -> int:
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    if not data:
        raise ValidationError({"file": "Choose a file."})
    mime = sniff(data)
    if mime not in MIME_KIND:
        raise ValidationError({"file": "WhatsApp accepts JPG/PNG images, MP4/3GP videos, MP3/M4A/AAC/OGG/AMR audio "
                                       "and PDF documents."})
    kind = MIME_KIND[mime]
    if len(data) > LIMITS[kind] * 1024 * 1024:
        raise ValidationError({"file": f"Too big for WhatsApp: {kind}s can be at most {LIMITS[kind]} MB "
                                       f"(this is {len(data) / 1048576:.1f} MB)."})
    name = (filename or "file").rsplit("/", 1)[-1].rsplit("\\", 1)[-1][:120]
    with db:
        mid = db.insert("wa_media", {"token": secrets.token_urlsafe(18), "kind": kind, "mime": mime, "filename": name,
                                     "size_bytes": len(data), "data": base64.b64encode(data).decode(),
                                     "title": (title or "").strip()[:120] or name, "uploaded_by": actor["id"],
                                     "created_at": now_iso()})
        audit.record(db, actor["id"], "wa_flow.media_uploaded", "wa_media", mid, {"kind": kind, "bytes": len(data)})
    return mid


def media_list(db) -> list[dict]:
    rows = db.all("SELECT id, token, kind, mime, filename, size_bytes, title, created_at FROM wa_media ORDER BY id DESC")
    used = {}
    for r in db.all("SELECT media_id, title FROM wa_flow_steps WHERE media_id IS NOT NULL"):
        used.setdefault(r["media_id"], []).append(r["title"])
    for r in rows:
        r["used_in"] = used.get(r["id"], [])
    return rows


def media_bytes(db, token: str) -> dict | None:
    r = db.one("SELECT mime, data, filename, token FROM wa_media WHERE token = ?", (token,))
    if not r:
        return None
    return {"mime": r["mime"], "bytes": base64.b64decode(r["data"]), "filename": r["filename"]}


def delete_media(db, actor, media_id: int) -> None:
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    if db.scalar("SELECT COUNT(*) FROM wa_flow_steps WHERE media_id = ?", (media_id,)):
        raise ValidationError("It is used in a step — remove it there first.")
    with db:
        db.execute("DELETE FROM wa_media WHERE id = ?", (media_id,))
        audit.record(db, actor["id"], "wa_flow.media_deleted", "wa_media", media_id, {})


def media_url(token: str, mime: str) -> str:
    from . import wa_auto as W
    return f"{W.link_base()}/wa/m/{token}{EXT.get(mime, '')}"


# -- building and sending a step ---------------------------------------------------------------------
def payloads(st: dict, v: dict) -> list[tuple[dict, str]]:
    """The WhatsApp messages for one step: [(payload, plain summary for the inbox)]."""
    body = messaging.render(st["body"], v)[:1024]
    opts = st["opts"] if st["style"] != "none" else []
    out = []
    media = None
    if st.get("media_token"):
        media = {"kind": st["media_kind"], "link": media_url(st["media_token"], st["media_mime"]),
                 "filename": st.get("media_filename")}
    header = None
    if media and media["kind"] == "audio":
        out.append(({"type": "audio", "audio": {"link": media["link"]}}, "[audio]"))
    elif media and (not opts or st["style"] == "list"):
        m = {"link": media["link"]}
        if media["kind"] == "document":
            m["filename"] = media["filename"] or "Salon Shastra.pdf"
        if not opts:
            m["caption"] = body
            out.append(({"type": media["kind"], media["kind"]: m}, f"[{media['kind']}] {body}"))
            return out
        out.append(({"type": media["kind"], media["kind"]: m}, f"[{media['kind']}]"))
    elif media:
        header = {"type": media["kind"], media["kind"]: {"link": media["link"], **(
            {"filename": media["filename"] or "Salon Shastra.pdf"} if media["kind"] == "document" else {})}}
    if not opts:
        out.append(({"type": "text", "text": {"body": body, "preview_url": True}}, body))
        return out
    ids = [f"f:{st['key']}:{i}" for i in range(len(opts))]
    if st["style"] == "buttons":
        inter = {"type": "button", "body": {"text": body},
                 "action": {"buttons": [{"type": "reply", "reply": {"id": ids[i], "title": o["label"][:20]}}
                                        for i, o in enumerate(opts[:3])]}}
        if header:
            inter["header"] = header
    else:
        inter = {"type": "list", "body": {"text": body},
                 "action": {"button": (st.get("list_button") or "Choose")[:20],
                            "sections": [{"title": "Options", "rows": [{"id": ids[i], "title": o["label"][:24]}
                                                                         for i, o in enumerate(opts[:10])]}]}}
    out.append(({"type": "interactive", "interactive": inter},
                body + "\n[" + " | ".join(o["label"] for o in opts) + "]"))
    return out


def _contact_bits(db, conv: dict) -> tuple[dict | None, dict | None]:
    """(open opportunity, open inquiry) for this conversation's number. While they are in a service-request flow
    (staff for a salon, salon help, ChairPe, other), that request is the record — even if they are also a seller."""
    from . import requests as RQ
    flow = db.scalar("SELECT flow FROM wa_flow_steps WHERE key = ?", (conv.get("flow_step"),)) \
        if conv.get("flow_step") else None
    if flow in REQUEST_KINDS:
        req = RQ.bits(db, conv["phone"], flow)
        if req:
            return None, req
    opp = db.one("SELECT o.*, c.full_name AS contact_name, c.do_not_contact, c.phone_normalized FROM opportunities o "
                 "JOIN contacts c ON c.id = o.contact_id WHERE (c.phone_normalized = ? OR c.alt_phone_normalized = ?) "
                 "AND o.status <> 'closed' ORDER BY o.id DESC LIMIT 1", (conv["phone"], conv["phone"]))
    inq = None if opp else db.one("SELECT * FROM inquiries WHERE (phone_normalized = ? OR alt_phone = ?) AND kind <> "
                                  "'lead' ORDER BY id DESC LIMIT 1", (conv["phone"], conv["phone"]))   # "to sort": not a flow
    if not opp and not inq:
        inq = academy_bits(db, conv["phone"]) or staff_bits(db, conv["phone"]) or RQ.bits(db, conv["phone"])
    return opp, inq


def staff_bits(db, phone: str) -> dict | None:
    """A Staff candidate, shaped like an inquiry for the flows (kind 'job', the recruiter as owner)."""
    from . import staff as ST
    c = ST.find_by_phone(db, phone)
    if not c:
        return None
    return {"_entity": ST.ENTITY, "id": c["id"], "kind": "job", "owner_id": c.get("recruiter_id"),
            "full_name": c["full_name"], "phone_normalized": c["phone_normalized"], "city": c.get("city")}


def academy_bits(db, phone: str) -> dict | None:
    """An Academy learner, shaped like an inquiry for the flows (kind 'academy', the counsellor as owner)."""
    from . import academy as AC
    lead = AC.find_by_phone(db, phone)
    if not lead:
        return None
    return {"_entity": AC.ENTITY, "id": lead["id"], "kind": "academy", "owner_id": lead.get("counsellor_id"),
            "full_name": lead["full_name"], "phone_normalized": lead["phone_normalized"], "city": lead.get("city")}


def _etype(inq: dict) -> str:
    return inq.get("_entity") or "inquiry"


def _inq_link(inq: dict) -> str:
    return {"academy_lead": f"/academy/leads/{inq['id']}", "staff_candidate": f"/staff/candidates/{inq['id']}",
            "service_request": f"/others/requests/{inq['id']}"}.get(
        inq.get("_entity") or "", f"/inquiries/{inq['id']}")


def _advisor(db, opp, inq) -> dict | None:
    from . import wa_auto as W
    if opp:
        return W.responsible(db, opp)
    if inq and inq.get("owner_id"):
        return db.one("SELECT * FROM users WHERE id = ? AND is_active = 1", (inq["owner_id"],))
    return None


def variables(db, conv, opp, inq, profile_name=None) -> dict:
    from . import wa_auto as W
    adv = _advisor(db, opp, inq)
    name = (opp or {}).get("contact_name") or (inq or {}).get("full_name") or profile_name or ""
    first = (name.split() or ["there"])[0]
    if first.lower() in ("whatsapp", "salon"):
        first = "there"
    from . import academy as AC
    return {"name": first, "advisor": adv["full_name"].split()[0] if adv else "our team",
            "phone": (W.direct_number(db, adv["id"]) if adv else None) or W.COMPANY_NUMBER, **AC.seminar_vars(db)}


def send_step(db, conv: dict, key: str, profile_name: str | None = None, force: bool = False) -> int:
    """Send one step to this conversation (inside the 24-hour window). Returns how many messages went out."""
    st = step(db, key)
    if not st or not st["is_active"]:
        return 0
    if not force and conv.get("flow_step") == key and (conv.get("flow_at") or "") >= to_iso(
            now_utc() - timedelta(hours=REPEAT_H)) and key in ("start", "after_hours"):
        return 0
    if key == "seminar_info":                  # whoever sees the seminar details is a seminar lead in the Academy
        from . import academy as AC
        AC.seminar_lead(db, conv, profile_name)
    opp, inq = _contact_bits(db, conv)
    v = variables(db, conv, opp, inq, profile_name)
    prov = messaging.provider(I._config())
    n = 0
    for payload, summary in payloads(st, v):
        res = send_raw(prov, conv["phone"], payload, conv.get("business_number_id"))
        now = now_iso()
        db.insert("messages", {"conversation_id": conv["id"], "direction": "out", "kind": "text",
                               "template_key": "flow:" + key, "body": summary[:4000], "status": res["status"],
                               "provider": prov.name, "provider_message_id": res.get("provider_message_id"),
                               "error": res.get("detail") if res["status"] == "failed" else None,
                               "opportunity_id": opp["id"] if opp else None, "created_at": now, "status_at": now,
                               "from_number_id": conv.get("business_number_id")})
        n += 1
    now = now_iso()
    db.update("conversations", conv["id"], {"last_message_at": now, "last_outbound_at": now, "flow_step": key,
                                            "flow_at": now, "updated_at": now})
    return n


def send_raw(prov, to_phone: str, payload: dict, from_number_id: str | None = None) -> dict:
    if not hasattr(prov, "send_payload"):
        return {"status": "failed", "detail": "This provider cannot send interactive messages"}
    try:
        return prov.send_payload(to_phone, payload, from_number_id)
    except messaging.ProviderTimeout as e:
        return {"status": "uncertain", "detail": f"No answer from Meta ({e})"}


# -- what to do with an incoming message ---------------------------------------------------------
def enabled(db) -> bool:
    from . import automations as A
    from . import wa_auto as W
    cfg = I._config()
    if cfg is not None and not cfg.get("AUTO_WHATSAPP", True):
        return False
    return W.live_or_rehearsal(cfg) and not A.paused(db, AUTOMATION)


def after_hours(at=None) -> bool:
    h = (at or now_utc()).astimezone(IST).hour
    return not (WORK_HOURS[0] <= h < WORK_HOURS[1])


def on_inbound(db, conv_id: int, text: str, reply_id: str | None = None, profile_name: str | None = None,
               referral: dict | None = None) -> str:
    """Decide and send the automatic reply. Returns what happened (for logs and tests)."""
    if not enabled(db):
        return "off"
    conv = db.one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    if not conv:
        return "no conversation"
    word = (text or "").strip().lower().rstrip(".!? ")
    if word in I.OPT_OUT_WORDS | I.OPT_IN_WORDS | I.UPDATES_WORDS:
        return "handled elsewhere"
    opp, inq = _contact_bits(db, conv)
    if not reply_id and AUTO_REPLY.search(text or ""):
        _note(db, opp, inq, f"WhatsApp: an automatic reply from their side was ignored — “{(text or '')[:120]}”")
        return "auto-reply ignored"             # another business's bot: never answer it (no bot-to-bot loops)
    recent = db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND direction = 'out' AND "
                       "template_key LIKE 'flow:%' AND created_at >= ?",
                       (conv["id"], to_iso(now_utc() - timedelta(hours=1))))
    if recent >= MAX_AUTO_PER_HOUR:
        if opp or inq:
            _task(db, opp, inq, "Check this WhatsApp chat — many automatic replies in an hour", "high", 30)
        return "paused: too many automatic replies this hour"
    contact_id = conv.get("contact_id") or (opp or {}).get("contact_id")
    if contact_id and (I.opted_out(db, contact_id) or db.scalar("SELECT do_not_contact FROM contacts WHERE id = ?",
                                                                (contact_id,))):
        return "opted out"
    from .chat_care import bot_paused
    if bot_paused(conv):                 # a team member is talking to them: no automatic reply
        return "paused: a team member is handling this chat"
    if reply_id and reply_id.startswith("f:"):
        return _on_option(db, conv, reply_id, profile_name)
    if (conv.get("flow_step") or "") in ("seminar_paid_q", "seminar_pay_later") and (
            word in PAID_WORDS or (("paid" in word or "payment done" in word) and "not" not in word)):
        _seminar_paid(db, conv, profile_name)            # typed "paid" / "done" instead of tapping the button
        return "seminar:paid"
    if word not in MENU_WORDS | RESTART_WORDS | NOT_INTERESTED and _seminar_question(db, conv, text, profile_name):
        return "seminar:reply"
    asked = _open_question(db, conv)
    if asked and word not in MENU_WORDS and word not in NOT_INTERESTED and not _chatter(text):
        return save_answer(db, conv, asked, text, profile_name)
    if referral and not opp and not inq:
        from . import wa_intents as WI
        kind = WI.ad_category(db, referral)
        if kind:                    # came from an ad for this vertical: they see its options at once
            create_for_category(db, conv, kind, profile_name, from_ad=WI.ad_label(referral))
            send_step(db, db.one("SELECT * FROM conversations WHERE id = ?", (conv["id"],)),
                      WI.ad_step(referral) or CATEGORY_MENU[kind], profile_name, force=True)
            return "ad:" + kind
    if word not in MENU_WORDS | NOT_INTERESTED | INTERESTED and len(word) > 2:
        understood = _understand(db, conv, text, opp, inq, profile_name)
        if understood:
            return understood
    if not opp and not inq:
        from . import academy as AC
        if word not in MENU_WORDS and AC.seminar_campaign(db):   # an unclear first message while the ads run
            send_step(db, conv, "seminar_info", profile_name, force=True)
            return "seminar:unclear"
        return "start" if send_step(db, conv, "start", profile_name) else "start already sent"
    if word in RESTART_WORDS:          # "restart" always means the main list, even for someone we know
        send_step(db, conv, "start", profile_name, force=True)
        return "restart"
    category = opp["kind"] if opp else inq["kind"]
    first_chat = db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND direction = 'in'",
                           (conv["id"],)) <= 1 and not db.scalar(
        "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND template_key LIKE 'flow:%'", (conv["id"],))
    if word in MENU_WORDS or (first_chat and word not in NOT_INTERESTED | INTERESTED):
        # "hi" / "menu" — or their very first message (e.g. the pre-filled text of a click-to-WhatsApp ad)
        from . import academy as AC
        menu = CATEGORY_MENU[category]
        if category == "academy" and AC.seminar_campaign(db) and AC.seminar_person(db, conv["phone"]):
            menu = "seminar_info"            # asked about the seminar: its details again, not the courses menu
        send_step(db, conv, menu, profile_name, force=True)
        return "menu"
    if word in NOT_INTERESTED:
        send_step(db, conv, "not_interested", profile_name, force=True)
        _task(db, opp, inq, "Said “not interested” on WhatsApp — confirm and close, or nurture", "normal", 24 * 60)
        return "not interested"
    if word in INTERESTED:
        _callback(db, conv, opp, inq, profile_name)
        return "callback"
    if after_hours():
        return "after hours" if send_step(db, conv, "after_hours", profile_name) else "after hours already sent"
    return "left for the team"


GREETINGS = ("hi", "hii", "hello", "hey", "helo", "namaste", "good morning", "good evening", "anyone", "sir", "madam")


def _chatter(text: str) -> bool:
    """A greeting or a question is not an answer to the question we asked ("Hello?? anyone", "price?")."""
    t = (text or "").strip().lower()
    return t.endswith("?") or t.startswith(GREETINGS) or t.rstrip(".! ") in INTERESTED


def _open_question(db, conv) -> dict | None:
    """The question this person was just asked (within 24 hours), if any."""
    if not conv.get("flow_step") or (conv.get("flow_at") or "") < to_iso(now_utc() - timedelta(hours=24)):
        return None
    st = step(db, conv["flow_step"])
    return st if st and st.get("save_to") else None


def save_answer(db, conv, st: dict, text: str, profile_name=None) -> str:
    """Keep the answer on the record (the field itself where it is still empty, always as a note), then go on."""
    answer = (text or "").strip()[:300]
    opp, inq = _contact_bits(db, conv)
    field = st["save_to"]
    skipped = answer.lower().rstrip(".! ") in SKIP_WORDS
    if not skipped and answer:
        from . import wa_fields as WFD
        label = SAVE_FIELDS.get(field, field)
        owner = _advisor(db, opp, inq)
        try:
            saved = WFD.save(db, opp, inq, field, answer, owner)
        except Exception:  # noqa: BLE001 — a field problem never stops the conversation; the note still keeps it
            log.exception("saving a WhatsApp answer failed")
            saved = []
        _note(db, opp, inq, f"WhatsApp answer — {label}: {answer}"
              + (f" → saved to {', '.join(saved)}" if saved else " (kept as a note)"))
        if not saved and field not in ("name", "note"):
            _task(db, opp, inq, f"Review a WhatsApp answer — {label}: “{answer[:60]}” (the record already has a "
                                f"value; update it if this is newer)", "normal", 24 * 60)
    nxt = st.get("next_key")
    if nxt == "menu" or not nxt:
        nxt = CATEGORY_MENU.get((opp or {}).get("kind") or (inq or {}).get("kind"), "") if nxt == "menu" else None
    if nxt:
        send_step(db, db.one("SELECT * FROM conversations WHERE id = ?", (conv["id"],)), nxt, profile_name, force=True)
    else:
        db.update("conversations", conv["id"], {"flow_step": None})
    if nxt == "details_thanks" or not nxt:
        owner = (opp or {}).get("primary_owner_id") or (inq or {}).get("owner_id")
        name = (opp or {}).get("contact_name") or (inq or {}).get("full_name") or profile_name or conv["phone"]
        if owner:
            link = f"/{'buyers' if opp and opp['kind'] == 'buyer' else 'sellers'}/{opp['id']}" if opp else \
                (_inq_link(inq) if inq else f"/inbox/{conv['id']}")
            T.notify(db, owner, "hot_lead", f"{name} shared their details on WhatsApp — call them", link)
    return "skipped" if skipped else "answer saved"


def _understand(db, conv, text: str, opp, inq, profile_name) -> str | None:
    """Free smart replies: match the message to an intent (sample sentences) and act on it."""
    from . import wa_intents as WI
    it, score, _sample = WI.match(db, text)
    WI.log(db, conv["id"], text, it, score)
    if not it:
        return None
    if not opp and not inq:
        if not it["category"]:                # e.g. "more info" / "call me" from a stranger: their category first
            from . import academy as AC
            if it["key"] == "more_info" and AC.seminar_campaign(db):   # the seminar ad's "more info on this?"
                send_step(db, conv, "seminar_info", profile_name, force=True)
                return "understood:more_info:seminar"
            send_step(db, conv, "start", profile_name, force=True)
            return "understood:" + it["key"] + ":start"
        create_for_category(db, conv, it["category"], profile_name)
        conv = db.one("SELECT * FROM conversations WHERE id = ?", (conv["id"],))
        opp, inq = _contact_bits(db, conv)
    _note(db, opp, inq, f"WhatsApp — understood as “{it['name']}”: “{(text or '').strip()[:160]}”")
    action, target = it["action"], it.get("target") or ""
    if action == "category" and target in REQUEST_KINDS:
        create_for_category(db, conv, target, profile_name)
        send_step(db, db.one("SELECT * FROM conversations WHERE id = ?", (conv["id"],)), CATEGORY_MENU[target],
                  profile_name, force=True)
        return "understood:" + it["key"]
    if action == "category":
        kind = (opp or {}).get("kind") or (inq or {}).get("kind") or target
        send_step(db, conv, CATEGORY_MENU.get(kind, "start"), profile_name, force=True)
    else:
        do_action(db, conv, action, target, it["name"], profile_name)
    return "understood:" + it["key"]


def _on_option(db, conv, reply_id: str, profile_name) -> str:
    try:
        _f, key, idx = reply_id.split(":")
        st = step(db, key)
        opt = st["opts"][int(idx)]
    except (ValueError, IndexError, TypeError, KeyError):
        return "unknown option"
    do_action(db, conv, opt["action"], opt.get("target") or "", opt["label"], profile_name)
    opp, inq = _contact_bits(db, conv)
    _note(db, opp, inq, f"Tapped “{opt['label']}” on WhatsApp")
    return opt["action"]


def do_action(db, conv, action: str, target: str, label: str, profile_name=None) -> None:
    opp, inq = _contact_bits(db, conv)
    if action == "step":
        if target == "menu":
            target = CATEGORY_MENU.get((opp or {}).get("kind") or (inq or {}).get("kind"), "start")
        flow = db.scalar("SELECT flow FROM wa_flow_steps WHERE key = ?", (target,))
        if not opp and not inq and flow in CATEGORY_MENU:      # e.g. "Seminar & workshops" from the first menu
            create_for_category(db, conv, flow, profile_name)
            conv = db.one("SELECT * FROM conversations WHERE id = ?", (conv["id"],))
        send_step(db, conv, target, profile_name, force=True)
    elif action == "category":
        create_for_category(db, conv, target, profile_name)
        send_step(db, db.one("SELECT * FROM conversations WHERE id = ?", (conv["id"],)), CATEGORY_MENU[target],
                  profile_name, force=True)
    elif action == "form":
        _send_form(db, conv, opp, inq, profile_name)
    elif action == "deck":
        _send_deck(db, conv, opp, profile_name)
    elif action == "callback":
        _callback(db, conv, opp, inq, profile_name)
    elif action == "advisor":
        send_step(db, conv, "advisor", profile_name, force=True)
    elif action == "url":
        _text(db, conv, f"{label}: {target}", opp)
    elif action == "register":
        _register(db, conv, profile_name)
    elif action == "paid":
        _seminar_paid(db, conv, profile_name)


def _register(db, conv, profile_name) -> None:
    """Seminar "Register now": the payment link of the session (a hot lead + a task to confirm the payment), or a
    call-back from the counsellor while no payment link is set."""
    from . import academy as AC
    lid = AC.seminar_lead(db, conv, profile_name)
    opp, inq = _contact_bits(db, conv)
    link = AC.seminar_register_link(db, lid)
    if not link or not inq:
        _note(db, opp, inq, "Wants to register for the seminar (no payment link set yet — call them)")
        _callback(db, conv, opp, inq, profile_name)
        return
    v = variables(db, conv, opp, inq, profile_name)
    _text(db, conv, f"Great, {v['name']}! 🎉 Here is your secure payment link for the masterclass on "
                    f"*{v['seminar_when']}* ({v['seminar_fee']}):\n{link}"
                    + (f"\n\n{v['seminar_group']}" if v.get("seminar_group") else ""), opp)
    _note(db, opp, inq, "Sent the seminar payment link on WhatsApp")
    send_step(db, db.one("SELECT * FROM conversations WHERE id = ?", (conv["id"],)), "seminar_paid_q", profile_name,
              force=True)


OTHER_TOPICS = ("seller", "buyer", "job", "hire", "salon_help", "chairpe")
SEMINAR_REPLY_GAP_MIN = 10


def _seminar_question(db, conv, text, profile_name) -> bool:
    """Someone in the seminar flow writes anything (a question, Telugu, "join avta"): reserve the seat through the
    payment form and join the group — in English and Telugu. Not for a clear other topic (e.g. selling a salon)."""
    from . import academy as AC
    from . import wa_intents as WI
    in_flow = (conv.get("flow_step") or "").startswith("seminar")
    if not (text or "").strip() or not (in_flow or AC.seminar_person(db, conv["phone"])):
        return False
    if not AC.seminar_campaign(db) and not in_flow:
        return False
    it, _score, _s = WI.match(db, text)
    if it and it.get("category") in OTHER_TOPICS:
        return False
    v = AC.seminar_vars(db)
    if not v["seminar_pay"]:
        return False
    if db.scalar("SELECT 1 FROM messages WHERE conversation_id = ? AND template_key = 'flow:seminar_reply' AND "
                 "created_at >= ?", (conv["id"], to_iso(now_utc() - timedelta(minutes=SEMINAR_REPLY_GAP_MIN)))):
        return True                         # just answered: the team sees the rest (no burst of repeats)
    AC.seminar_lead(db, conv, profile_name)
    opp, inq = _contact_bits(db, conv)
    name = (profile_name or "").strip().split(" ")[0] if (profile_name or "").strip() else ""
    _seminar_links_text(db, conv, opp, name, v)
    _note(db, opp, inq, f"Seminar question on WhatsApp: “{(text or '').strip()[:160]}” — sent the registration "
                        "and group links")
    return True


def _seminar_links_text(db, conv, opp, name: str, v: dict) -> None:
    """Reserve your seat (payment form) + join the group — English and Telugu, as a free reply."""
    body = (f"🙏 Thank you{', ' + name if name else ''}!\n\n✅ *Reserve your seat* for the masterclass on "
            f"*{v['seminar_when']}* ({v['seminar_fee']}) by registering here:\n👉 {v['seminar_pay']}")
    if v["seminar_group_link"]:
        body += (f"\n\n👥 *Join our masterclass WhatsApp group* for all the details and answers to your questions:\n"
                 f"👉 {v['seminar_group_link']}")
    body += ("\n\n🙏 మీ సీటు రిజర్వ్ చేసుకోవడానికి పై లింక్ ద్వారా రిజిస్టర్ చేసుకోండి. పూర్తి వివరాల కోసం మా "
             "WhatsApp గ్రూప్‌లో జాయిన్ అవ్వండి.")
    _text(db, conv, body, opp)
    db.execute("UPDATE messages SET template_key = 'flow:seminar_reply' WHERE id = (SELECT MAX(id) FROM messages "
               "WHERE conversation_id = ?)", (conv["id"],))


def seminar_catchup(db, since: str) -> str:
    """Once: everyone who wrote the seminar ad's "more info on this?" since `since` gets the registration and group
    links (a free reply inside their 24-hour window). Skips opted-out people and anyone who already got them."""
    from . import academy as AC
    v = AC.seminar_vars(db)
    if not v["seminar_pay"]:
        return "no payment link set"
    window = to_iso(now_utc() - timedelta(hours=I.SERVICE_WINDOW_H))
    sent = skipped = 0
    rows = db.all("SELECT DISTINCT c.* FROM conversations c JOIN messages m ON m.conversation_id = c.id WHERE "
                  "m.direction = 'in' AND LOWER(m.body) LIKE '%more info on this%' AND m.created_at >= ?", (since,))
    for conv in rows:
        cid = conv.get("contact_id")
        if (conv.get("last_inbound_at") or "") < window or db.scalar(
                "SELECT 1 FROM messages WHERE conversation_id = ? AND direction = 'out' AND (template_key = "
                "'flow:seminar_reply' OR body LIKE ?)", (conv["id"], "%" + (v["seminar_group_link"] or "~") + "%")) \
                or (cid and (I.opted_out(db, cid) or db.scalar("SELECT do_not_contact FROM contacts WHERE id = ?",
                                                               (cid,)))):
            skipped += 1
            continue
        said = {(r["body"] or "").strip().lower().rstrip(".!") for r in db.all(
            "SELECT body FROM messages WHERE conversation_id = ? AND direction = 'in'", (conv["id"],))}
        if said & I.OPT_OUT_WORDS:              # wrote STOP (also before they were a contact)
            skipped += 1
            continue
        AC.seminar_lead(db, conv, None)
        opp, inq = _contact_bits(db, conv)
        name = ((inq or {}).get("full_name") or "").split(" ")[0] if inq else ""
        _seminar_links_text(db, conv, opp, "" if name.lower() in ("whatsapp", "") else name, v)
        _note(db, opp, inq, "Sent the seminar registration and WhatsApp group links (follow-up to the ad enquiry)")
        sent += 1
    return f"seminar links sent {sent}, skipped {skipped}"


PAID_WORDS = {"yes", "paid", "done", "yes paid", "i paid", "i have paid", "payment done", "paid it", "completed",
              "yes done", "done payment", "payment completed", "ok paid", "yes i paid", "i've paid"}


def _seminar_paid(db, conv, profile_name) -> None:
    """They say they paid: the seat is booked in the next session, the joining link goes now (free reply inside the
    24-hour window), the 2-hour reminder follows; a counsellor checks the payment in Cashfree."""
    from . import academy as AC
    lid = AC.seminar_lead(db, conv, profile_name)
    opp, inq = _contact_bits(db, conv)
    eid, b = AC.seminar_self_paid(db, lid)
    if not b:
        _note(db, opp, inq, "Says they paid for the seminar, but no session is set — call them")
        _callback(db, conv, opp, inq, profile_name)
        return
    when = AC.seminar_when(b)
    body = (f"Thank you, {(inq or {}).get('full_name') or profile_name or 'there'}! 🎉 Your seat for the masterclass on "
            f"*{when}* is booked.")
    body += (f"\n\n👥 *Join the masterclass WhatsApp group:* {b['join_link']}\n\nThe class link and all updates are "
             "shared in the group. We will also remind you 2 hours before the class. ⏰" if b.get("join_link") else
             "\n\nWe will send you the group link here before the class. ⏰")
    _text(db, conv, body, opp)
    db.update("conversations", conv["id"], {"flow_step": None})
    _note(db, opp, inq, "Says they paid for the seminar — seat booked and WhatsApp group link sent")
    _task(db, opp, inq, "Seminar: says they paid — check the payment in Cashfree (cancel the seat if not paid)",
          "high", 240)
    if inq and inq.get("owner_id"):
        T.notify(db, inq["owner_id"], "hot_lead", f"{inq['full_name']} says they paid for the seminar — check "
                 "Cashfree", _inq_link(inq))


def _text(db, conv, body: str, opp=None) -> None:
    prov = messaging.provider(I._config())
    res = send_raw(prov, conv["phone"], {"type": "text", "text": {"body": body[:4000], "preview_url": True}},
                   conv.get("business_number_id"))
    now = now_iso()
    db.insert("messages", {"conversation_id": conv["id"], "direction": "out", "kind": "text", "template_key": "flow:text",
                           "body": body[:4000], "status": res["status"], "provider": prov.name,
                           "provider_message_id": res.get("provider_message_id"),
                           "error": res.get("detail") if res["status"] == "failed" else None,
                           "opportunity_id": opp["id"] if opp else None, "created_at": now, "status_at": now,
                           "from_number_id": conv.get("business_number_id")})
    db.update("conversations", conv["id"], {"last_message_at": now, "last_outbound_at": now, "updated_at": now})


def _note(db, opp, inq, text) -> None:
    if opp:
        T.add_activity(db, None, "opportunity", opp["id"], "system", text)
    elif inq:
        T.add_activity(db, None, _etype(inq), inq["id"], "system", text)


def _task(db, opp, inq, title, priority, minutes) -> None:
    owner = (opp or {}).get("primary_owner_id") or (inq or {}).get("owner_id")
    if not owner:
        return
    etype, eid = ("opportunity", opp["id"]) if opp else (_etype(inq), inq["id"])
    if db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = ? AND entity_id = ? AND status = 'open' AND title = ?",
                 (etype, eid, title)):
        return
    T.create_task(db, None, title=title, assignee_id=owner, due_at=T.first_contact_due(minutes), task_type="call",
                  priority=priority, entity_type=etype, entity_id=eid)


def _callback(db, conv, opp, inq, profile_name) -> None:
    if not opp and not inq:
        send_step(db, conv, "start", profile_name, force=True)
        return
    etype, eid = ("opportunity", opp["id"]) if opp else (_etype(inq), inq["id"])
    if not db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = ? AND entity_id = ? AND status = 'open' AND "
                     "title LIKE 'Replied on WhatsApp%'", (etype, eid)):     # the inbox may have made one already
        _task(db, opp, inq, "Asked for a call on WhatsApp — call now", "high", 30)
    owner = (opp or {}).get("primary_owner_id") or (inq or {}).get("owner_id")
    if owner:
        name = (opp or {}).get("contact_name") or (inq or {}).get("full_name")
        link = f"/{'buyers' if opp and opp['kind'] == 'buyer' else 'sellers'}/{opp['id']}" if opp else \
            _inq_link(inq)
        T.notify(db, owner, "hot_lead", f"{name} asked for a call on WhatsApp — call now", link)
    send_step(db, conv, "callback_booked", profile_name, force=True)


def _send_form(db, conv, opp, inq, profile_name) -> None:
    from . import wa_auto as W
    if opp:
        who = W.responsible(db, opp)
        r = W.send_form(db, who, W._opp(db, opp["id"])) if who else {"status": "blocked"}
        if r["status"] != "sent":
            if W.open_form(db, opp):
                _text(db, conv, "Your personal form link was sent to you recently — please use that message. "
                                "Need a new one? Reply *call me* and your advisor will help.", opp)
            else:
                _callback(db, conv, opp, inq, profile_name)
        return
    if inq and inq.get("_entity"):                 # Academy / Staff people have no web form: their counsellor calls
        _callback(db, conv, opp, inq, profile_name)
        return
    if inq:
        _text(db, conv, f"Please share your details here: {W.link_base()}/f/{inq['kind']} — it takes 2 minutes. "
                        "Our team will call you after that.")
        return
    send_step(db, conv, "start", profile_name, force=True)


def _send_deck(db, conv, opp, profile_name) -> None:
    from . import offer as OF
    from . import wa_auto as W
    if not opp or opp["kind"] != "buyer":
        send_step(db, conv, "start" if not opp else CATEGORY_MENU[opp["kind"]], profile_name, force=True)
        return
    link = f"{W.link_base()}/m/{OF.token(opp['id'])}"
    who = W.responsible(db, opp)
    _text(db, conv, OF.message(opp, who["full_name"].split()[0] if who else "Salon Shastra", link), opp)
    if who:
        OF.mark_sent(db, who, opp)


def create_for_category(db, conv, kind: str, profile_name: str | None, from_ad: str | None = None) -> None:
    """The person chose a category in the first message: make the lead / inquiry (once) in the right place."""
    from . import lead_sort
    from . import wa_leads
    ld = lead_sort.open_lead(db, conv.get("phone"))
    if ld:                       # they told us what they want: the team sees it on the lead to sort
        T.add_activity(db, None, "inquiry", ld["id"], "system", f"Chose “{TOPIC.get(kind, kind)}” on WhatsApp — "
                       "their record is made there; sort this lead the same way after the call")
    if kind in REQUEST_KINDS:                 # its own request, even for someone we already know
        from . import requests as RQ
        RQ.create_from_whatsapp(db, conv, kind, profile_name, from_ad)
        return
    opp, inq = _contact_bits(db, conv)
    if opp or inq:
        return
    if kind in ("seller", "buyer"):
        wa_leads.create_from_chat(db, conv["phone"], kind, profile_name, conv["id"],
                                  ("Click-to-WhatsApp ad: " + from_ad) if from_ad else
                                  ("WhatsApp chat — chose “" + {"seller": "I own a salon",
                                                                "buyer": "I want to invest / own a salon"}[kind] + "”"))
        return
    if kind == "academy":
        from . import academy as AC
        AC.lead_from_whatsapp(db, conv, profile_name, from_ad)
        return
    if kind == "job":
        from . import staff as ST
        ST.from_whatsapp(db, conv, profile_name, from_ad)
        return
    from . import inquiries as Q
    from .progress import round_robin
    admin = db.one("SELECT * FROM users WHERE role = 'super_admin' AND is_active = 1 ORDER BY id LIMIT 1")
    owner = round_robin(db, "seller") or (admin or {}).get("id")
    if not admin:
        return
    try:
        iid = Q.create(db, admin, kind, {"full_name": (profile_name or "WhatsApp enquiry").strip()[:80] or "WhatsApp enquiry",
                                   "phone": conv["phone"][-10:], "source": "meta_ad" if from_ad else "whatsapp",
                                   "owner_id": str(owner), "follow_up_due": "",
                                   "notes": ("From the ad: " + from_ad) if from_ad else "Chose this on WhatsApp",
                                   "allow_duplicate": ""})
    except ValidationError:
        log.info("inquiry from WhatsApp not created (duplicate or invalid)")
        return
    T.create_task(db, None, title=f"New {Q.KINDS[kind].lower()} on WhatsApp — call them", assignee_id=owner,
                  due_at=T.first_contact_due(10), task_type="call", priority="high", entity_type="inquiry",
                  entity_id=iid)
    if conv.get("id"):
        db.execute("UPDATE conversations SET assigned_to = COALESCE(assigned_to, ?) WHERE id = ?", (owner, conv["id"]))


# -- triggers: nobody is left halfway --------------------------------------------------------------
TOPIC = {"seller": "selling your salon or bringing in a partner", "buyer": "owning a salon with us",
         "academy": "our academy courses", "job": "salon jobs", "hire": "staff for your salon",
         "salon_help": "help for your salon", "chairpe": "ChairPe", "other": "your enquiry"}
DONE_STEPS = {"details_thanks", "callback_booked", "advisor", "not_interested", "after_hours"}
NUDGE_AFTER_H, FOLLOWUP_AFTER_H, GIVE_UP_AFTER_H = 2, 23, 72


def followups(db, config=None) -> str:
    """Every 15 minutes in the daytime, for people who stopped in the middle of a flow:
    * 2+ hours since their last message (still inside WhatsApp's 24-hour window): one free nudge repeating the step;
    * 23-72 hours (window closed): one approved template from their advisor, with the advisor's number.
    Never more than one of each per conversation, never after STOP / do-not-contact, never in quiet hours."""
    from . import automations as A
    if A.quiet_now(db, config):
        return "quiet hours"
    now = now_utc()
    nudged = followed = 0
    rows = db.all("SELECT * FROM conversations WHERE flow_step IS NOT NULL AND last_inbound_at IS NOT NULL AND "
                  "last_inbound_at >= ? AND last_inbound_at <= ?",
                  (to_iso(now - timedelta(hours=GIVE_UP_AFTER_H)), to_iso(now - timedelta(hours=NUDGE_AFTER_H))))
    from .chat_care import bot_paused
    for conv in rows:
        if conv["flow_step"] in DONE_STEPS or bot_paused(conv):    # a team member is talking to them
            continue
        opp, inq = _contact_bits(db, conv)
        cid = conv.get("contact_id") or (opp or {}).get("contact_id")
        if not (opp or inq):
            continue
        if cid and (I.opted_out(db, cid) or db.scalar("SELECT do_not_contact FROM contacts WHERE id = ?", (cid,))):
            continue
        def sent_since(keys):
            return db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND direction = 'out' AND "
                             "template_key IN (" + ",".join("?" * len(keys)) + ") AND created_at >= ?",
                             (conv["id"], *keys, conv["last_inbound_at"]))
        hours = (now - _parse(conv["last_inbound_at"])).total_seconds() / 3600
        if hours < FOLLOWUP_AFTER_H:
            if sent_since(["flow:nudge"]):
                continue
            _text(db, conv, "Just checking in 🙂 — whenever you're ready:", opp)
            db.execute("UPDATE messages SET template_key = 'flow:nudge' WHERE id = (SELECT MAX(id) FROM messages "
                       "WHERE conversation_id = ?)", (conv["id"],))
            send_step(db, conv, conv["flow_step"], force=True)
            nudged += 1
        elif not sent_since(["enquiry_followup_direct", "details_pending_direct", "seminar_followup_direct",
                             "enquiry_open_u", "seminar_seat_u"]) and \
                _template_followup(db, conv, opp, inq):
            followed += 1
    return f"{nudged} nudged, {followed} followed up with a template"


def _parse(iso):
    from datetime import datetime
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _template_followup(db, conv, opp, inq) -> bool:
    """Outside the 24-hour window: the approved follow-up template, from the advisor, with their number."""
    from . import broadcast as BC
    from . import wa_auto as W
    kind = (opp or {}).get("kind") or (inq or {}).get("kind")
    who = _advisor(db, opp, inq)
    if not who:
        return False
    if opp:
        target = W._opp(db, opp["id"])
    else:
        cid = BC.contact_for(db, inq["phone_normalized"], inq["full_name"], who, inq.get("city"))
        BC.grant(db, cid, "service_contact", f"inquiry:{inq['kind']}:whatsapp", who, "They wrote to us on WhatsApp")
        target = {"id": None, "contact_id": cid, "contact_name": inq["full_name"]}
    shared = db.scalar("SELECT COUNT(*) FROM activities WHERE entity_type = ? AND entity_id = ? AND body LIKE "
                       "'WhatsApp answer —%'", ("opportunity" if opp else _etype(inq), (opp or inq)["id"]))
    key = "details_pending" if shared else "enquiry_followup"
    keys = [f"{key}_direct"]
    v = {**W.variables_for(db, who, target), "topic": TOPIC.get(kind, "Salon Shastra")}
    from . import academy as AC
    if inq and inq.get("_entity") == AC.ENTITY and (conv.get("flow_step") or "").startswith("seminar"):
        keys = ["seminar_followup_direct"]          # stopped in the seminar flow: the seminar follow-up
        v["when"] = AC.seminar_vars(db)["seminar_when"]
    t = W.pick(db, keys, v)
    if not t:
        return False
    try:
        I.send(db, who, contact_id=target["contact_id"], opportunity_id=target.get("id"), template_key=t["key"],
               variables=v, system=True)
    except ValidationError:
        return False
    _note(db, opp, inq, f"No reply on WhatsApp for a day — follow-up sent: “{t['name']}”")
    return True


# -- the Salon Shastra picture set (scripts/make_wa_images.py draws them in the brand style) ----------
BRAND_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "brand", "wa")


def brand_images() -> dict[str, str]:
    """step key -> file path of the brand picture made for it."""
    if not os.path.isdir(BRAND_DIR):
        return {}
    return {f.rsplit(".", 1)[0]: os.path.join(BRAND_DIR, f) for f in sorted(os.listdir(BRAND_DIR))
            if f.lower().endswith((".png", ".jpg"))}


def install_brand_images(db, actor, replace: bool = False) -> dict:
    """Put the Salon Shastra picture on each auto-reply it was made for. A step that already has a picture keeps
    it unless replace=True. Re-running reuses the pictures already uploaded (no duplicates)."""
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    ensure_steps(db)
    out = {"added": [], "kept": [], "missing": []}
    for key, path in brand_images().items():
        st = db.one("SELECT id, title, media_id FROM wa_flow_steps WHERE key = ?", (key,))
        if not st:
            out["missing"].append(key)
            continue
        fname = f"salon-shastra-{key}{os.path.splitext(path)[1]}"
        mid = db.scalar("SELECT id FROM wa_media WHERE filename = ? ORDER BY id DESC LIMIT 1", (fname,))
        if st["media_id"] and (st["media_id"] == mid or not replace):
            out["kept"].append(st["title"])
            continue
        if not mid:
            with open(path, "rb") as fh:
                mid = upload(db, actor, fh.read(), fname, f"Salon Shastra — {st['title']}")
        with db:
            db.execute("UPDATE wa_flow_steps SET media_id = ? WHERE id = ?", (mid, st["id"]))
            audit.record(db, actor["id"], "wa_flow.brand_image", "wa_flow_step", st["id"], {"media": mid})
        out["added"].append(st["title"])
    return out
