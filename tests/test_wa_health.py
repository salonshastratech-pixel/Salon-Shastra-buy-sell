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
