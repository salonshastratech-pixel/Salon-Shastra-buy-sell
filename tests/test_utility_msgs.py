"""Utility first: a template Meta files as MARKETING goes out as its UTILITY version (worded as an update on the
person's own enquiry, with their reference), so it is cheaper and needs no admin approval. Test mode: mock provider."""
from conftest import user
from test_wa_e2e import Phone, SECRET, wa  # noqa: F401

from teamos.domain import inbox as I
from teamos.domain import utility_msgs as U
from teamos.domain import wa_auto as W


def _lead(wa, db, number, text="i want to sell my salon"):
    Phone(wa, db, number, "Ravi").say(text)
    return db.one("SELECT o.*, c.full_name AS contact_name, c.do_not_contact, c.phone_normalized FROM opportunities o "
                  "JOIN contacts c ON c.id = o.contact_id WHERE c.phone_normalized = ?", ("+" + number,))


def _marketing(db, *keys):
    I.template(db, keys[0])
    db.execute("UPDATE message_templates SET meta_category = 'MARKETING' WHERE key IN (" + ",".join("?" * len(keys))
               + ")", keys)


def test_every_marketing_template_has_a_utility_version_with_its_blanks():
    from teamos import messaging, meta_templates as MT
    for m, u in U.UTILITY_FOR.items():
        assert u in messaging.TEMPLATES, u
        assert MT.META_CATEGORY[u] == "UTILITY" or u in ("funds_proof", "form_reminder_direct")
        body = messaging.TEMPLATES[u][2]
        assert not MT.MARKETING_WORDS.search(body), u
        params = messaging.ordered_placeholders(body)
        assert len(body.split()) >= 6 * len(params), f"{u}: too many blanks for its length"
        assert set(params) <= set(MT.SAMPLES), u


def test_a_marketing_welcome_goes_as_the_utility_version_with_the_reference(wa, db):
    opp = _lead(wa, db, "919300770001")
    _marketing(db, "welcome_direct")
    db.execute("DELETE FROM messages WHERE template_key IN ('welcome_direct', 'enquiry_ack', 'enquiry_registered_u')")
    who = user(db, "seller@t.test")
    r = W._send(db, who, opp, ["enquiry_ack"])
    assert r["status"] == "sent" and r["key"] == "enquiry_registered_u", r
    m = db.one("SELECT * FROM messages WHERE template_key = 'enquiry_registered_u'")
    assert opp["ref_code"] and opp["ref_code"] in m["body"]
    assert I.approvals(db) == []                                     # utility: no approval needed
    again = W._send(db, who, opp, ["enquiry_ack"])                     # same message: not repeated
    assert again["status"] == "skipped"


def test_call_summary_and_closed_messages_are_utility(wa, db):
    opp = _lead(wa, db, "919300770002", "i want to invest")
    _marketing(db, "thanks_direct_buyer", "closed_thanks_direct")
    who = user(db, "buyer@t.test")
    m = I.send(db, who, contact_id=opp["contact_id"], opportunity_id=opp["id"], template_key="thanks_direct_buyer",
               variables=W.variables_for(db, who, opp), system=True)
    assert m["template_key"] == "call_summary_u" and "shortlist salons" in m["body"]


def test_academy_and_job_people_get_their_own_reference(wa, db):
    Phone(wa, db, "919300770003", "Meena").say("I want to join the course")
    cid = db.scalar("SELECT id FROM contacts WHERE phone_normalized = '+919300770003'")
    if cid:
        ref, kind = U._record(db, cid, None)
        assert kind == "academy" and ref
    v = U.fill(db, None, None, {"name": "X"})
    assert v["name"] == "X" and v["ref"] and v["next_step"]


def test_a_utility_version_meta_also_calls_marketing_is_not_used(wa, db):
    opp = _lead(wa, db, "919300770004")
    _marketing(db, "welcome_direct", "enquiry_registered_u")
    t, _v = U.prefer_utility(db, I.template(db, "welcome_direct"), {}, opp["contact_id"], opp["id"], False)
    assert t["key"] == "welcome_direct"                              # stays marketing → waits for the admin


