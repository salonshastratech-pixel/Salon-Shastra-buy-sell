"""WhatsApp health: Meta errors in plain words, an account-wide problem switches the buttons to each person's own
WhatsApp, the token alone fills in the IDs, and a broken team number is never used to send. Fake numbers only."""
import pytest

from conftest import user

from teamos import messaging as M
from teamos.domain import wa_health as H
from teamos.timeutil import now_iso

BLOCKED = ('Meta error 400: {"error":{"message":"API access blocked.","code":200,"type":"OAuthException",'
           '"error_subcode":5258005}}')


@pytest.fixture
def live(monkeypatch):
    for k, v in {"WHATSAPP_ACCESS_TOKEN": "tok", "WHATSAPP_PHONE_NUMBER_ID": "111", "WHATSAPP_APP_SECRET": "s",
                 "WHATSAPP_VERIFY_TOKEN": "v", "WHATSAPP_LIVE_APPROVED": "1",
                 "WHATSAPP_BUSINESS_ACCOUNT_ID": "222"}.items():
        monkeypatch.setenv(k, v)


def _out(db, status, error=None):
    now = now_iso()
    cid = db.scalar("SELECT id FROM conversations WHERE phone = '+919300880001'") or db.insert(
        "conversations", {"phone": "+919300880001", "status": "open", "created_at": now, "updated_at": now})
    db.insert("messages", {"conversation_id": cid, "direction": "out", "kind": "text", "body": "x", "status": status,
                           "provider": "meta-cloud", "error": error, "created_at": now})


def test_meta_errors_in_plain_words():
    assert H.explain(BLOCKED)["title"] == "Meta has blocked this app's API access" and H.explain(BLOCKED)["blocking"]
    assert "token" in H.explain("Error validating access token: Session has expired (code 190)")["title"]
    assert not H.explain("Meta error 400: (#131047) Re-engagement message")["blocking"]
    assert "can't receive" in H.explain("131026 Message undeliverable")["title"]


def test_blocked_run_is_a_problem_until_a_send_works(app, db):
    with app.test_request_context():
        assert H.problem(db) is None
        _out(db, "read")
        _out(db, "failed", BLOCKED)
        _out(db, "failed", "131026 undeliverable")          # one person's failure inside the run
        _out(db, "failed", BLOCKED)
        p = H.problem(db)
        assert p and p["failed"] == 2 and "blocked" in p["title"]
        _out(db, "provider_accepted")
        assert H.problem(db) is None


def test_buttons_use_own_whatsapp_when_company_number_is_blocked(app, db, login, live):
    from teamos.domain import academy as A
    from teamos.domain import staff as ST
    admin = user(db, "admin@t.test")
    lid, _ = A.create_lead(db, admin, {"full_name": "Test Learner", "phone": "9300880011"})
    cid, _ = ST.create_candidate(db, admin, {"full_name": "Test Stylist", "phone": "9300880012"})
    c = login("admin@t.test")
    r = c.post("/inbox/wa-phone", {"entity": "academy_lead", "id": lid})
    assert r.status_code == 302 and "/inbox/" in r.headers["Location"]          # healthy + live: TeamOS chat
    _out(db, "failed", BLOCKED)
    with app.test_request_context():
        assert not H.usable(db)
    for ent, rid, digits in (("academy_lead", lid, "919300880011"), ("staff_candidate", cid, "919300880012")):
        r = c.post("/inbox/wa-phone", {"entity": ent, "id": rid})
        assert r.headers["Location"].startswith(f"https://wa.me/{digits}?text=Hello%20Test"), ent
    notes = [a["body"] for a in db.all("SELECT body FROM activities WHERE entity_type IN ('academy_lead', "
                                       "'staff_candidate')")]
    assert any("own WhatsApp" in n for n in notes)
    r = c.post("/inbox/wa-phone", {"entity": "academy_lead", "id": lid, "via": "phone"})
    assert r.headers["Location"].startswith("https://wa.me/")                  # "my WhatsApp" always works
    page = c.get("/whatsapp/").data.decode()
    assert "Not sending" in page and "Meta has blocked this app" in page
    page = c.get("/admin/whatsapp").data.decode()
    assert "WhatsApp messages are not going out" in page and "Set-up steps" in page


