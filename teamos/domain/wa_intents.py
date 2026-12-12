"""Free smart replies: understand what a prospect means from what they type, using sample sentences (utterances) the
team keeps — the same idea as the utterances in Meta ads. No AI service, no cost, nothing leaves TeamOS.

Matching tolerates spelling mistakes, word order, extra words and Hindi / Telugu written in English letters: every
message is cleaned (lower case, punctuation, common filler words), words are compared fuzzily, and the best sample
sentence wins if it scores above the threshold. Every message is logged with what it matched (or nothing), so the team
can teach it new sentences with one click.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from .. import audit
from ..permissions import user_can
from ..timeutil import now_iso
from .errors import PermissionDenied, ValidationError

THRESHOLD = 0.55
STOP = {"i", "im", "i'm", "me", "we", "us", "you", "your", "a", "an", "the", "to", "for", "of", "in", "on",
        "at", "is", "am", "are", "be", "it", "this", "that", "and", "or", "please", "pls", "plz", "sir", "madam", "mam",
        "hi", "hii", "hello", "hey", "dear", "ok", "okay", "kindly", "can", "could", "would", "will", "do", "does",
        "want", "wanted", "need", "looking", "like", "know", "tell", "about", "with", "some", "any", "there", "get",
        "hai", "hain", "ka", "ki", "ke", "ko", "se", "mein", "mujhe", "main", "aap", "andi", "garu", "naku", "na",
        "just", "also", "very", "so"}
# words that only show general interest: they count, but a sentence made only of them never outranks a real topic
GENERIC = {"info", "information", "inform", "detail", "details", "more", "know", "tell", "send", "share", "what",
           "how", "interest", "interested", "about", "work", "please"}
# words that mean the same thing for our business
SYNONYMS = {"parlour": "salon", "parlor": "salon", "saloon": "salon", "spa": "salon", "studio": "salon",
            "shop": "salon", "dukan": "salon", "business": "salon", "beauty": "salon", "unisex": "salon",
            "sale": "sell", "selling": "sell", "sold": "sell", "bechna": "sell", "bechni": "sell", "becha": "sell",
            "ammali": "sell", "ammakam": "sell", "close": "sell", "closing": "sell", "exit": "sell",
            "invest": "invest", "investing": "invest", "investment": "invest", "investor": "invest",
            "franchisee": "franchise", "franchises": "franchise", "partnership": "partner", "partners": "partner",
            "buy": "buy", "buying": "buy", "purchase": "buy", "kharidna": "buy", "konali": "buy", "open": "start",
            "opening": "start", "kholna": "start", "launch": "start", "setup": "start", "courses": "course",
            "classes": "course", "class": "course", "training": "course", "academy": "course", "learn": "course",
            "learning": "course", "jobs": "job", "vacancy": "job", "vacancies": "job", "hiring": "job",
            "naukri": "job", "work": "job", "opening's": "job", "salary": "job", "fee": "fees", "charges": "price",
            "cost": "price", "rate": "price", "much": "price", "call": "call", "calling": "call", "phone": "call",
            "ring": "call", "contact": "call", "address": "location", "where": "location", "located": "location",
            "branch": "location", "office": "location", "valuation": "value", "worth": "value", "evaluate": "value",
            "seminars": "seminar", "seminor": "seminar", "semina": "seminar", "semenar": "seminar",
            "webinar": "seminar", "workshop": "seminar", "workshops": "seminar", "masterclass": "seminar",
            "mummy": "mummy", "mumy": "mummy", "mummi": "mummy", "micro": "microcurrent",
            "microcurrents": "microcurrent", "circle": "circles", "darkcircles": "circles",
            "staffs": "staff", "worker": "staff", "workers": "staff", "employee": "staff", "employees": "staff",
            "manpower": "staff", "required": "require", "requirement": "require", "requirements": "require",
            "chairpay": "chairpe", "chair-pe": "chairpe", "chairpay's": "chairpe", "opportunities": "opportunity",
            "oppurtunity": "opportunity", "opportunity's": "opportunity", "careers": "career", "admission": "course",
            "joining": "join", "consulting": "consult", "consultant": "consult", "consultancy": "consult",
            "grow": "growth", "growing": "growth", "customers": "customer", "clients": "customer",
            "marketing": "marketing", "promotion": "marketing"}

DEFAULT_INTENTS = [
    ("more_info", "Wants more information (the usual first message from an ad)", None, "step", "menu",
     ["i want to know more information about it", "can i get more info on this", "more information please",
      "tell me more", "i am interested in this", "send me the details", "please share details",
      "i would like to know more", "what is this about", "how does it work", "interested want to know more"]),
    ("sell_salon", "Wants to sell / find a partner for their salon", "seller", "category", "seller",
     ["sell my salon", "want to sell my salon", "put my salon for sale", "sell my beauty parlour", "close my salon",
      "need a partner for my salon", "investor for my salon", "my salon is running in loss", "salon bechna hai",
      "partner chahiye salon ke liye", "naa salon ammali", "how much is my salon worth", "valuation of my salon",
      "exit from my salon business", "salon owner", "i am a salon owner", "owner of a salon", "i have a salon",
      "my own salon", "i want to sell my salon", "sell salon", "salon for sale", "selling my salon", "sell my parlour"]),
    ("franchise", "Asks about franchise / partnership models", "buyer", "deck", "",
     ["franchise details", "salon franchise", "franchise cost", "how to take your franchise", "partnership model",
      "send franchise brochure", "franchise investment and returns", "become a franchise partner"]),
    ("invest_salon", "Wants to invest in / open / buy a salon", "buyer", "step", "buyer_q_city",
     ["want to invest in a salon", "open a new salon", "start a salon business", "buy a running salon",
      "salon business opportunity", "invest in beauty business", "salon kholna hai", "ready made salon for sale",
      "how much investment for salon", "own a salon", "returns on salon investment", "salon konali"]),
    ("is_investor", "Says they are an investor / buyer", "buyer", "category", "buyer",
     ["investor", "i am an investor", "salon investor", "buyer", "i want to buy", "business investor", "i want to invest", "invest", "i want to buy a salon", "buy salon", "investment opportunity in salon"]),
    ("academy", "Asks about academy courses", "academy", "category", "academy",
     ["course details", "hair course fees", "beautician course", "makeup course", "academy admission",
      "learn hairdressing", "nail art course", "training with certificate", "course duration and fees",
      "barber training", "student", "i want to learn", "academy student", "i want to join the course", "join course", "course fees", "fees for course", "course", "admission details", "hairdressing course", "makeup academy", "beauty course", "makeup course fees", "what is the course fees"]),
    ("seminar", "Wants the seminar / workshop details (Meta ad)", "academy", "step", "seminar_info",
     ["interested in seminar", "i want to join the seminar", "seminar details", "seminar fees", "seminar registration",
      "register for seminar", "join online seminar", "workshop details", "when is the seminar", "seminar date and time",
      "mummy mask facial", "mummy mask facial seminar", "ems microcurrent", "microcurrent fingers",
      "dark circles treatment", "dark circle treatment seminar", "facial seminar", "skin treatment workshop",
      "where is the seminar", "seminar address", "how to register seminar", "i want to attend the seminar", "seminar", "masterclass", "mummy mask", "dark circles", "microcurrent", "ems device", "online masterclass", "15th december class", "zion academy", "seminar link", "seminar payment"]),
    ("job", "Looking for a job in a salon", "job", "category", "job",
     ["job vacancy", "looking for a job", "any openings for stylist", "need work in salon", "hair stylist job",
      "beautician job", "barber job", "salary for stylist", "salon manager job", "naukri chahiye",
      "job seeker", "looking for work", "stylist", "i want job", "job", "job opportunity", "opportunity", "any opportunity for me", "work opportunity", "career in salon", "are you hiring", "i need a job", "job for me", "vacancy for beautician", "looking for opportunity", "job in salon"]),
    ("hire", "Salon needs staff (hiring)", "hire", "category", "hire",
     ["i need staff", "need staff for my salon", "staff", "staff required", "staff requirement", "salon staff",
      "need stylist for my salon", "need beautician for my salon", "hiring staff for my salon",
      "we need workers in our salon", "looking for staff", "hiring staff", "we are hiring staff", "need hair stylist for salon", "manpower for salon",
      "send me staff", "staff for parlour", "need barber for my shop", "recruit staff"]),
    ("salon_help", "Salon owner wants help to run / grow the salon", "salon_help", "category", "salon_help",
     ["help for my salon", "need help with my salon", "salon consulting", "grow my salon", "salon growth",
      "increase customers in my salon", "salon marketing", "my salon is not running well", "salon business help",
      "improve my salon business", "salon consultant", "need customers for my salon", "help salon owners"]),
    ("chairpe", "ChairPe", "chairpe", "category", "chairpe",
     ["chairpe", "chair pe", "about chairpe", "chairpe details", "chairpe app", "rent a chair in salon",
      "chair rental", "salon chair on rent", "chair pe details"]),
    ("call_me", "Wants a call", None, "callback", "",
     ["call me", "please call me", "call me back", "can you call", "contact me", "talk to someone",
      "speak to your team", "give me a call", "phone me"]),
    ("price", "Asks about price / fees / cost", None, "advisor", "",
     ["what is the price", "how much does it cost", "your charges", "fees details", "price list", "what are the fees"]),
    ("location", "Asks where we are / office address", None, "advisor", "",
     ["where is your office", "office address", "location please", "where are you located", "how to reach you"]),
]


# -- the matcher ------------------------------------------------------------------------------------
def _stem(w: str) -> str:
    for suf in ("ings", "ing", "ies", "es", "ed", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def words(text: str) -> list[str]:
    t = re.sub(r"[^\w\s]", " ", (text or "").lower())
    out = []
    for w in t.split():
        if w in STOP or len(w) < 2 or w.isdigit():
            continue
        w = SYNONYMS.get(w, w)
        out.append(SYNONYMS.get(_stem(w), _stem(w)))
    return out


def _word_match(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if len(a) >= 4 and len(b) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.8:
        return 0.85                                   # a spelling mistake: "franchis", "salun", "cours"
    return 0.0


def similarity(message: str, sample: str) -> float:
    """How well a message matches one sample sentence (0..1): the share of the sample's meaningful words found in the
    message (fuzzily), lightly penalised when the message is much longer (lots of unrelated words)."""
    m, s = words(message), list(dict.fromkeys(words(sample)))      # each word counts once
    if not m or not s:
        return 0.0
    generic_only = all(w in GENERIC or _stem(w) in GENERIC for w in set(s))
    found = sum(max((_word_match(x, y) for y in m), default=0) for x in s) / len(s)
    extra = max(0, len(set(m)) - len(set(s)))
    score = found * (1 - min(0.3, 0.04 * extra))
    if len(set(s)) == 1:
        score = min(score, 0.8)       # a one-word sample ("fees") never beats a fuller one ("beautician course fees")
    if generic_only:
        score = min(score, 0.7)       # "send me the details" never beats "franchise details"
    return round(score, 3)


def intents(db, active_only: bool = True) -> list[dict]:
    ensure(db)
    rows = db.all("SELECT * FROM wa_intents " + ("WHERE is_active = 1 " if active_only else "") +
                  "ORDER BY position, id")
    for r in rows:
        r["samples"] = [u.strip() for u in (r["utterances"] or "").splitlines() if u.strip()]
    return rows


def match(db, text: str) -> tuple[dict | None, float, str | None]:
    """(intent, score, the sample sentence it matched) — or (None, best score, None) below the threshold."""
    best, score, sample = None, 0.0, None
    for it in intents(db):
        for u in it["samples"]:
            s = similarity(text, u)
            if s > score or (s == score and s and sample and len(words(u)) > len(words(sample))):
                best, score, sample = it, s, u          # a tie goes to the more specific sentence
    if score < THRESHOLD:
        return None, score, None
    return best, score, sample


def log(db, conv_id, text: str, intent: dict | None, score: float) -> None:
    db.insert("wa_intent_log", {"conversation_id": conv_id, "text": (text or "")[:500],
                                "intent_key": intent["key"] if intent else None, "score": score,
                                "created_at": now_iso()})


# -- admin ------------------------------------------------------------------------------------------
def ensure(db) -> None:
    if db.scalar("SELECT COUNT(*) FROM wa_intents"):
        _top_up(db)
        return
    now = now_iso()
    with db:
        for pos, (key, name, cat, action, target, samples) in enumerate(DEFAULT_INTENTS):
            db.insert("wa_intents", {"key": key, "name": name, "utterances": "\n".join(samples), "action": action,
                                     "target": target or None, "category": cat, "is_active": 1, "position": pos,
                                     "updated_at": now})


def save(db, actor, intent_id: int | None, form) -> int:
    from .wa_flows import ACTIONS, CATEGORY_MENU
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    name = (form.get("name") or "").strip()[:120]
    samples = [u.strip()[:200] for u in (form.get("utterances") or "").splitlines() if u.strip()]
    if not name:
        raise ValidationError({"name": "Name what the prospect wants."})
    if not samples:
        raise ValidationError({"utterances": "Add at least one sample sentence (one per line)."})
    action = form.get("action")
    if action not in ACTIONS:
        raise ValidationError({"action": "Choose what TeamOS does."})
    target = (form.get("target") or "").strip() or None
    cat = form.get("category") if form.get("category") in CATEGORY_MENU else None
    if action == "category" and target not in CATEGORY_MENU:
        target = cat
        if not target:
            raise ValidationError({"category": "Choose the category."})
    if action == "step":
        keys = {r["key"] for r in db.all("SELECT key FROM wa_flow_steps")} | {"menu"}
        if target not in keys:
            raise ValidationError({"target": "Choose the step to send."})
    if action == "url" and not (target or "").startswith("https://"):
        raise ValidationError({"target": "Enter a web address starting with https://"})
    row = {"name": name, "utterances": "\n".join(dict.fromkeys(samples)), "action": action, "target": target,
           "category": cat, "is_active": 0 if form.get("is_active") == "0" else 1, "updated_by": actor["id"],
           "updated_at": now_iso()}
    with db:
        if intent_id:
            db.update("wa_intents", intent_id, row)
        else:
            key = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40] or "intent"
            while db.scalar("SELECT id FROM wa_intents WHERE key = ?", (key,)):
                key += "_x"
            intent_id = db.insert("wa_intents", {**row, "key": key,
                                                 "position": (db.scalar("SELECT MAX(position) FROM wa_intents") or 0) + 1})
        audit.record(db, actor["id"], "wa_intent.saved", "wa_intent", intent_id, {"samples": len(samples)})
    return intent_id


def teach(db, actor, log_id: int, intent_id: int) -> None:
    """Add a message the system did not understand to an intent's sample sentences."""
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    entry = db.one("SELECT * FROM wa_intent_log WHERE id = ?", (log_id,))
    it = db.one("SELECT * FROM wa_intents WHERE id = ?", (intent_id,))
    if not entry or not it:
        raise ValidationError("Not found.")
    samples = [u for u in (it["utterances"] or "").splitlines() if u.strip()]
    text = entry["text"].strip()[:200]
    with db:
        if text.lower() not in (u.lower() for u in samples):
            db.update("wa_intents", intent_id, {"utterances": "\n".join(samples + [text]), "updated_by": actor["id"],
                                                "updated_at": now_iso()})
        db.execute("UPDATE wa_intent_log SET intent_key = ?, score = 1 WHERE text = ? AND intent_key IS NULL",
                   (it["key"], entry["text"]))
        audit.record(db, actor["id"], "wa_intent.taught", "wa_intent", intent_id, {"text": text[:80]})


