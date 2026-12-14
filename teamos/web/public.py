"""Customer-facing forms (no staff login). Public quick forms + personal secure links (PRD §5.6).

Protection: quick forms carry a signed, time-limited form token, a honeypot field and per-IP rate limiting;
personal links are protected by their unguessable token (only its hash is stored). Neither can read or
write anything except the respondent's own submission.
"""
import json

from flask import (Blueprint, abort, current_app, jsonify, make_response, redirect, render_template, request,
                   url_for)
from itsdangerous import BadData, URLSafeTimedSerializer

from .. import i18n
from ..db import get_db
from ..domain import buyer_fields as BFD
from ..domain import form_templates as FT
from ..domain import forms as F
from ..domain.errors import ValidationError

bp = Blueprint("public", __name__, url_prefix="/f")

FORM_TOKEN_MAX_AGE = 12 * 60 * 60   # people fill these on the phone between other things


def _signer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="public-form")


def _ip_hash():
    return F.hash_ip(request.remote_addr, current_app.config["SECRET_KEY"])


def _page(template, status=200, **ctx):
    lang = i18n.pick(request)
    _ = lambda s: i18n.tr(s, lang)  # noqa: E731
    if "title" in ctx:
        ctx["title"], ctx["message"] = _(ctx["title"]), _(ctx.get("message"))
    resp = make_response(render_template(template, lang=lang, LANGS=i18n.LANGS, _=_, **ctx), status)
    if request.args.get("lang") in i18n.LANGS:
        resp.set_cookie("form_lang", lang, max_age=180 * 86400, samesite="Lax", httponly=True)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


def _uploads():
    out = {}
    for key, fs in request.files.items():
        if key.startswith("doc__") and fs and fs.filename:
            out[key[5:]] = (fs.read(), fs.filename)
    return out


def _remember_lang(db, sid):
    """Record which language the customer answered in (answers themselves are stored the same either way)."""
    if isinstance(sid, int):
        db.execute("UPDATE form_submissions SET lang = ? WHERE id = ?", (i18n.pick(request), sid))


OPEN_FORMS = {
    "pilot": {"key": "pilot_open", "title": "Salon Shastra Pilot Program",
              "intro": "This form helps us understand your salon’s current position, challenges, and opportunities "
                       "so we can provide personalized solutions to help you grow. Based on your answers we prepare "
                       "a free SWOT report for your salon with clear next steps.",
              "time": "05-10 minutes"},
    "investor": {"key": "investor_open", "title": "Planning a salon investment?",
                 "intro": "These questions help Salon Shastra understand your plan, your money and how much support "
                          "you'll need — so we can tell you honestly whether and how to invest. After you submit, "
                          "you can speak with our founder Vikas Rachakonda.",
                 "time": "about 10 minutes"},
}