def test_token_alone_fills_in_the_ids(app, db, login, monkeypatch):
    def fake_graph(method, path, token, timeout=15):
        if path.startswith("debug_token"):
            return True, {"data": {"is_valid": True, "expires_at": 0, "scopes": list(M.NEEDED_SCOPES),
                                   "granular_scopes": [{"scope": "whatsapp_business_management",
                                                        "target_ids": ["7000000001"]}]}}
        if path.startswith("7000000001/phone_numbers"):
            return True, {"data": [{"id": "8000000001", "display_phone_number": "+91 93008 80099",
                                    "verified_name": "Test Salon", "platform_type": "CLOUD_API"}]}
        return True, {"name": "Test account"}
    monkeypatch.setattr(M, "_graph", fake_graph)
    c = login("admin@t.test")
    page = c.post("/admin/whatsapp", {"action": "wa_discover", "WHATSAPP_ACCESS_TOKEN": "EAAfake-token"},
                  follow_redirects=True).data.decode()
    vals = {r["key"]: r["value"] for r in db.all("SELECT key, value FROM integration_settings")}
    assert vals["WHATSAPP_BUSINESS_ACCOUNT_ID"] == "7000000001" and vals["WHATSAPP_PHONE_NUMBER_ID"] == "8000000001"
    assert vals["WHATSAPP_DISPLAY_NUMBER"] == "+919300880099" and "EAAfake" not in vals["WHATSAPP_ACCESS_TOKEN"]
    assert "Found +91 93008 80099" in page and "EAAfake-token" not in page


def test_broken_team_number_is_never_used_to_send(app, db, login, monkeypatch, live):
    from teamos.domain import inbox as I
    me = user(db, "seller@t.test")
    db.update("users", me["id"], {"wa_number": "+919300880021", "wa_phone_number_id": "9000000001"})

    def fake_graph(method, path, token, timeout=15):
        if path.startswith("debug_token"):
            return True, {"data": {"is_valid": True, "expires_at": 0, "scopes": list(M.NEEDED_SCOPES),
                                   "granular_scopes": []}}
        if path.startswith("9000000001"):
            return False, {"error": "Unsupported get request. Object with ID '9000000001' does not exist (code 100)"}
        if path.startswith("111"):
            return True, {"display_phone_number": "+91 93008 80000", "platform_type": "CLOUD_API"}
        return True, {"success": True, "data": []}
    monkeypatch.setattr(M, "_graph", fake_graph)
    with app.test_request_context():
        assert I.sender_number(db, me) == "9000000001"                         # not checked yet
    page = login("admin@t.test").post("/admin/whatsapp", {"action": "wa_connect"},
                                      follow_redirects=True).data.decode()
    assert "Team number" in page
    with app.test_request_context():
        assert I.sender_number(db, me) is None                                 # company number from now on
        assert next(t for t in H.team_numbers(db) if t["id"] == me["id"])["state"] == "bad"


def test_failed_message_shows_the_reason(app, db, login):
    _out(db, "failed", BLOCKED)
    conv = db.scalar("SELECT id FROM conversations WHERE phone = '+919300880001'")
    page = login("admin@t.test").get(f"/inbox/{conv}").data.decode()
    assert "Meta has blocked this app&#39;s API access" in page or "Meta has blocked this app's API access" in page


def test_files_key_with_invisible_characters_still_works():
    from cryptography.fernet import Fernet
    from flask import Flask
    from teamos import files
    k = Fernet.generate_key().decode()
    for v in ("\u200b" + k + "\u200b", "\ufeff" + k + "\u00a0", "\u201c" + k + "\u201d"):
        app = Flask("t")
        app.config["FILES_KEY"] = v
        with app.app_context():
            assert files.key_problem() is None and files.uploads_enabled()
    app = Flask("t")
    app.config["FILES_KEY"] = k[:5] + "\u2013" + k[6:]
    with app.app_context():
        assert "dash" in files.key_problem() and k not in files.key_problem()


def test_a_files_key_in_standard_base64_is_the_same_key():
    """Render's key used + and /; newer encryption libraries accept only - and _. Same key, so secrets still open."""
    import base64
    from cryptography.fernet import Fernet
    from flask import Flask
    from teamos import files
    raw = bytes(range(250, 256)) + bytes(range(26))        # 32 bytes whose base64 has + and /
    std = base64.b64encode(raw).decode()
    assert "+" in std or "/" in std
    secret = Fernet(base64.urlsafe_b64encode(raw)).encrypt(b"token")
    app = Flask("t")
    app.config["FILES_KEY"] = std
    with app.app_context():
        assert "+" not in files._clean_key() and "/" not in files._clean_key()
        assert files.key_problem() is None and files._fernet().decrypt(secret) == b"token"


