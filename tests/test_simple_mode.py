"""Simple mode (docs/SIMPLE_MODE_DESIGN_2026-12-15.md): one list, one lead page, 5 statuses, Call/WhatsApp/Form."""
import re

import pytest

from teamos.domain import features as FT
from teamos.timeutil import now_iso


def _on(db, *names):
    with db:
        for n in names:
            db.execute("UPDATE automation_settings SET enabled = 1 WHERE key = ?", ("feature:" + n,))


def _mk_inquiry(db, phone="9300000101", name="Ravi Test", owner=None):
    from teamos.domain import lead_sort as LS
    return LS.make(db, phone, name, "Test form", owner_id=owner)


def _uid(db, email):
    return db.scalar("SELECT id FROM users WHERE email = ?", (email,))


def test_default_on_without_a_row(db):
    with db:
        db.execute("DELETE FROM automation_settings WHERE key LIKE 'feature:%'")
    assert FT.is_on(db, "simple_mode") and FT.is_on(db, "lead_buckets_tags") and FT.is_on(db, "inbox_workspace_v2")
    assert not FT.is_on(db, "nav_six_pillars")


def test_off_means_404_and_classic_home(app, db, login):
    c = login("admin@t.test")
    assert c.get("/my/").status_code == 404
    assert c.get("/").status_code == 200


def test_home_goes_to_my_leads_and_simple_menu(app, db, login):
    _on(db, "simple_mode", "lead_buckets_tags")
    c = login("seller@t.test")
    r = c.get("/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/my/")
    html = c.get("/my/").get_data(as_text=True)
    assert "My leads" in html and "Add lead" in html and "More" in html
    assert "To call today" in html


def test_add_lead_unsure_then_call_tag_note_status(app, db, login):
    _on(db, "simple_mode", "lead_buckets_tags")
    c = login("seller@t.test")
    r = c.post("/my/add", data={"name": "Kiran Fake", "phone": "9300000201", "who": "unsure"})
    assert r.status_code == 302
    m = re.search(r"/my/inquiry/(\d+)", r.headers["Location"])
    assert m, r.headers["Location"]
    rid = int(m.group(1))
    page = c.get(f"/my/inquiry/{rid}").get_data(as_text=True)
    assert "Kiran Fake" in page and "New" in page and "Who are they?" in page and "tel:+919300000201" in page
    # it shows on My leads, To call today
    assert "Kiran Fake" in c.get("/my/").get_data(as_text=True)
    # call: no answer → auto retry task
    r = c.post(f"/my/inquiry/{rid}/do", data={"a": "call", "outcome": "no_answer", "note": "rang twice"})
    assert r.status_code == 302
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'inquiry' AND entity_id = ? AND status = 'open'",
                     (rid,)) == 1
    # talked needs a next date
    c.post(f"/my/inquiry/{rid}/do", data={"a": "call", "outcome": "talked", "note": "x"})
    assert db.scalar("SELECT status FROM inquiries WHERE id = ?", (rid,)) == "new"
    c.post(f"/my/inquiry/{rid}/do", data={"a": "call", "outcome": "talked", "note": "wants details", "when": "tomorrow"})
    assert db.scalar("SELECT status FROM inquiries WHERE id = ?", (rid,)) == "contacted"
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'inquiry' AND entity_id = ? AND status = 'open'",
                     (rid,)) == 1
    # tag, note, interested
    c.post(f"/my/inquiry/{rid}/do", data={"a": "tag_add", "tag": "Seminar 14 Dec"})
    c.post(f"/my/inquiry/{rid}/do", data={"a": "note", "note": "Lives in Kukatpally"})
    c.post(f"/my/inquiry/{rid}/do", data={"a": "status", "status": "hot"})
    page = c.get(f"/my/inquiry/{rid}").get_data(as_text=True)
    assert "#Seminar 14 Dec" in page and "Lives in Kukatpally" in page and "Interested" in page
    assert db.scalar("SELECT temperature FROM inquiries WHERE id = ?", (rid,)) == "hot"
    tid = db.scalar("SELECT id FROM tags WHERE name = 'Seminar 14 Dec'")
    assert "Kiran Fake" in c.get(f"/my/?view=all&tag={tid}").get_data(as_text=True)
    assert "Seminar 14 Dec" in c.get("/my/groups").get_data(as_text=True)
    # sort → academy, then the simple page of the academy lead
    r = c.post(f"/my/inquiry/{rid}/do", data={"a": "sort", "to": "academy"})
    assert "/my/academy/" in r.headers["Location"], r.headers["Location"]
    aid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    assert "Kiran Fake" in c.get(f"/my/academy/{aid}").get_data(as_text=True)