@bp.route("/pilot", methods=["GET", "POST"])
@bp.route("/investor", methods=["GET", "POST"])
def open_form():
    """The two open questionnaires anyone can fill (ads, WhatsApp groups, website): the Pilot Program form for salon
    owners and the Investor form. Each submission creates the record, saves every answer and drafts the report."""
    from ..domain import investor as INV
    from ..domain import pilot as PIL
    kind = request.path.rstrip("/").rsplit("/", 1)[-1]
    meta = OPEN_FORMS[kind]
    mod = PIL if kind == "pilot" else INV
    db = get_db()
    answers, errors = {}, {}
    if request.method == "POST":
        ip = _ip_hash()
        try:
            if _signer().loads(request.form.get("form_token", ""), max_age=FORM_TOKEN_MAX_AGE) != meta["key"]:
                raise BadData("wrong form")
        except BadData:   # open too long: show the form again with every answer kept — never a dead end
            F.record_public_hit(db, ip, meta["key"], "bad_token")
            answers, _e = mod.parse_answers(request.form, lenient=True)
            from ..domain import geo
            return _page("public/open_form.html", meta=meta, kind=kind, Q=mod, answers=answers,
                         errors={"_": "The page was open for a long time. Your answers are kept — please press Submit "
                                      "once more."}, form_token=_signer().dumps(meta["key"]),
                         req_keys=REQUIRED_KEYS[kind], draft=request.form.get("draft", ""),
                         area_names=geo.known_area_names())
        if request.form.get("website"):
            F.record_public_hit(db, ip, meta["key"], "honeypot")
            return redirect(url_for("public.open_thanks", kind=kind))
        if F.public_rate_limited(db, ip):
            F.record_public_hit(db, ip, meta["key"], "rate_limited")
            return _page("public/message.html", 429, title="Too many submissions",
                         message="We have already received several forms from this connection. Please try again "
                                 "later or call us.")
        answers, errors = mod.parse_answers(request.form, lenient=True)
        errors.update(_need_name_and_mobile(kind, answers))
        phone_key = "contact_number" if kind == "pilot" else "phone"
        if answers.get(phone_key) and phone_key not in errors:
            from ..domain.common import normalize_indian_mobile
            perr = normalize_indian_mobile(answers[phone_key])[1]
            if perr:
                errors[phone_key] = perr
        if not request.form.get("consent_contact"):
            errors["consent_contact"] = "Please tick this box so we can contact you about your answers."
        if not errors:
            try:
                token = request.form.get("draft") or ""
                draft = PIL.resolve(db, token) if token else None
                if draft and draft["kind"] == ("seller" if kind == "pilot" else "buyer"):
                    mod.finish_public(db, draft, answers)          # the same record that was saved while filling
                    PIL.record_form_consent(db, draft["id"])       # they ticked "you may contact me" to submit
                else:
                    opp_id = mod.submit_public(db, answers, consent=True)
                    PIL.record_form_consent(db, opp_id)            # also when it went to an existing record
                    token = PIL.issue_link(db, opp_id)
                F.record_public_hit(db, ip, meta["key"], "submitted")
                return redirect(url_for("public_pilot.thanks", token=token))
            except ValidationError as e:
                raw = e.errors if isinstance(e.errors, dict) else {"_": str(e.errors)}
                # the record's field names → this form's question names, so the message shows on the right question
                rename = ({"full_name": "owner_name", "phone": "contact_number", "city": "location",
                           "locality": "location"} if kind == "pilot" else {})
                errors = {rename.get(k, k): v for k, v in raw.items()}
                errors["_"] = "Please check: " + " ".join(str(v) for v in raw.values())
    from ..domain import geo
    return _page("public/open_form.html", meta=meta, kind=kind, Q=mod, answers=answers, errors=errors,
                 form_token=_signer().dumps(meta["key"]), req_keys=REQUIRED_KEYS[kind],
                 draft=request.form.get("draft", ""), area_names=geo.known_area_names())


REQUIRED_KEYS = {"pilot": ("owner_name", "contact_number"), "investor": ("full_name", "phone")}


def _need_name_and_mobile(kind: str, answers: dict) -> dict:
    """The only two answers anyone must give: who they are and how to reach them. Everything else can be blank —
    the team completes it by call or WhatsApp."""
    name_key, phone_key = REQUIRED_KEYS[kind]
    out = {}
    if not answers.get(name_key):
        out[name_key] = "Please tell us your name."
    if not answers.get(phone_key):
        out[phone_key] = "Please give your mobile number so we can reach you."
    return out


@bp.route("/pilot/save", methods=["POST"])
@bp.route("/investor/save", methods=["POST"])
def open_save():
    """Saves the open form as it is being filled (each step), so nothing is lost if the person stops half-way.
    Needs a name and a valid mobile number; answers nothing else. Returns the personal link token (kept in the page)."""
    from ..domain import investor as INV
    from ..domain import pilot as PIL
    from ..domain.common import normalize_indian_mobile
    kind = request.path.strip("/").split("/")[-2]
    meta = OPEN_FORMS[kind]
    mod = PIL if kind == "pilot" else INV
    db = get_db()
    try:
        if _signer().loads(request.form.get("form_token", ""), max_age=FORM_TOKEN_MAX_AGE) != meta["key"]:
            raise BadData("wrong form")
    except BadData:
        return jsonify({"ok": False}), 400
    if request.form.get("website"):
        return jsonify({"ok": True})
    answers, _errors = mod.parse_answers(request.form, lenient=True)
    name_key, phone_key = REQUIRED_KEYS[kind]
    if not answers.get(name_key) or normalize_indian_mobile(answers.get(phone_key))[1]:
        return jsonify({"ok": False, "why": "name and mobile first"})
    token = request.form.get("draft") or ""
    opp = PIL.resolve(db, token) if token else None
    try:
        if opp and opp["kind"] == ("seller" if kind == "pilot" else "buyer"):
            mod.save_partial(db, opp, answers)
        else:
            if F.public_rate_limited(db, _ip_hash()):
                return jsonify({"ok": False}), 429
            token = PIL.issue_link(db, mod.submit_public(db, answers, consent=bool(request.form.get("consent_contact")),
                                                         final=False))
            F.record_public_hit(db, _ip_hash(), meta["key"], "started")
    except ValidationError:
        return jsonify({"ok": False})
    return jsonify({"ok": True, "draft": token})