def unmatched(db, limit: int = 40) -> list[dict]:
    return db.all("SELECT l.*, c.phone FROM wa_intent_log l LEFT JOIN conversations c ON c.id = l.conversation_id "
                  "WHERE l.intent_key IS NULL ORDER BY l.id DESC LIMIT ?", (limit,))


def stats(db) -> dict:
    rows = db.all("SELECT intent_key, COUNT(*) AS n FROM wa_intent_log GROUP BY intent_key")
    total = sum(r["n"] for r in rows)
    understood = sum(r["n"] for r in rows if r["intent_key"])
    return {"total": total, "understood": understood, "rate": round(100 * understood / total) if total else None,
            "by": {r["intent_key"]: r["n"] for r in rows if r["intent_key"]}}


# -- which vertical an ad is for ---------------------------------------------------------------------
# ads for a specific offer open its own step straight away (the vertical comes from AD_WORDING below)
AD_STEPS = [("seminar_info", r"\b(seminars?|workshops?|webinars?|masterclass|mummy mask|microcurrent|dark circles?)\b")]


def ad_step(ref: dict | None) -> str | None:
    text = " ".join(str((ref or {}).get(k) or "") for k in ("headline", "body", "source_url")).lower()
    for key, pattern in AD_STEPS:
        if re.search(pattern, text):
            return key
    return None


