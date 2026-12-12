"""The main WhatsApp menu and who gets each lead: "hi" → What are you looking for?; each choice (or a message in their
own words) opens the right flow, creates the right record and goes to the right person — salon sales, staff for
salons, help for salons and ChairPe to Shaheen; investors, Academy, jobs and anything else to Harika. Plus marketing
messages waiting for an admin while utility messages go at once. Test mode: nothing leaves the server."""
import json

from conftest import user
from test_wa_e2e import Phone, SECRET, wa  # noqa: F401 — the WhatsApp fixture and fake phone

from teamos.domain import inbox as I
from teamos.domain import routing as RT
from teamos.domain import wa_flows as WF


def _ids(db):
    return user(db, "seller@t.test")["id"], user(db, "buyer@t.test")["id"]      # Shaheen Seller, Harika Buyer


def _req(db, number, kind=None):
    return db.one("SELECT * FROM service_requests WHERE phone_normalized = ?" + (" AND kind = ?" if kind else "")
                  + " ORDER BY id DESC", ("+" + number, kind) if kind else ("+" + number,))


def test_defaults_send_each_topic_to_shaheen_or_harika(app, db):
    shaheen, harika = _ids(db)
    for t in ("seller", "hire", "salon_help", "chairpe"):
        assert RT.owner_for(db, t) == shaheen, t
    for t in ("buyer", "academy", "job", "other"):
        assert RT.owner_for(db, t) == harika, t


def test_hi_asks_what_they_are_looking_for_with_every_option(wa, db):
    p = Phone(wa, db, "919300000101", "Kiran")
    m = p.say("hi")
    assert "What are you looking for?" in m["body"]
    labels = [o["label"] for o in WF.step(db, "start")["opts"]]
    assert labels[:5] == ["Sell my salon / partner", "Invest in / buy a salon", "Academy courses", "Looking for a job",
                          "Seminar & workshops"]                       # positions kept for menus already sent
    assert {"Need staff for my salon", "Help for my salon", "ChairPe", "Something else"} <= set(labels)
    assert len(labels) <= 10 and all(len(x) <= 24 for x in labels)


def test_salon_that_needs_staff_goes_to_shaheen_with_answers_saved(wa, db):
    shaheen, _h = _ids(db)
    p = Phone(wa, db, "919300000102", "Glow Salon")
    p.say("hi")
    p.tap("start", "Need staff for my salon")
    r = _req(db, "919300000102", "hire")
    assert r and r["owner_id"] == shaheen and r["ref_code"].startswith("ST-")
    assert db.scalar("SELECT COUNT(*) FROM tasks WHERE entity_type = 'service_request' AND entity_id = ? AND "
                     "assignee_id = ?", (r["id"], shaheen)) == 1
    p.tap("hire_menu", "Share requirement")
    p.say("2 hair stylists and 1 beautician")
    p.say("Glow Salon, Kondapur")
    r = _req(db, "919300000102", "hire")
    assert "2 hair stylists" in r["need"] and r["salon_name"] == "Glow Salon" and r["area"] == "Kondapur"


def test_their_own_words_open_the_right_flow_and_owner(wa, db):
    shaheen, harika = _ids(db)
    cases = [("919300000111", "i need staff", "hire", shaheen),
             ("919300000112", "help for my salon", "salon_help", shaheen),
             ("919300000113", "chairpe", "chairpe", shaheen)]
    for number, text, kind, owner in cases:
        Phone(wa, db, number, "Owner").say(text)
        r = _req(db, number, kind)
        assert r and r["owner_id"] == owner, (text, r)
    Phone(wa, db, "919300000114", "Ravi").say("i want job")
    c = db.one("SELECT * FROM staff_candidates WHERE phone_normalized = ?", ("+919300000114",))
    assert c and c["recruiter_id"] == harika
    Phone(wa, db, "919300000115", "Meena").say("I want to join the course")
    lead = db.one("SELECT * FROM academy_leads WHERE phone_normalized = ?", ("+919300000115",))
    assert lead and lead["counsellor_id"] == harika
    Phone(wa, db, "919300000116", "Suresh").say("i want to sell my salon")
    o = db.one("SELECT o.* FROM opportunities o JOIN contacts c ON c.id = o.contact_id WHERE c.phone_normalized = ?",
               ("+919300000116",))
    assert o and o["kind"] == "seller" and o["primary_owner_id"] == shaheen
    Phone(wa, db, "919300000117", "Anil").say("i want to invest")
    o = db.one("SELECT o.* FROM opportunities o JOIN contacts c ON c.id = o.contact_id WHERE c.phone_normalized = ?",
               ("+919300000117",))
    assert o and o["kind"] == "buyer" and o["primary_owner_id"] == harika


def test_something_else_goes_to_harika_and_keeps_what_they_said(wa, db):
    _s, harika = _ids(db)
    p = Phone(wa, db, "919300000121", "Latha")
    p.say("hi")
    m = p.tap("start", "Something else")
    assert "tell us in a line" in m["body"]
    p.say("I want to rent salon equipment")
    r = _req(db, "919300000121", "other")
    assert r["owner_id"] == harika and "salon equipment" in r["need"]


def test_unclear_message_from_a_stranger_gets_the_menu(wa, db):
    p = Phone(wa, db, "919300000131", "Someone")
    m = p.say("ok thanks 123")
    assert "What are you looking for?" in m["body"]


def test_a_seller_who_also_needs_staff_gets_a_staff_request(wa, db):
    shaheen, _h = _ids(db)
    p = Phone(wa, db, "919300000141", "Prakash")
    p.say("hi")
    p.tap("start", "Sell my salon / partner")
    p.say("we need staff for my salon")
    assert _req(db, "919300000141", "hire")["owner_id"] == shaheen