@bp.route("/geo/near")
def geo_near():
    """'Use my location': the nearest known area to the phone's position (nothing is stored)."""
    from ..domain import geo
    try:
        lat, lng = float(request.args.get("lat", "")), float(request.args.get("lng", ""))
    except ValueError:
        return jsonify({"ok": False}), 400
    area, city = geo.nearest_area(lat, lng)
    label = f"{area}, {city}" if area and city and city.lower() != area.lower() else (area or "")
    return jsonify({"ok": bool(area), "area": area, "city": city, "label": label})


# -- Academy and Recruitment (job) forms: the same flow as the Pilot / Investor forms, for the Others inquiries -------
INQ_PATHS = {"academy": "academy", "job": "job", "recruitment": "job"}


def _inq_signer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="inquiry-draft")


def _inq_kind():
    k = INQ_PATHS.get(request.path.strip("/").split("/")[1])
    if not k:
        abort(404)
    return k


def _inq_draft_id(kind):
    """The inquiry this browser has been saving while typing (a signed id - nobody can point at another record)."""
    try:
        d = _inq_signer().loads(request.form.get("draft", ""), max_age=7 * 86400)
        return d["i"] if d.get("k") == kind else None
    except (BadData, TypeError, KeyError):
        return None


def _inq_page(kind, answers, errors, status=200):
    from ..domain import geo
    from ..domain import inquiries as INQ
    meta = INQ.PUBLIC_META[kind]
    return _page("public/open_form.html", status, meta=meta, kind=request.path.strip("/").split("/")[1],
                 Q={"SECTIONS": INQ.public_sections(kind)}, answers=answers, errors=errors,
                 form_token=_signer().dumps(meta["key"]), req_keys=("full_name", "phone"),
                 draft=request.form.get("draft", ""), area_names=geo.known_area_names())


@bp.route("/academy", methods=["GET", "POST"])
@bp.route("/job", methods=["GET", "POST"])
@bp.route("/recruitment", methods=["GET", "POST"])
def inquiry_form():
    """Academy (course enquiry) and Recruitment (job application) forms anyone can fill: the answers become an
    Others inquiry - the same person twice is never a second record - and the team gets it in turn, with an alert."""
    from ..domain import inquiries as INQ
    from ..domain.common import normalize_indian_mobile
    kind = _inq_kind()
    meta = INQ.PUBLIC_META[kind]
    db = get_db()
    if request.method == "GET":
        return _inq_page(kind, {}, {})
    ip = _ip_hash()
    answers = INQ.parse_public(kind, request.form)
    try:
        if _signer().loads(request.form.get("form_token", ""), max_age=FORM_TOKEN_MAX_AGE) != meta["key"]:
            raise BadData("wrong form")
    except BadData:          # open too long: every answer comes back, nothing is lost
        F.record_public_hit(db, ip, meta["key"], "bad_token")
        return _inq_page(kind, answers, {"_": "The page was open for a long time. Your answers are kept — please "
                                              "press Submit once more."})
    if request.form.get("website"):
        F.record_public_hit(db, ip, meta["key"], "honeypot")
        return redirect(url_for("public.open_thanks", kind=kind))
    if F.public_rate_limited(db, ip):
        F.record_public_hit(db, ip, meta["key"], "rate_limited")
        return _page("public/message.html", 429, title="Too many submissions",
                     message="We have already received several forms from this connection. Please try again "
                             "later or call us.")
    errors = {}
    if not answers.get("full_name"):
        errors["full_name"] = "Please tell us your name."
    if not answers.get("phone"):
        errors["phone"] = "Please give your mobile number so we can reach you."
    elif normalize_indian_mobile(answers["phone"])[1]:
        errors["phone"] = normalize_indian_mobile(answers["phone"])[1]
    if not request.form.get("consent_contact"):
        errors["consent_contact"] = "Please tick this box so we can contact you about your answers."
    if errors:
        return _inq_page(kind, answers, errors)
    try:
        INQ.submit_public(db, kind, answers, final=True, iid=_inq_draft_id(kind))
    except ValidationError as e:
        return _inq_page(kind, answers, {**e.errors, "_": "Please check: " + " ".join(map(str, e.errors.values()))})
    try:
        _to_module(db, kind, answers)
    except Exception:  # noqa: BLE001 — the form is saved as an inquiry either way
        current_app.logger.exception("online form → Academy / Staff failed")
    F.record_public_hit(db, ip, meta["key"], "submitted")
    return redirect(url_for("public.open_thanks", kind=kind))


