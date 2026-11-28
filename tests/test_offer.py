"""Franchise & Partnership Models for investors: one click on a Buyers & investors record opens WhatsApp with a
personal message and the investor's own link; opening it is noted and the owner told; never on salon owners."""
import re
from urllib.parse import unquote

from conftest import user

from teamos.domain import buyers as B
from teamos.domain import offer as OF
from teamos.domain import sellers as S


def _investor(db, phone="9300220001"):
    admin = user(db, "admin@t.test")
    return B.create_lead(db, admin, {"full_name": "Ravi Kumar", "phone": phone, "city": "Hyderabad",
                                     "source": "meta_lead", "consent_contact": "1",
                                     "owner_id": str(user(db, "buyer@t.test")["id"])})["opportunity_id"]


def test_one_click_send_from_an_investor_record(db, login):
    bid = _investor(db)
    c = login("buyer@t.test")
    page = c.get(f"/buyers/{bid}").data.decode()
    assert "Franchise &amp; Partnership Models" in page and f'action="/buyers/{bid}/send-models"' in page
    assert f'action="/buyers/{bid}/send-models"' in c.get("/buyers/").data.decode()          # 📊 in the list too
    r = c.post(f"/buyers/{bid}/send-models", {})
    loc = unquote(r.headers["Location"])
    assert r.status_code == 302 and loc.startswith("https://wa.me/919300220001?text=Hello Ravi, this is Harika")
    assert "Model A - Your Salon, Powered by Salon Shastra" in loc and re.search(r"/m/[\w.-]+", loc)
    assert db.scalar("SELECT COUNT(*) FROM activities WHERE entity_id = ? AND body = ?", (bid, OF.SENT)) == 1
    c.post(f"/buyers/{bid}/send-models", {})
    t = db.all("SELECT * FROM tasks WHERE entity_id = ? AND title = ? AND status = 'open'", (bid, OF.FOLLOW_UP))
    assert len(t) == 1 and t[0]["due_at"]                                                 # one follow-up, with a time
    assert "Sent" in c.get(f"/buyers/{bid}").data.decode().split('id="models"', 1)[1][:2000]


def test_never_on_salon_owners(db, login):
    admin = user(db, "admin@t.test")
    sid = S.create_lead(db, admin, {"full_name": "Lakshmi", "phone": "9300220002", "salon_name": "Glow",
                                    "city": "Hyderabad", "locality": "Kondapur", "source": "manual_call",
                                    "consent_contact": "1", "owner_id": str(admin["id"])})["opportunity_id"]
    c = login("seller@t.test")
    assert "send-models" not in c.get(f"/sellers/{sid}").data.decode()
    assert c.post(f"/buyers/{sid}/send-models", {}).status_code == 404


def test_opening_the_link_is_noted_and_the_owner_told_once(app, db, login):
    bid = _investor(db, "9300220003")
    c = login("buyer@t.test")
    loc = unquote(c.post(f"/buyers/{bid}/send-models", {}).headers["Location"])
    path = re.search(r"https?://[^/]+(/m/[\w.-]+)", loc).group(1)
    anon = app.test_client()
    r = anon.get(path)
    assert r.status_code == 200 and r.mimetype == "application/pdf" and r.data[:4] == b"%PDF"
    anon.get(path)                                                                       # again within the hour
    assert db.scalar("SELECT COUNT(*) FROM activities WHERE entity_id = ? AND body = ?", (bid, OF.OPENED)) == 1
    harika = user(db, "buyer@t.test")["id"]
    assert db.scalar("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND title LIKE '%just opened the Franchise%'",
                     (harika,)) == 1
    assert "opened" in c.get(f"/buyers/{bid}").data.decode().split('id="models"', 1)[1][:2000]
    bad = anon.get("/m/not-a-real-token")
    assert bad.status_code == 200 and bad.mimetype == "application/pdf"                  # deck always shown
    assert anon.get("/franchise-models").status_code == 302


def test_offered_right_after_an_investor_call_and_safe_to_reopen(db, login):
    bid = _investor(db, "9300220004")
    c = login("buyer@t.test")
    after = c.get(f"/buyers/{bid}?after_call=connected").data.decode()
    assert "quick-deck" in after and "📤 Send the models" in after
    r = c.get(f"/buyers/{bid}/send-models")                       # refreshed / opened directly
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/buyers/{bid}#models")
    assert db.scalar("SELECT COUNT(*) FROM activities WHERE entity_id = ? AND body = ?", (bid, OF.SENT)) == 0
    assert "📊 Models" in c.get("/buyers/").data.decode()
    admin = user(db, "admin@t.test")
    sid = S.create_lead(db, admin, {"full_name": "Lakshmi", "phone": "9300220005", "salon_name": "Glow",
                                    "city": "Hyderabad", "locality": "Kondapur", "source": "manual_call",
                                    "consent_contact": "1", "owner_id": str(admin["id"])})["opportunity_id"]
    assert "quick-deck" not in login("seller@t.test").get(f"/sellers/{sid}?after_call=connected").data.decode()
