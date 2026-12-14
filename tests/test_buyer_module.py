"""Buyers & investors module, as the team uses it (QA pass, 14 Dec 2026)."""
from test_forms import new_buyer

from teamos.domain import inbox as I


def test_buyer_journey_new_call_requirements_stage(app, db, login):
    c, opp = new_buyer(login, db, phone="93006 62001")
    page = c.get(f"/buyers/{opp}").data.decode()
    assert "Arjun Investor" in page and "Log a call" in page
    r = c.post(f"/buyers/{opp}/call", {"outcome": "connected", "note": "Wants Kondapur or Gachibowli",
                                       "next_title": "Send models", "next_due": "2030-01-01T11:00"})
    assert r.status_code == 302
    assert db.scalar("SELECT stage FROM opportunities WHERE id = ?", (opp,)) == "connected"
    assert db.scalar("SELECT last_contact_at FROM opportunities WHERE id = ?", (opp,))
    c.post(f"/buyers/{opp}/locality", {"action": "add", "kind": "preferred", "city": "Hyderabad", "locality": "Gachibowli"})
    assert "Gachibowli" in c.get(f"/buyers/{opp}").data.decode()
    lid = db.scalar("SELECT id FROM buyer_localities WHERE locality = 'Gachibowli'")
    c.post(f"/buyers/{opp}/locality", {"action": "remove", "locality_id": lid})
    assert not db.scalar("SELECT COUNT(*) FROM buyer_localities WHERE locality = 'Gachibowli'")
    assert c.get("/buyers/").status_code == 200 and c.get("/buyers/board").status_code == 200
    assert "Arjun" in c.get("/buyers/?q=93006").data.decode()                       # search by mobile


def test_models_are_not_sent_to_someone_who_replied_stop(app, db, login):
    c, opp = new_buyer(login, db, phone="93006 62002")
    cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (opp,))
    I.opt_out(db, cid, I.conversation_for(db, "+919300662002", cid), "mock")
    r = c.post(f"/buyers/{opp}/send-models")
    assert "wa.me" not in (r.headers.get("Location") or "")
    assert "replied STOP" in c.get(f"/buyers/{opp}").data.decode()


def test_refreshing_send_models_never_sends_twice(app, db, login):
    c, opp = new_buyer(login, db, phone="93006 62003")
    r = c.get(f"/buyers/{opp}/send-models")
    assert r.status_code == 302 and "wa.me" not in r.headers["Location"]