def _to_module(db, kind: str, a: dict) -> None:
    """The online form also lands in its own module: a Staff candidate (job) or an Academy learner (course), with the
    first call on the right person's list and an alert. The same mobile never makes a second record."""
    from ..domain import tasks as T

    def txt(k):
        v = a.get(k)
        return ", ".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v or "").strip()
    if kind == "job":
        from ..domain import staff as ST
        data = {"full_name": txt("full_name"), "phone": txt("phone"), "gender": txt("gender"), "age": txt("age"),
                "languages": txt("languages"), "role_text": txt("roles"), "experience_years": txt("experience"),
                "current_salary": txt("current_salary"), "expected_salary": txt("expected_salary"),
                "notice": txt("join_when"), "preferred_city": txt("work_areas"), "relocate": txt("relocate"),
                "stay_needed": txt("stay_needed"), "salon_history": txt("current_salon"),
                "salon_type": txt("salon_type"), "current_location": txt("locality") or txt("city"),
                "source_detail": "Online job form"}
        with db:
            ex = ST.find_by_phone(db, ST.normalize_indian_mobile(data["phone"])[0])
            if ex:
                upd = {k: v for k, v in ST.clean(data).items() if v not in (None, "") and ex.get(k) in (None, "")}
                if upd:
                    db.update("staff_candidates", ex["id"], upd)
                T.add_activity(db, None, ST.ENTITY, ex["id"], "system", "Filled the online job form again")
                return
            who = ST.pick_recruiter(db)
            cid, _ = ST.create_candidate(db, None, {**data, "recruiter_id": who,
                                                    "next_follow_up_at": T.first_contact_due(30)}, source="online_form")
            if who:
                T.notify(db, who, "hot_lead", f"New job application online — {data['full_name']}",
                         f"/staff/candidates/{cid}")
    elif kind == "academy":
        from ..domain import academy as AC
        data = {"full_name": txt("full_name"), "phone": txt("phone"), "age": txt("age"), "education": txt("education"),
                "profile": txt("occupation"), "course_text": txt("courses"), "batch_text": txt("batch") or
                txt("join_when"), "city": txt("locality") or txt("city"),
                "decision_maker": {"self": "self", "parents": "parents", "spouse": "spouse"}.get(
                    txt("decision_by").lower().split()[0] if txt("decision_by") else "", None),
                "source_detail": "Online course form"}
        with db:
            if AC.find_by_phone(db, AC.normalize_indian_mobile(data["phone"])[0]):
                return
            who = AC.pick_counsellor(db)
            lid, _ = AC.create_lead(db, None, {**data, "counsellor_id": who, "temperature": "hot",
                                               "next_follow_up_at": T.first_contact_due(15)}, source="online_form")
            if who:
                T.notify(db, who, "hot_lead", f"New course enquiry online — {data['full_name']}",
                         f"/academy/leads/{lid}")