NOT_REGISTERED = ('Meta error 400: {"error":{"message":"(#133010) Account not registered","code":133010,'
                  '"type":"OAuthException"}}')


def test_a_refused_team_number_falls_back_to_the_company_number(app, db, login, monkeypatch, live):
    """Harika's own API number isn't registered: her template still reaches the customer from the company number,
    the company number is not reported as broken, and her number is skipped (and named) until it's fixed."""
    from test_quick_messages import new_seller
    from teamos.domain import inbox as I
    me = user(db, "seller@t.test")
    db.update("users", me["id"], {"wa_number": "+919300880031", "wa_phone_number_id": "9000000031"})
    opp = new_seller(login, db)
    cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (opp,))
    with app.test_request_context():
        I.ensure_templates(db)
    db.execute("UPDATE message_templates SET status = 'provider_approved', meta_status = 'APPROVED', "
               "provider_name = 'callback_v1', meta_issue = NULL WHERE key = 'callback_request'")
    sent_from = []

    class Fake:
        name = "meta-cloud"

        def send(self, to, body, template=None, from_number_id=None, **kw):
            sent_from.append(from_number_id)
            if from_number_id == "9000000031":
                return {"status": "failed", "detail": NOT_REGISTERED}
            return {"status": "provider_accepted", "provider_message_id": f"wamid.{len(sent_from)}"}
    monkeypatch.setattr(M, "provider", lambda cfg=None: Fake())
    with app.test_request_context():
        m = I.send(db, me, contact_id=cid, opportunity_id=opp, template_key="callback_request",
                   variables={"name": "A", "sender": "B"}, acknowledge=True)
        assert sent_from == ["9000000031", None] and m["status"] == "provider_accepted"
        assert "company number" in m["detail"]
        assert H.problem(db) is None                                  # the company number is fine
        assert I.sender_number(db, me) is None                        # her number is skipped from now on
        t = next(t for t in H.team_numbers(db) if t["id"] == me["id"])
        assert t["state"] == "bad" and "This number is not registered" in t["say"]
        I.send(db, me, contact_id=cid, opportunity_id=opp, template_key="callback_request",
               variables={"name": "A", "sender": "B"}, acknowledge=True)
        assert sent_from[-1] is None and len(sent_from) == 3          # no second try on the broken number
    page = login("admin@t.test").get("/admin/whatsapp").data.decode()
    assert "not registered" in page and "Messages go out" in page


def test_resend_what_a_refused_number_never_delivered(app, db, login, monkeypatch, live):
    from test_quick_messages import new_seller
    from teamos.domain import inbox as I
    from teamos.domain import wa_auto as A
    me = user(db, "seller@t.test")
    opp = new_seller(login, db)
    cid = db.scalar("SELECT contact_id FROM opportunities WHERE id = ?", (opp,))
    with app.test_request_context():
        I.ensure_templates(db)
        conv = I.conversation_for(db, db.scalar("SELECT phone_normalized FROM contacts WHERE id = ?", (cid,)), cid)
    db.execute("UPDATE message_templates SET status = 'provider_approved', meta_status = 'APPROVED', "
               "provider_name = key || '_v1', meta_issue = NULL")
    now = now_iso()
    db.insert("messages", {"conversation_id": conv["id"], "direction": "out", "kind": "template",
                           "template_key": "missed_call_direct", "body": "x", "status": "failed",
                           "provider": "meta-cloud", "error": NOT_REGISTERED, "sent_by": me["id"],
                           "opportunity_id": opp, "created_at": now, "status_at": now, "from_number_id": "9000000041"})
    sent = []

    class Fake:
        name = "meta-cloud"

        def send(self, to, body, template=None, from_number_id=None, **kw):
            sent.append((template, from_number_id))
            return {"status": "provider_accepted", "provider_message_id": f"wamid.r{len(sent)}"}
    monkeypatch.setattr(M, "provider", lambda cfg=None: Fake())
    with app.test_request_context():
        assert A.resend_failed(db, "9000000041", dry=True)["would_send"] == 1 and not sent
        r = A.resend_failed(db, "9000000041")
        assert r["sent"] == 1, r
        assert sent == [("welcome_direct", None)]           # the welcome instead of a stale "I just called"
        again = A.resend_failed(db, "9000000041")
        assert again["sent"] == 0 and again["items"][0]["why"] == "reached since" and len(sent) == 1
