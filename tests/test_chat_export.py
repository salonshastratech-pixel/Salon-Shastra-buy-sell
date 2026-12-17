"""Export WhatsApp chats: one chat (.txt like WhatsApp / .csv for Excel) and, for admins, all chats in a date range."""
import io
import zipfile

import pytest

from test_inbox_workspace import _chat, _on


def test_one_chat_as_text_and_excel(app, db, login):
    conv = _chat(app, db, login, "919300900001", "Hello, I want to sell my salon in Kukatpally", name="Ravi Kiran")
    s = login("seller@t.test")
    r = s.get(f"/inbox/{conv['id']}/export?fmt=txt")
    assert r.status_code == 200 and r.mimetype == "text/plain"
    assert "attachment" in r.headers["Content-Disposition"] and ".txt" in r.headers["Content-Disposition"]
    t = r.get_data(as_text=True)
    assert "Ravi Kiran" in t and "+919300900001" in t and "I want to sell my salon in Kukatpally" in t
    assert " - Ravi Kiran: Hello" in t
    r = s.get(f"/inbox/{conv['id']}/export?fmt=csv")
    c = r.get_data(as_text=True)
    assert r.mimetype == "text/csv" and c.startswith("\ufeffDate,Time,Chat with,Mobile,Direction")
    assert "Received" in c and "Kukatpally" in c
    assert db.scalar("SELECT COUNT(*) FROM audit_events WHERE action = 'chat.exported'") == 2
    assert s.get("/inbox/999999/export").status_code == 404


def test_button_in_both_inboxes(app, db, login):
    conv = _chat(app, db, login, "919300900002", "hi")
    s = login("seller@t.test")
    page = s.get(f"/inbox/{conv['id']}").get_data(as_text=True)
    assert f"/inbox/{conv['id']}/export?fmt=txt" in page and "Export chats" not in page   # all-chats: admin only
    _on(login, "inbox_workspace_v2")
    a = login("admin@t.test")
    page = a.get(f"/inbox/{conv['id']}").get_data(as_text=True)
    assert f"/inbox/{conv['id']}/export?fmt=csv" in page and "Export chats" in page


def test_all_chats_admin_only_csv_and_zip(app, db, login):
    _chat(app, db, login, "919300900003", "first person")
    _chat(app, db, login, "919300900004", "second person")
    assert login("seller@t.test").get("/inbox/export").status_code == 403
    a = login("admin@t.test")
    assert "Export WhatsApp chats" in a.get("/inbox/export").get_data(as_text=True)
    c = a.get("/inbox/export?fmt=csv&from=2000-01-01&to=2099-12-31").get_data(as_text=True)
    assert "first person" in c and "second person" in c
    assert "first person" not in a.get("/inbox/export?fmt=csv&from=2099-01-01&to=2099-12-31").get_data(as_text=True)
    r = a.get("/inbox/export?fmt=zip&from=2000-01-01&to=2099-12-31")
    assert r.mimetype == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.data))
    names = z.namelist()
    assert "all-messages.csv" in names and len([n for n in names if n.endswith(".txt")]) >= 2
    assert any("second person" in z.read(n).decode() for n in names if n.endswith(".txt"))
    assert db.scalar("SELECT COUNT(*) FROM audit_events WHERE action = 'chat.exported_all'") == 3


def test_export_on_the_lead_page(app, db, login):
    from test_simple_mode import _on as _simple_on
    _simple_on(db, "simple_mode", "lead_buckets_tags")
    conv = _chat(app, db, login, "919300900005", "I want to buy a salon", name="Kavya Fake")
    a = login("admin@t.test")
    r = a.post("/my/add", data={"name": "Kavya Fake", "phone": "9300900005", "who": "buyer"})
    url = r.headers["Location"]
    if "/my/" not in url:                       # already a lead from the chat: open it from My leads
        url = [u for u in __import__("re").findall(r'href="(/my/[a-z]+/\d+)"', a.get("/my/?view=all&q=9300900005").get_data(as_text=True))][0]
    page = a.get(url).get_data(as_text=True)
    assert f"/inbox/{conv['id']}/export?fmt=txt" in page and f"/inbox/{conv['id']}/export?fmt=csv" in page