@bp.route("/academy/save", methods=["POST"])
@bp.route("/job/save", methods=["POST"])
@bp.route("/recruitment/save", methods=["POST"])
def inquiry_save():
    """Saved while they type (once a name and a valid mobile are there), so nothing is lost if they stop half-way."""
    from ..domain import inquiries as INQ
    from ..domain.common import normalize_indian_mobile
    kind = _inq_kind()
    meta = INQ.PUBLIC_META[kind]
    db = get_db()
    try:
        if _signer().loads(request.form.get("form_token", ""), max_age=FORM_TOKEN_MAX_AGE) != meta["key"]:
            raise BadData("wrong form")
    except BadData:
        return jsonify({"ok": False}), 400
    if request.form.get("website"):
        return jsonify({"ok": True})
    answers = INQ.parse_public(kind, request.form)
    if not answers.get("full_name") or normalize_indian_mobile(answers.get("phone"))[1]:
        return jsonify({"ok": False, "why": "name and mobile first"})
    iid = _inq_draft_id(kind)
    if not iid and F.public_rate_limited(db, _ip_hash()):
        return jsonify({"ok": False}), 429
    try:
        iid2 = INQ.submit_public(db, kind, answers, final=False, iid=iid)
    except ValidationError:
        return jsonify({"ok": False})
    if not iid:
        F.record_public_hit(db, _ip_hash(), meta["key"], "started")
    return jsonify({"ok": True, "draft": _inq_signer().dumps({"k": kind, "i": iid2})})


@bp.route("/<kind>/done")
def open_thanks(kind):
    kind = INQ_PATHS.get(kind, kind)
    if kind in ("academy", "job"):
        return _page("public/message.html", title="Thank you",
                     message=("Thank you! We have received your answers. A course counsellor from Salon Shastra will "
                              "call you soon with the right course options." if kind == "academy" else
                              "Thank you! We have received your details. The Salon Shastra HR team will call you about "
                              "suitable salon jobs."))
    if kind not in OPEN_FORMS:
        abort(404)
    msg = ("Thank you! We have received your answers. Our team is preparing your free SWOT report and will send it "
           "to you on WhatsApp soon." if kind == "pilot" else
           "Thank you! We have received your answers. A member of the Salon Shastra team will call you to set up a "
           "short call with our founder, Vikas Rachakonda.")
    return _page("public/message.html", title="Thank you", message=msg)


@bp.route("/<kind>", methods=["GET", "POST"])
def quick(kind):
    form_key = {"seller": "seller_quick", "buyer": "buyer_quick"}.get(kind)
    if not form_key:
        abort(404)
    t = FT.build(form_key)
    db = get_db()
    errors, answers, contact = {}, {}, {}
    if request.method == "POST":
        ip = _ip_hash()
        try:
            if _signer().loads(request.form.get("form_token", ""), max_age=FORM_TOKEN_MAX_AGE) != form_key:
                raise BadData("wrong form")
        except BadData:
            F.record_public_hit(db, ip, form_key, "bad_token")
            return _page("public/message.html", 400, title="Please try again",
                         message="This form expired or was not loaded correctly. Please reload the page and resubmit.")
        if request.form.get("website"):  # honeypot: humans never see this field
            F.record_public_hit(db, ip, form_key, "honeypot")
            return redirect(url_for("public.thanks", kind=kind))
        if F.public_rate_limited(db, ip):
            F.record_public_hit(db, ip, form_key, "rate_limited")
            return _page("public/message.html", 429, title="Too many submissions",
                         message="We have already received several forms from this connection. Please try again "
                                 "later or call us.")
        try:
            opp_id = F.submit_public(db, form_key, request.form, ip, request.headers.get("User-Agent"))
            _remember_lang(db, db.scalar("SELECT MAX(id) FROM form_submissions WHERE opportunity_id = ? AND "
                                         "invitation_id IS NULL", (opp_id,)))
            return redirect(url_for("public.thanks", kind=kind))
        except ValidationError as e:
            errors = e.errors
            answers, _e, _i = F.collect_answers(t, request.form)
            contact = {k: request.form.get(k, "") for k in t["contact"]}
    return _page("public/form.html", t=t, kind=t["kind"], answers=answers, contact=contact, errors=errors,
                 form_token=_signer().dumps(form_key), personal=False, inv=None, docs=[], purposes={})