def _utility_only(db, on=True):
    I.set_utility_only(db, user(db, "admin@t.test"), on)


def test_utility_only_never_sends_a_marketing_priced_template(wa, db):
    """Utility only (WhatsApp → Settings): a marketing-priced template becomes a free reply when the person wrote in the
    last 24 hours, else it is not sent at all — not even by an admin or after approval. Its utility version still goes."""
    from datetime import timedelta
    from teamos.timeutil import now_utc, to_iso
    opp = _lead(wa, db, "919300770005")
    _marketing(db, "welcome_direct", "enquiry_registered_u", "funds_proof")    # no usable utility version
    _utility_only(db)
    admin = user(db, "admin@t.test")
    db.execute("UPDATE conversations SET last_inbound_at = ? WHERE phone = ?", (to_iso(now_utc()), opp["phone_normalized"]))
    # they wrote just now: the same words go as a normal (free) reply, never as the template
    m = I.send(db, admin, contact_id=opp["contact_id"], opportunity_id=opp["id"], template_key="welcome_direct",
               variables=W.variables_for(db, admin, opp), acknowledge=True)
    assert m["kind"] == "text" and m["template_key"] == "welcome_direct" and "Salon Shastra" in m["body"]
    # 24 hours later: not sent, nothing queued for approval
    db.execute("UPDATE conversations SET last_inbound_at = ? WHERE phone = ?",
               (to_iso(now_utc() - timedelta(hours=25)), opp["phone_normalized"]))
    n = db.scalar("SELECT COUNT(*) FROM messages WHERE direction = 'out'")
    import pytest
    from teamos.domain.errors import ValidationError
    with pytest.raises(ValidationError) as e:
        I.send(db, admin, contact_id=opp["contact_id"], opportunity_id=opp["id"], template_key="welcome_direct",
               variables=W.variables_for(db, admin, opp), acknowledge=True)
    assert "utility messages only" in str(e.value.errors)
    with pytest.raises(ValidationError):
        I.send(db, admin, contact_id=opp["contact_id"], opportunity_id=opp["id"], template_key="welcome_direct",
               variables=W.variables_for(db, admin, opp), system=True, approved=True)
    assert db.scalar("SELECT COUNT(*) FROM messages WHERE direction = 'out'") == n
    assert I.approvals(db) == []
    # a batch with a marketing template can't even be created
    with pytest.raises(ValidationError):
        I.create_batch(db, admin, "Offer", "franchise_invite", "all_buyers", {})
    # switched off again: the old behaviour (admin may send it)
    _utility_only(db, False)
    m = I.send(db, admin, contact_id=opp["contact_id"], opportunity_id=opp["id"], template_key="welcome_direct",
               variables=W.variables_for(db, admin, opp), acknowledge=True)
    assert m["kind"] == "template"


def test_utility_only_uses_the_approved_utility_version(wa, db):
    opp = _lead(wa, db, "919300770006")
    _marketing(db, "welcome_direct")
    _utility_only(db)
    admin = user(db, "admin@t.test")
    m = I.send(db, admin, contact_id=opp["contact_id"], opportunity_id=opp["id"], template_key="welcome_direct",
               variables=W.variables_for(db, admin, opp), acknowledge=True, approved=True)
    assert m["template_key"] == "enquiry_registered_u" and m["kind"] == "template"


def test_utility_only_is_on_unless_an_admin_switched_it_off(db):
    db.execute("DELETE FROM automation_settings WHERE key = 'utility_only'")
    assert I.utility_only(db)
    _utility_only(db, False)
    assert not I.utility_only(db)


def test_settings_page_switch(wa, db, login):
    c = login("admin@t.test")
    assert "Send utility messages only" in c.get("/admin/whatsapp").data.decode()
    c.post("/admin/whatsapp", {"action": "utility_only", "on": "1"})
    assert I.utility_only(db)
    assert "Allow marketing again" in c.get("/admin/whatsapp").data.decode()