AD_WORDING = [
    ("job", r"\b(we are hiring|hiring|job|jobs|vacanc\w*|careers?|join our team|stylists? wanted)\b"),
    ("academy", r"\b(academy|course|courses|training|certificat\w*|classes|learn|admissions?|seminars?|"
                r"workshops?|webinars?|masterclass|mummy mask|microcurrent|dark circles?)\b"),
    ("seller", r"\b(sell your|selling your|your salon|salon owners?|valuation|exit your|partner for your)\b"),
    ("buyer", r"\b(salons? for sale|running salons?|own a salon|own your salon|franchise|invest\w*|investors?|"
              r"business opportunit\w*|start your salon|open your salon)\b"),
]


def ad_label(ref: dict | None) -> str:
    ref = ref or {}
    return ((ref.get("headline") or ref.get("body") or ref.get("source_url") or "ad").strip())[:150]


def ad_category(db, ref: dict | None) -> str | None:
    """seller / buyer / academy / job for a click-to-WhatsApp ad: an admin's ad routes first (ad id or words in the
    ad), then what the ad's own headline and text are about (the same sample sentences)."""
    if not ref:
        return None
    ids = {str(ref.get(k) or "").strip() for k in ("source_id", "ad_id", "ctwa_clid")} - {""}
    text = " ".join(str(ref.get(k) or "") for k in ("headline", "body", "source_url")).lower()
    for r in db.all("SELECT pattern, category FROM wa_ad_routes ORDER BY id"):
        m = (r["pattern"] or "").strip().lower()
        if m and (m in {i.lower() for i in ids} or (len(m) >= 3 and m in text)):
            return r["category"]
    # our ads speak to the prospect: "sell YOUR salon" is for owners; "salons for sale" / "own a salon" for investors
    for kind, pattern in AD_WORDING:
        if re.search(pattern, text):
            return kind
    if text.strip():
        best, score = None, 0.0
        for it in intents(db):
            if not it["category"]:
                continue
            for u in it["samples"]:
                sc = similarity(text, u)
                if sc > score:
                    best, score = it, sc
        if best and score >= THRESHOLD:
            return best["category"]
    return None