@bp.route("/<kind>/thanks")
def thanks(kind):
    if kind not in ("seller", "buyer"):
        abort(404)
    return _page("public/message.html", title="Thank you",
                 message="We have received your details. A member of the Salon Shastra team will call you. "
                         "Nothing is shared with anyone outside Salon Shastra without your permission.")


@bp.route("/i/<token>", methods=["GET", "POST"])
def personal(token):
    db = get_db()
    inv = F.resolve(db, token)
    if not inv:
        return _page("public/message.html", 404, title="Link not recognised",
                     message="This link is not valid. Please check you copied the whole link, or ask your Salon "
                             "Shastra contact for a new one.")
    if inv["status"] not in F.OPEN_STATES:
        msg = {"submitted": "Thank you — we have received your answers and our team is reviewing them.",
               "accepted": "Thank you — your answers have been reviewed.",
               "more_info_required": "Thank you. Our team will contact you about a few more details.",
               "expired": "This link has expired. Please ask your Salon Shastra contact for a new one.",
               "revoked": "This link has been replaced by a newer one. Please open the latest link Salon Shastra sent "
                          "you on WhatsApp — your answers so far are kept there. If you can't find it, ask your "
                          "Salon Shastra contact to send it again."}
        return _page("public/message.html", 410 if inv["status"] in ("expired", "revoked") else 200,
                     title="Form closed" if inv["status"] in ("expired", "revoked") else "Thank you",
                     message=msg.get(inv["status"], "This link is no longer active."))
    t = F.template_for(inv)
    errors, saved = {}, False
    if request.method == "POST":
        final = request.form.get("action") == "submit"
        try:
            res = F.save_response(db, inv, request.form, _uploads(), _ip_hash(), request.headers.get("User-Agent"),
                                  final)
            _remember_lang(db, (res or {}).get("submission_id"))
            if final:
                return _page("public/message.html", title="Thank you",
                             message="We have received your answers. Our team will review them and get back to you. "
                                     "Nothing is shared with buyers or sellers without your permission.")
            errors = res.get("errors") or {}       # the good answers are saved; the wrong ones are pointed out
            saved = not errors
            inv = F.resolve(db, token)
        except ValidationError as e:
            errors = e.errors
    else:
        F.mark_opened(db, inv)
    draft = F.draft_for(db, inv)
    answers = json.loads(draft["answers"]) if draft else F.prefill(db, inv)
    if errors and request.method == "POST":
        answers, _e, _i = F.collect_answers(t, request.form)
        for k in errors:                               # show exactly what they typed, so they can correct it
            raw = (request.form.get(k) or "").strip()
            if raw:
                answers[k] = {"value": raw, "state": "value"}
    share_on = bool(request.form.get("consent_share_criteria")) if request.method == "POST" else F.share_ticked(draft)
    docs = db.all("SELECT doc_type, original_name, created_at FROM documents WHERE invitation_id = ? ORDER BY id",
                  (inv["id"],))
    opp = F.load_opportunity(db, inv["opportunity_id"])
    return _page("public/form.html", t=t, kind=t["kind"], answers=answers, contact={}, errors=errors,
                 personal=True, inv=inv, saved=saved, docs=docs, first_name=opp["contact_name"].split()[0],
                 purposes=FT.PURPOSES if inv["template_key"] == "targeted" else {}, share_on=share_on,
                 autosave_url=url_for("public.personal_save", token=token))


@bp.route("/i/<token>/save", methods=["POST"])
def personal_save(token):
    """The page saves itself while they type (each step, every few seconds, and when they leave the page)."""
    db = get_db()
    inv = F.resolve(db, token)
    if not inv:
        return jsonify({"ok": False, "why": "not recognised"}), 404
    if inv["status"] not in F.OPEN_STATES:
        return jsonify({"ok": False, "why": inv["status"]}), 410
    try:
        res = F.autosave(db, inv, request.form, _ip_hash(), request.headers.get("User-Agent"))
    except ValidationError:
        return jsonify({"ok": False}), 400
    _remember_lang(db, res.get("submission_id"))
    return jsonify({"ok": True, "skipped": sorted(res.get("errors") or {})})