@pytest.mark.parametrize("who,typ", [("seller", "seller"), ("buyer", "buyer"), ("academy", "academy"), ("job", "staff")])
def test_every_type_works_the_same(app, db, login, who, typ):
    _on(db, "simple_mode", "lead_buckets_tags")
    c = login("admin@t.test")
    phone = {"seller": "9300000301", "buyer": "9300000302", "academy": "9300000303", "job": "9300000304"}[who]
    r = c.post("/my/add", data={"name": f"Fake {who}", "phone": phone, "who": who})
    assert r.status_code == 302 and f"/my/{typ}/" in r.headers["Location"], r.headers["Location"]
    url = r.headers["Location"]
    rid = int(url.rstrip("/").split("/")[-1])
    page = c.get(url).get_data(as_text=True)
    assert f"Fake {who}" in page and "What happened on the call?" in page and "Send form" in page
    # call talked + next date
    if typ in ("seller", "buyer"):        # no consent yet → the call box asks for it
        cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (rid,))
        with db:
            db.execute("DELETE FROM contact_consents WHERE contact_id = ?", (cid,))
        assert "They said OK to WhatsApp" in c.get(url).get_data(as_text=True)
    r = c.post(f"{url}/do", data={"a": "call", "outcome": "talked", "note": "spoke", "when": "3d", "contact_ok": "1"},
               follow_redirects=True)
    assert r.status_code == 200
    if typ in ("seller", "buyer"):
        cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (rid,))
        assert db.scalar("SELECT COUNT(*) FROM contact_consents WHERE contact_id = ? AND purpose = 'service_contact' "
                         "AND granted = 1", (cid,)) == 1
        assert "They said OK to WhatsApp" not in c.get(url).get_data(as_text=True)
        # one open call-back: the next call closes the one that is due
        c.post(f"{url}/do", data={"a": "call", "outcome": "no_answer"})
        assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'opportunity' AND entity_id = ? AND "
                         "status = 'open' AND due_at <= datetime('now', '+1 day')", (rid,)) <= 1
    assert "spoke" in c.get(url).get_data(as_text=True)
    # form → wa.me with a link
    r = c.post(f"{url}/do", data={"a": "form"})
    assert r.status_code == 302 and r.headers["Location"].startswith("https://wa.me/91" + phone), r.headers["Location"]
    assert "http" in r.headers["Location"].split("text=", 1)[1]
    # interested, then not interested
    c.post(f"{url}/do", data={"a": "status", "status": "hot"})
    assert "🔥 Interested" in c.get(url).get_data(as_text=True)
    c.post(f"{url}/do", data={"a": "status", "status": "lost", "reason": "Too costly"})
    from teamos.domain import simple as SM
    with app.test_request_context():
        assert SM.load(db, typ, rid)["status"] == "lost"
    assert f"Fake {who}" in c.get("/my/?view=lost").get_data(as_text=True)


def test_assign_and_mine_only(app, db, login):
    _on(db, "simple_mode", "lead_buckets_tags")
    a = login("admin@t.test")
    r = a.post("/my/add", data={"name": "Asha Fake", "phone": "9300000401", "who": "unsure"})
    rid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    s = login("seller@t.test")
    assert "Asha Fake" not in s.get("/my/?view=all").get_data(as_text=True)
    a = login("admin@t.test")
    a.post("/my/assign", data={"pick": f"inquiry:{rid}", "owner_id": _uid(db, "seller@t.test")})
    assert db.scalar("SELECT owner_id FROM inquiries WHERE id = ?", (rid,)) == _uid(db, "seller@t.test")
    s = login("seller@t.test")
    assert "Asha Fake" in s.get("/my/?view=all").get_data(as_text=True)
    # the bulk "give to" bar is only on the admin's list (callers get a clean list)
    assert 'name="pick"' not in s.get("/my/?view=all").get_data(as_text=True)
    assert 'name="pick"' in login("admin@t.test").get("/my/?view=all").get_data(as_text=True)


def test_duplicate_mobile_opens_the_existing(app, db, login):
    _on(db, "simple_mode", "lead_buckets_tags")
    c = login("admin@t.test")
    c.post("/my/add", data={"name": "Dup One", "phone": "9300000501", "who": "seller"})
    r = c.post("/my/add", data={"name": "Dup Two", "phone": "9300000501", "who": "unsure"})
    assert r.status_code == 302 and "/my/seller/" in r.headers["Location"]


def test_finance_sees_no_add(app, db, login):
    _on(db, "simple_mode", "lead_buckets_tags")
    c = login("fin@t.test")
    html = c.get("/my/").get_data(as_text=True) if c.get("/my/").status_code == 200 else ""
    assert c.get("/my/add").status_code in (302, 403)
    assert "Add lead" not in html


PAGES = None


@pytest.mark.parametrize("email", ["admin@t.test", "seller@t.test", "buyer@t.test", "lead@t.test", "fin@t.test"])
def test_every_menu_page_opens_for_every_user_with_simple_on(app, db, login, email):
    """Click every link in the menu (and More) as each user with all new screens on: none may error."""
    _on(db, "simple_mode", "lead_buckets_tags", "inbox_workspace_v2")
    a = login("admin@t.test")
    for i, who in enumerate(("seller", "buyer", "academy", "job", "unsure")):
        a.post("/my/add", data={"name": f"Crawl {who}", "phone": f"930000060{i}", "who": who})
    c = login(email)
    start = c.get("/", follow_redirects=True)
    assert start.status_code == 200
    seen, todo = set(), ["/my/"]
    html = start.get_data(as_text=True)
    nav = re.search(r'<nav class="nav".*?</nav>', html, re.S)
    for href in re.findall(r'href="(/[^"#?]*)', nav.group(0) if nav else ""):
        todo.append(href)
    for href in re.findall(r'href="(/my/[a-z]+/\d+)"', html):
        todo.append(href)
    for u in todo:
        if u in seen or u.startswith("/logout") or u.startswith("/static"):
            continue
        seen.add(u)
        r = c.get(u)
        assert r.status_code in (200, 302, 403), (email, u, r.status_code)
    assert len(seen) >= (3 if email == "fin@t.test" else 10), seen
