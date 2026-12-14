"""PRD v2 Phase 2 — one ladder for every lead (New → Warm → Hot → Converted / Lost) and tags, behind a switch."""
import pytest
from test_inbox_workspace import _chat, _on

from teamos.domain import buckets as BK


@pytest.mark.parametrize("typ,stage,temp,want", [
    ("seller", "new", None, "new"), ("seller", "contact_attempted", "warm", "warm"), ("seller", "connected", None, "warm"),
    ("seller", "new", "hot", "hot"), ("seller", "negotiation", None, "hot"), ("seller", "closed_won", "hot", "converted"),
    ("seller", "withdrawn", None, "lost"), ("seller", "moved", None, None), ("buyer", "shortlist_shared", None, "hot"),
    ("buyer", "nurture", "cold", "warm"), ("academy", "attempting", None, "new"), ("academy", "slot_booked", None, "hot"),
    ("academy", "enrolled", None, "converted"), ("academy", "lost", "hot", "lost"), ("staff", "placed", None, "converted"),
    ("staff", "not_fit", None, "lost"), ("inquiry", "new", None, "new"), ("inquiry", "contacted", None, "warm"),
    ("inquiry", "sorted", None, "converted"), ("inquiry", "not_interested", None, "lost"),
])
def test_bucket_rules(typ, stage, temp, want):
    assert BK.bucket(typ, stage, temp) == want


def test_sql_and_python_agree(db):
    for typ, (won, lost, hot, fresh) in BK.RULES.items():
        for st in sorted(won | lost | hot | fresh | {"something_else", "moved"}):
            for temp in (None, "hot", "warm", "cold"):
                got = db.scalar("SELECT " + BK.case_sql(typ, "s", "t") + " FROM (SELECT ? AS s, ? AS t) x", (st, temp))
                assert got == BK.bucket(typ, st, temp), (typ, st, temp)


def test_off_by_default(app, db, login):
    conv = _chat(app, db, login, "919300810001", "I want to sell my salon in Kukatpally")
    _on(login, "inbox_workspace_v2")
    s = login("seller@t.test")
    assert s.get("/leads/").status_code == 404
    page = s.get(f"/inbox/{conv['id']}").data.decode()
    assert "bucket-ladder" not in page and "Overview (all leads)" not in page
    opp = db.one("SELECT id FROM opportunities")
    s.post(f"/inbox/{conv['id']}/card", {"do": "tag_add", "etype": "opportunity", "rid": str(opp["id"]), "tag": "x"})
    assert db.scalar("SELECT COUNT(*) FROM tags") == 0


def test_tags_from_the_card_and_finding_people_by_tag(app, db, login):
    conv = _chat(app, db, login, "919300810002", "I want to sell my salon in Kukatpally")
    other = _chat(app, db, login, "919300810003", "I want to sell my salon in Miyapur")
    opp = db.one("SELECT o.id FROM opportunities o JOIN contacts c ON c.id = o.contact_id WHERE c.phone_normalized = ?",
                 ("+919300810002",))
    _on(login, "inbox_workspace_v2", "lead_buckets_tags")
    s = login("seller@t.test")
    page = s.get(f"/inbox/{conv['id']}").data.decode()
    assert "bucket-ladder" in page and 'aria-current=true' in page
    for name in ("Seminar 14 Dec", "#seminar 14 dec", "Kukatpally"):                   # same tag, any case / #
        s.post(f"/inbox/{conv['id']}/card", {"do": "tag_add", "etype": "opportunity", "rid": str(opp["id"]), "tag": name})
    assert db.scalar("SELECT COUNT(*) FROM tags") == 2
    assert db.scalar("SELECT COUNT(*) FROM record_tags WHERE entity_id = ?", (opp["id"],)) == 2
    assert db.scalar("SELECT COUNT(*) FROM activities WHERE entity_id = ? AND body LIKE 'Tagged:%'", (opp["id"],)) == 2
    tid = db.scalar("SELECT id FROM tags WHERE name = 'Seminar 14 Dec'")
    assert "Ravi Kiran" in s.get(f"/leads/tags/{tid}").data.decode()
    chats = s.get(f"/inbox/?q=open&tag={tid}").data.decode()
    assert f'data-cid="{conv["id"]}"' in chats and f'data-cid="{other["id"]}"' not in chats
    s.post(f"/inbox/{conv['id']}/card", {"do": "tag_remove", "etype": "opportunity", "rid": str(opp["id"]),
                                         "tag_id": str(tid)})
    assert db.scalar("SELECT COUNT(*) FROM record_tags WHERE tag_id = ?", (tid,)) == 0


def test_warm_hot_and_lost_from_the_ladder(app, db, login):
    conv = _chat(app, db, login, "919300810004", "I want to sell my salon in Kukatpally")
    opp = db.one("SELECT * FROM opportunities")
    _on(login, "inbox_workspace_v2", "lead_buckets_tags")
    s = login("seller@t.test")
    s.post(f"/inbox/{conv['id']}/card", {"do": "temp", "etype": "opportunity", "rid": str(opp["id"]), "temp": "hot"})
    over = s.get("/leads/").data.decode()
    assert "Leads overview" in over and "Salon owners" in over
    assert "Ravi Kiran" in s.get("/leads/?type=seller&bucket=hot").data.decode()
    r = s.post(f"/inbox/{conv['id']}/card", {"do": "lost", "etype": "opportunity", "rid": str(opp["id"]), "reason": ""},
               follow_redirects=True)
    assert "why it is lost" in r.data.decode()
    s.post(f"/inbox/{conv['id']}/card", {"do": "lost", "etype": "opportunity", "rid": str(opp["id"]),
                                         "reason": "Sold to a relative"})
    assert db.scalar("SELECT stage FROM opportunities WHERE id = ?", (opp["id"],)) == "closed_lost"


def test_lost_on_a_lead_to_sort(app, db, login):
    conv = _chat(app, db, login, "919300810005", "hi, interested")
    ld = db.one("SELECT * FROM inquiries WHERE kind = 'lead'")
    _on(login, "inbox_workspace_v2", "lead_buckets_tags")
    login("seller@t.test").post(f"/inbox/{conv['id']}/card", {"do": "lost", "etype": "inquiry", "rid": str(ld["id"]),
                                                              "reason": "Wrong person"})
    assert db.scalar("SELECT status FROM inquiries WHERE id = ?", (ld["id"],)) == "not_interested"


def test_overview_link_appears_only_when_on(app, db, login):
    _on(login, "nav_six_pillars")
    a = login("admin@t.test")
    assert 'href="/leads/"' not in a.get("/others/?kind=lead").data.decode()
    _on(login, "lead_buckets_tags")
    page = a.get("/others/?kind=lead").data.decode()
    assert 'href="/leads/"' in page