def test_admin_can_change_who_gets_a_topic(wa, db, login):
    shaheen, harika = _ids(db)
    admin = login("admin@t.test")
    assert admin.get("/admin/wa-flows/").status_code == 200
    form = {f"route_{k}": str(shaheen) for k, _l, _d in RT.TOPICS}
    form.update(action="routing", route_job=str(shaheen))
    assert admin.post("/admin/wa-flows/", form).status_code == 302
    assert RT.owner_for(db, "job") == shaheen
    db.execute("UPDATE users SET away_until = '2099-01-01' WHERE id = ?", (shaheen,))
    assert RT.owner_for(db, "job") is None                                 # away: the usual sharing takes over


def test_requests_list_and_page(wa, db, login):
    p = Phone(wa, db, "919300000151", "Glow")
    p.say("i need staff")
    rid = _req(db, "919300000151")["id"]
    c = login("seller@t.test")
    assert "Glow" in c.get("/others/requests").data.decode()
    page = c.get(f"/others/requests/{rid}").data.decode()
    assert "Staff for a salon" in page
    assert c.post(f"/others/requests/{rid}", {"status": "contacted", "note": "Called, needs 2 stylists",
                                              "full_name": "Glow"}).status_code == 302
    assert _req(db, "919300000151")["status"] == "contacted"


# -- marketing waits for the admin; utility goes at once ------------------------------------------------------------

def _vars(db):
    from teamos import messaging
    body = I.template(db, "welcome_direct")["body"]
    return {k: "Test" for k in messaging.ordered_placeholders(body)}


def test_marketing_messages_wait_for_admin_approval_and_utility_goes(wa, db):
    p = Phone(wa, db, "919300000161", "Ravi")
    p.say("i want to sell my salon")
    cid = db.scalar("SELECT id FROM contacts WHERE phone_normalized = ?", ("+919300000161",))
    I.grant_marketing(db, None, cid, "test")
    I.template(db, "welcome_direct")                                     # templates in place first
    db.execute("UPDATE message_templates SET meta_category = 'MARKETING' WHERE key IN ('welcome_direct', "
               "'enquiry_registered_u')")          # no utility version to fall back on
    db.execute("UPDATE message_templates SET meta_category = 'UTILITY' WHERE key = 'form_link_direct'")
    shaheen = user(db, "seller@t.test")
    before = db.scalar("SELECT COUNT(*) FROM messages WHERE direction = 'out'")
    try:
        I.send(db, shaheen, contact_id=cid, template_key="welcome_direct",
               variables=_vars(db), system=True)
        raise AssertionError("marketing went out without approval")
    except Exception as e:  # noqa: BLE001
        assert "approval" in str(getattr(e, "errors", e))
    assert db.scalar("SELECT COUNT(*) FROM messages WHERE direction = 'out'") == before      # nothing sent
    held = I.approvals(db)
    assert len(held) == 1 and held[0]["template_key"] == "welcome_direct"
    admin = user(db, "admin@t.test")
    assert db.scalar("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND link = '/inbox/approvals'",
                     (admin["id"],)) == 1
    # a team member cannot approve
    from teamos.domain.errors import PermissionDenied
    try:
        I.decide_approvals(db, shaheen, [held[0]["id"]], True)
        raise AssertionError
    except PermissionDenied:
        pass
    r = I.decide_approvals(db, admin, [held[0]["id"]], True)
    assert r["sent"] == 1
    m = db.one("SELECT * FROM messages WHERE template_key = 'welcome_direct' ORDER BY id DESC")
    assert m and m["sent_by"] == shaheen["id"]                             # goes from the person who asked
    assert I.approvals(db) == []


def test_admin_sends_marketing_directly_and_rejected_is_not_asked_again(wa, db, login):
    Phone(wa, db, "919300000171", "Asha").say("i want to invest")
    cid = db.scalar("SELECT id FROM contacts WHERE phone_normalized = ?", ("+919300000171",))
    I.grant_marketing(db, None, cid, "test")
    I.template(db, "welcome_direct")                                     # templates in place first
    db.execute("UPDATE message_templates SET meta_category = 'MARKETING' WHERE key IN ('welcome_direct', "
               "'enquiry_registered_u')")          # no utility version to fall back on
    v = _vars(db)
    harika = user(db, "buyer@t.test")
    for _ in range(2):
        try:
            I.send(db, harika, contact_id=cid, template_key="welcome_direct", variables=v, system=True)
        except Exception:  # noqa: BLE001
            pass
    assert len(I.approvals(db)) == 1                                       # one waiting, not two
    c = login("admin@t.test")
    page = c.get("/inbox/approvals").data.decode()
    assert "welcome" in page.lower()
    aid = I.approvals(db)[0]["id"]
    assert c.post("/inbox/approvals", {"ids": str(aid), "decision": "reject"}).status_code == 302
    try:
        I.send(db, harika, contact_id=cid, template_key="welcome_direct", variables=v, system=True)
    except Exception:  # noqa: BLE001
        pass
    assert I.approvals(db) == []                                           # said no: not asked again this week
    assert login("seller@t.test").get("/inbox/approvals").status_code == 403


def test_restart_always_shows_the_main_list_even_for_a_known_lead(wa, db):
    p = Phone(wa, db, "919300000181", "Vikas")
    p.say("i want to invest")                              # now a known investor
    assert p.say("hi")["template_key"] == "flow:buyer_menu"     # hi: their own menu
    assert p.say("Restart")["template_key"] == "flow:start"      # restart: the main list
    assert p.tap("start", "Need staff for my salon")["template_key"] == "flow:hire_menu"