def ad_routes(db) -> list[dict]:
    return db.all("SELECT * FROM wa_ad_routes ORDER BY id")


def add_ad_route(db, actor, match: str, category: str) -> None:
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    match = (match or "").strip()[:200]
    if len(match) < 3:
        raise ValidationError({"match": "Enter the ad id, or a word or phrase from the ad (3+ characters)."})
    if category not in ("seller", "buyer", "academy", "job"):
        raise ValidationError({"category": "Choose the vertical."})
    with db:
        db.insert("wa_ad_routes", {"pattern": match, "category": category, "created_by": actor["id"],
                                   "created_at": now_iso()})
        audit.record(db, actor["id"], "wa_ad_route.added", None, None, {"match": match, "category": category})


def remove_ad_route(db, actor, route_id: int) -> None:
    if not user_can(db, actor, "settings.manage"):
        raise PermissionDenied("settings.manage")
    with db:
        db.execute("DELETE FROM wa_ad_routes WHERE id = ?", (route_id,))


def _top_up(db) -> None:
    """Built-in sample sentences added in an update reach intents that already exist (nothing is removed, an admin's
    own sentences stay). Runs once per update."""
    marker = "intents_topup_v6"
    if db.scalar("SELECT key FROM automation_settings WHERE key = ?", (marker,)):
        return
    with db:
        for key, _name, _cat, _act, _tgt, samples in DEFAULT_INTENTS:
            r = db.one("SELECT id, utterances FROM wa_intents WHERE key = ?", (key,))
            if not r:                         # a built-in intent added in this update
                db.insert("wa_intents", {"key": key, "name": _name, "utterances": "\n".join(samples), "action": _act,
                                         "target": _tgt or None, "category": _cat, "is_active": 1,
                                         "position": (db.scalar("SELECT MAX(position) FROM wa_intents") or 0) + 1,
                                         "updated_at": now_iso()})
                continue
            have = [u for u in (r["utterances"] or "").splitlines() if u.strip()]
            low = {u.lower() for u in have}
            add = [u for u in samples if u.lower() not in low]
            if add:
                db.update("wa_intents", r["id"], {"utterances": "\n".join(have + add), "updated_at": now_iso()})
        db.insert("automation_settings", {"key": marker, "enabled": 0, "note": "built-in sample sentences added",
                                          "updated_at": now_iso()})
