"""Salon Owners module, as the team and the owners really use it (QA pass, 14 Dec 2026)."""
import re

from conftest import user
from test_open_forms import _token

from teamos.domain import forms as F
from teamos.domain import inbox as I


def _consent(db, opp_id):
    cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (opp_id,))
    return I.check_send(db, None, cid, "service")[0]


def test_owner_who_submits_the_health_check_form_can_be_messaged(app, db, login):
    """The page saves itself before the "you may contact me" tick (at the end) is reached; Submit needs the tick.
    Until 14 Dec the record kept the early "no" — every website owner looked as if they had refused contact."""
    pub = app.test_client()
    tok = _token(pub.get("/f/pilot").data.decode())
    j = pub.post("/f/pilot/save", data={"form_token": tok, "owner_name": "Kavya Reddy", "contact_number": "9300660001",
                                        "salon_name": "Glow Studio", "location": "Kondapur"}).get_json()
    opp = db.scalar("SELECT id FROM opportunities")
    assert "no consent to be contacted" in _consent(db, opp)          # half-way: not given yet
    r = pub.post("/f/pilot", data={"form_token": tok, "draft": j["draft"], "owner_name": "Kavya Reddy",
                                   "contact_number": "9300660001", "location": "Kondapur", "consent_contact": "1"})
    assert r.status_code == 302
    assert _consent(db, opp) == []                                    # submitted with the tick: can be messaged
    c = login("seller@t.test")
    r = c.post(f"/forms/send/{opp}", {"template_key": "seller_deep", "channel": "whatsapp_mock"})
    assert r.status_code == 200 and "no recorded consent" not in r.data.decode()


def test_existing_owner_filling_the_form_again_gets_permission_recorded(app, db, login):
    from test_forms import new_seller
    c, opp = new_seller(login, db, consent_contact="", phone="93006 60002")
    assert "no consent to be contacted" in _consent(db, opp)
    pub = app.test_client()
    tok = _token(pub.get("/f/pilot").data.decode())
    pub.post("/f/pilot", data={"form_token": tok, "owner_name": "Same Owner", "contact_number": "9300660002",
                               "salon_name": "Same Salon", "location": "Kondapur", "consent_contact": "1"})
    assert db.scalar("SELECT COUNT(*) FROM opportunities WHERE kind = 'seller'") == 1   # same record, not a new one
    assert _consent(db, opp) == []


def test_investor_form_submit_records_permission_too(app, db):
    pub = app.test_client()
    tok = _token(pub.get("/f/investor").data.decode())
    page = pub.get("/f/investor").data.decode()
    name_key = "full_name" if 'name="full_name"' in page else "investor_name"
    phone_key = "phone" if 'name="phone"' in page else "contact_number"
    j = pub.post("/f/investor/save", data={"form_token": tok, name_key: "Ravi Investor", phone_key: "9300660003"}).get_json()
    assert j["ok"], j
    opp = db.scalar("SELECT id FROM opportunities WHERE kind = 'buyer'")
    pub.post("/f/investor", data={"form_token": tok, "draft": j["draft"], name_key: "Ravi Investor",
                                  phone_key: "9300660003", "consent_contact": "1"})
    assert _consent(db, opp) == []


def test_team_records_permission_on_the_call_then_the_form_can_go(app, db, login):
    """Imported owners (sheet without a consent column) start with "not given yet" — not a refusal."""
    from test_forms import new_seller
    c, opp = new_seller(login, db, consent_contact="", phone="93006 60004")
    page = c.get(f"/sellers/{opp}").data.decode()
    assert "Not given yet" in page and "Refused / withdrawn" not in page
    assert 'name="contact_ok"' in page
    r = c.post(f"/forms/send/{opp}", {"template_key": "seller_deep", "channel": "whatsapp_mock"}, follow_redirects=True)
    assert "tick" in r.data.decode()                                              # tells them how to fix it
    c.post(f"/sellers/{opp}/call", {"outcome": "connected", "note": "Agreed to share details", "contact_ok": "1",
                                    "next_title": "Call back", "next_due": "2030-01-01T11:00"}, follow_redirects=True)
    assert _consent(db, opp) == []
    page = c.get(f"/sellers/{opp}").data.decode()
    assert 'name="contact_ok"' not in page and "Granted" in page


def test_a_real_refusal_is_never_switched_back_on(app, db, login):
    from test_forms import new_seller
    c, opp = new_seller(login, db, phone="93006 60005")
    cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (opp,))
    conv = I.conversation_for(db, "+919300660005", cid)
    I.opt_out(db, cid, conv, "mock")                                                  # replied STOP
    assert not I.grant_contact(db, user(db, "seller@t.test"), cid, "verbal_on_call")
    assert "Refused / withdrawn" in c.get(f"/sellers/{opp}").data.decode()


def test_buyer_side_has_the_same_permission_tick(app, db, login):
    from test_forms import new_buyer
    c, opp = new_buyer(login, db, consent_contact="", phone="93006 60006")
    assert 'name="contact_ok"' in c.get(f"/buyers/{opp}").data.decode()
    c.post(f"/buyers/{opp}/call", {"outcome": "connected", "note": "ok", "contact_ok": "1",
                                   "next_title": "Call back", "next_due": "2030-01-01T11:00"})
    assert _consent(db, opp) == []


def test_a_refused_call_keeps_what_was_typed(app, db, login):
    """'Connected' on the only task with no next step is refused — the notes typed on the phone must come back."""
    from test_forms import new_seller, new_buyer
    for make, side in ((new_seller, "sellers"), (new_buyer, "buyers")):
        c, opp = make(login, db, phone="93006 6100" + ("7" if side == "sellers" else "8"))
        tid = db.scalar("SELECT id FROM tasks WHERE entity_id = ? AND status = 'open'", (opp,))
        r = c.post(f"/{side}/{opp}/call", {"outcome": "connected", "complete_task_id": tid,
                                          "note": "Owner wants 40 lakh, lease till 2029"}, follow_redirects=True)
        page = r.data.decode()
        assert "next action" in page and "Call logged" not in page
        assert "Owner wants 40 lakh, lease till 2029" in page                    # typed notes are back
        assert '<option value="connected" selected' in page
        assert "Owner wants 40 lakh" not in c.get(f"/{side}/{opp}").data.decode()  # only once


def test_call_still_saves_when_the_picked_task_was_closed_in_another_tab(app, db, login):
    from test_forms import new_seller
    c, opp = new_seller(login, db, phone="93006 61009")
    tid = db.scalar("SELECT id FROM tasks WHERE entity_id = ? AND status = 'open'", (opp,))
    db.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (tid,))
    c.post(f"/sellers/{opp}/call", {"outcome": "connected", "complete_task_id": tid, "note": "Spoke",
                                    "next_title": "Call back", "next_due": "2030-01-01T11:00"})
    assert db.scalar("SELECT COUNT(*) FROM activities WHERE kind = 'call' AND entity_id = ?", (opp,)) == 1
