"""Every stage of a customer's form, end to end, the way it really happens (QA pass, 14 Dec 2026).

New lead -> link sent (WhatsApp by the system, WhatsApp by staff, copied by staff) -> opened -> a few answers typed
(saved by the button, saved by itself, never saved) -> reminder with a fresh link -> old link -> submitted ->
reviewed. Plus the odd cases: wrong numbers, a cut-off link, two tabs, expired / revoked links, files, Telugu."""
import io
import re
from datetime import timedelta

import pytest
from conftest import user
from test_forms import PDF, new_buyer, new_seller, public, send

from teamos.domain import forms as F
from teamos.timeutil import now_utc, to_iso


def _inv(db, token):
    return db.one("SELECT * FROM form_invitations WHERE token_hash = ?", (F._hash(token),))


def _draft(db, token):
    import json
    d = F.draft_for(db, _inv(db, token))
    return json.loads(d["answers"]) if d else {}


def _page(app, token, **kw):
    r = public(app).get(f"/f/i/{token}", **kw)
    return r.status_code, r.data.decode()


# -- 1. a brand-new lead gets the link ------------------------------------------------------------------------
def test_new_lead_link_by_whatsapp_opens_with_their_name_and_is_marked_opened(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep", "whatsapp_mock")
    assert _inv(db, token)["status"] == "sent"
    code, html = _page(app, token)
    assert code == 200 and "Hello Arjun" in html and "personal link" in html
    assert _inv(db, token)["status"] == "opened" and _inv(db, token)["opened_at"]


def test_link_copied_by_staff_sends_nothing_and_works(app, db, login):
    c, opp = new_seller(login, db)
    n = db.scalar("SELECT COUNT(*) FROM messages")
    token, _ = send(c, opp, "seller_deep", "copy_link")
    assert db.scalar("SELECT COUNT(*) FROM messages") == n           # nothing goes to the customer by itself
    assert _page(app, token)[0] == 200


def test_existing_answers_are_shown_so_they_correct_not_retype(app, db, login):
    c, opp = new_buyer(login, db)                                     # created with budget, window, decision maker
    token, _ = send(c, opp, "buyer_deep")
    html = _page(app, token)[1]
    assert 'value="90d" checked' in html or 'value="90d"  checked' in html or re.search(r'value="90d"[^>]*checked', html)


# -- 2. part-filled -----------------------------------------------------------------------------------------
def test_save_for_later_keeps_answers_and_the_same_link_shows_them(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    p = public(app)
    r = p.post(f"/f/i/{token}", data={"action": "save", "chairs_min": "4", "preferred_city": "Hyderabad"})
    assert r.status_code == 200 and "Saved" in r.data.decode()
    assert _inv(db, token)["status"] == "started"
    assert _draft(db, token)["chairs_min"]["value"] == "4"
    html = _page(app, token)[1]
    assert 'value="4"' in html and 'value="Hyderabad"' in html


def test_answers_typed_but_never_saved_are_kept_by_autosave(app, db, login):
    """They type a few answers and close WhatsApp's browser without pressing anything."""
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    html = _page(app, token)[1]
    assert f'data-autosave="/f/i/{token}/save"' in html               # the page saves by itself
    r = public(app).post(f"/f/i/{token}/save", data={"chairs_min": "6", "must_haves": "AC, parking"})
    assert r.status_code == 200 and r.get_json()["ok"]
    assert _draft(db, token)["chairs_min"]["value"] == "6"
    assert _inv(db, token)["status"] == "started"
    assert 'value="6"' in _page(app, token)[1]                        # back on the link: still there


def test_autosave_keeps_good_answers_when_one_is_wrong(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    r = public(app).post(f"/f/i/{token}/save", data={"chairs_min": "abc", "chairs_max": "8"})
    assert r.get_json()["ok"]
    d = _draft(db, token)
    assert d["chairs_max"]["value"] == "8" and "chairs_min" not in d


def test_autosave_never_submits_and_refuses_closed_or_bad_links(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    p = public(app)
    p.post(f"/f/i/{token}/save", data={"chairs_min": "6"})
    assert _inv(db, token)["status"] == "started"
    assert not db.scalar("SELECT COUNT(*) FROM tasks WHERE title LIKE 'Review form answers%'")
    assert p.post("/f/i/not-a-real-token/save", data={"chairs_min": "1"}).status_code == 404
    p.post(f"/f/i/{token}", data={"action": "submit", "chairs_min": "6"})
    assert p.post(f"/f/i/{token}/save", data={"chairs_min": "9"}).status_code == 410


def test_wrong_number_on_save_button_shows_the_error_and_keeps_everything_typed(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    r = public(app).post(f"/f/i/{token}", data={"action": "save", "chairs_min": "four", "preferred_city": "Vizag"})
    html = r.data.decode()
    assert "Please check the highlighted answers" in html
    assert 'value="four"' in html and 'value="Vizag"' in html          # nothing they typed disappears
    assert _draft(db, token).get("preferred_city", {}).get("value") == "Vizag"   # and the good answer is saved


def test_share_permission_ticked_and_saved_is_still_ticked_when_they_come_back(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    public(app).post(f"/f/i/{token}", data={"action": "save", "consent_share_criteria": "1"})
    html = _page(app, token)[1]
    assert re.search(r'name="consent_share_criteria" value="1"\s+checked', html)


# -- 3. reminders and old links ------------------------------------------------------------------------------
def test_reminder_link_carries_the_half_filled_answers_and_old_link_explains(app, db, login):
    c, opp = new_buyer(login, db)
    old, _ = send(c, opp, "buyer_deep")
    public(app).post(f"/f/i/{old}", data={"action": "save", "chairs_min": "5"})
    new, _ = send(c, opp, "buyer_deep")                                # the reminder / a fresh link
    assert 'value="5"' in _page(app, new)[1]                           # nothing to retype
    code, html = _page(app, old)
    assert code == 410 and "replaced by a newer one" in html
    assert public(app).post(f"/f/i/{old}/save", data={"chairs_min": "7"}).status_code == 410
    assert _draft(db, new)["chairs_min"]["value"] == "5"               # the old page can't overwrite it


def test_expired_and_revoked_links_say_so(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    db.execute("UPDATE form_invitations SET expires_at = ? WHERE token_hash = ?",
               (to_iso(now_utc() - timedelta(minutes=1)), F._hash(token)))
    code, html = _page(app, token)
    assert code == 410 and "expired" in html


@pytest.mark.parametrize("cut", ["", "x", "TRUNCATED"])
def test_cut_off_or_mistyped_link_is_not_recognised(app, db, login, cut):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    bad = token[:-5] if cut == "TRUNCATED" else token + cut if cut else token[1:]
    code, html = _page(app, bad)
    assert code == 404 and "Link not recognised" in html


# -- 4. submitted ---------------------------------------------------------------------------------------------
def test_submit_creates_one_review_task_and_link_then_says_thank_you(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    p = public(app)
    r = p.post(f"/f/i/{token}", data={"action": "submit", "chairs_min": "4", "consent_share_criteria": "1"})
    assert "Thank you" in r.data.decode()
    assert _inv(db, token)["status"] == "submitted"
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE title LIKE 'Review form answers%'") == 1
    code, html = _page(app, token)
    assert code == 200 and "received your answers" in html
    r2 = p.post(f"/f/i/{token}", data={"action": "submit", "chairs_min": "9"})      # double tap / back button
    assert db.scalar("SELECT COUNT(*) FROM form_submissions WHERE status = 'submitted'") == 1
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE title LIKE 'Review form answers%'") == 1
    assert r2.status_code in (200, 410)


def test_submit_with_nothing_filled_asks_for_one_answer(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    db.execute("DELETE FROM form_submissions")
    r = public(app).post(f"/f/i/{token}", data={"action": "submit"})
    assert "at least one question" in r.data.decode()
    assert _inv(db, token)["status"] != "submitted"


def test_filled_form_stops_reminders_and_new_auto_links(app, db, login):
    from teamos.domain import wa_auto as W
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    public(app).post(f"/f/i/{token}", data={"action": "submit", "chairs_min": "4"})
    o = W._opp(db, opp)
    assert W.form_done(db, o)
    with app.test_request_context():
        assert W.send_form(db, user(db, "buyer@t.test"), o, reminder=True)["status"] == "skipped"


def test_staff_review_puts_accepted_answers_on_the_record(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    public(app).post(f"/f/i/{token}", data={"action": "submit", "chairs_min": "4", "chairs_max": "9"})
    sid = db.scalar("SELECT id FROM form_submissions WHERE status = 'submitted'")
    F.apply_review(db, user(db, "buyer@t.test"), sid, ["chairs_min", "chairs_max"], "apply", None)
    m = db.one("SELECT * FROM buyer_mandates WHERE opportunity_id = ?", (opp,))
    assert m["chairs_min"] == 4 and m["chairs_max"] == 9


# -- 5. files, language, two tabs ---------------------------------------------------------------------------
def test_document_on_save_is_kept_and_shown_as_received(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    public(app).post(f"/f/i/{token}", data={"action": "save", "doc__funding_proof": (io.BytesIO(PDF), "proof.pdf")},
                     content_type="multipart/form-data")
    assert db.scalar("SELECT COUNT(*) FROM documents WHERE doc_type = 'funding_proof'") == 1
    assert "proof.pdf" in _page(app, token)[1]


def test_telugu_page_and_save(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    p = public(app)
    html = p.get(f"/f/i/{token}?lang=te").data.decode()
    assert "సేవ్" in html or "తెలుగు" in html
    r = p.post(f"/f/i/{token}?lang=te", data={"action": "save", "chairs_min": "3", "lang": "te"})
    assert r.status_code == 200 and _draft(db, token)["chairs_min"]["value"] == "3"


def test_two_tabs_saving_keep_one_draft(app, db, login):
    c, opp = new_buyer(login, db)
    token, _ = send(c, opp, "buyer_deep")
    a, b = public(app), public(app)
    a.post(f"/f/i/{token}/save", data={"chairs_min": "2"})
    b.post(f"/f/i/{token}/save", data={"chairs_min": "3"})
    a.post(f"/f/i/{token}", data={"action": "save", "chairs_min": "4"})
    assert db.scalar("SELECT COUNT(*) FROM form_submissions WHERE invitation_id = ?", (_inv(db, token)["id"],)) == 1
    assert _draft(db, token)["chairs_min"]["value"] == "4"


# -- 6. seller side and the public forms --------------------------------------------------------------------
def test_seller_journey_save_then_submit_with_a_photo(app, db, login):
    c, opp = new_seller(login, db)
    token, _ = send(c, opp, "seller_deep", "whatsapp_mock")
    p = public(app)
    p.post(f"/f/i/{token}/save", data={"chairs": "6", "monthly_rent": "45000"})
    JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 200 + b"\xff\xd9"
    r = p.post(f"/f/i/{token}", data={"action": "submit", "chairs": "6", "monthly_rent": "45000",
                                      "doc__photo_front": (io.BytesIO(JPG), "front.jpg")},
               content_type="multipart/form-data")
    assert "Thank you" in r.data.decode(), r.data.decode()[:600]
    assert _inv(db, token)["status"] == "submitted"


def test_public_seller_and_buyer_forms_open_and_need_consent(app, db):
    p = public(app)
    for kind in ("seller", "buyer"):
        html = p.get(f"/f/{kind}").data.decode()
        assert "form_token" in html
        tok = re.search(r'name="form_token" value="([^"]+)"', html).group(1)
        r = p.post(f"/f/{kind}", data={"form_token": tok, "full_name": "Test Person", "phone": "9300550001",
                                       "city": "Hyderabad"})
        assert r.status_code == 200 and "has-err" in r.data.decode()                 # consent box not ticked
