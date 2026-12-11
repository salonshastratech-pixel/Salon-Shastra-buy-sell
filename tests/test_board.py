"""My Day board (kanban): each person's work by when it is due, drag to move, Done asks what happened; Academy and
Staff follow-ups are on the same board; team leads can open anyone's board. Fake people and numbers only."""
from datetime import timedelta

from conftest import user

from teamos.domain import board as BD
from teamos.domain import tasks as T
from teamos.timeutil import now_utc, to_iso


def _task(db, who, title, hours, entity=(None, None)):
    return T.create_task(db, who, title=title, assignee_id=who["id"], due_at=to_iso(now_utc() + timedelta(hours=hours)),
                         task_type="call", priority="normal", entity_type=entity[0], entity_id=entity[1])


def _cols(data):
    return {c["key"]: c for c in data["columns"]}


def test_board_is_the_default_and_list_view_stays(app, db, login):
    c = login("seller@t.test")
    page = c.get("/").data.decode()
    for col in ("New for you", "Overdue", "Today", "Tomorrow", "Later", "Done today"):
        assert col in page
    assert "data-board" in page and "board.js" in page
    r = c.get("/?view=list")
    assert "data-board" not in r.data.decode() and "day_view=list" in r.headers.get("Set-Cookie", "")
    assert "data-board" not in c.get("/").data.decode()                  # remembered
    assert "data-board" in c.get("/?view=board").data.decode()


def test_cards_land_in_the_right_column(app, db):
    me = user(db, "seller@t.test")
    with app.test_request_context():
        _task(db, me, "Late call", -5)
        _task(db, me, "Plan next month", 24 * 6)
        cols = _cols(BD.board(db, me["id"]))
    titles = lambda k: [c["title"] for c in cols[k]["cards"]]  # noqa: E731
    assert "Late call" in titles("overdue") and "Plan next month" in titles("later")


def test_move_and_done_from_the_board(app, db, login):
    me = user(db, "seller@t.test")
    with app.test_request_context():
        tid = _task(db, me, "Board test call", -2)
    c = login("seller@t.test")
    tok = c.csrf
    r = c.c.post("/board/move", json={"type": "task", "id": tid, "to": "tomorrow"}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 200 and r.json["column"] == "tomorrow"
    with app.test_request_context():
        cols = _cols(BD.board(db, me["id"]))
    assert any(k["id"] == tid for k in cols["tomorrow"]["cards"])
    r = c.c.post("/board/move", json={"type": "task", "id": tid, "to": "done"}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 400 and r.json["need_outcome"]                   # one line of what happened first
    r = c.c.post("/board/move", json={"type": "task", "id": tid, "to": "done", "outcome": "Spoke — interested"},
               headers={"X-CSRF-Token": tok})
    assert r.status_code == 200 and r.json["column"] == "done"
    assert db.scalar("SELECT status FROM tasks WHERE id = ?", (tid,)) == "done"
    assert "Board test call" in c.get("/").data.decode().split('data-col="done"')[1]
    r = c.c.post("/board/move", json={"type": "task", "id": tid, "to": "today"}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 400                                              # closed tasks don't move


def test_no_script_move_menu_works(app, db, login):
    me = user(db, "seller@t.test")
    with app.test_request_context():
        tid = _task(db, me, "Menu move", 3)
    c = login("seller@t.test")
    r = c.post("/board/move", {"type": "task", "id": tid, "to": "later", "back": "/"}, follow_redirects=True)
    assert r.status_code == 200 and "Moved to later" in r.data.decode()


def test_someone_elses_board_and_cards_are_protected(app, db, login):
    other = user(db, "buyer@t.test")
    with app.test_request_context():
        tid = _task(db, other, "Not yours", 2)
    c = login("seller@t.test")
    tok = c.csrf
    assert c.get(f"/?who={other['id']}").status_code == 403                  # team members see only their own
    fin = login("fin@t.test")
    r = fin.c.post("/board/move", json={"type": "task", "id": tid, "to": "tomorrow"},
                   headers={"X-CSRF-Token": fin.csrf})
    assert r.status_code == 403                                              # no right to someone else's task                  # team members see only their own


def test_academy_and_staff_follow_ups_are_on_the_board(app, db, login):
    from teamos.domain import academy as A
    from teamos.domain import staff as ST
    me = user(db, "seller@t.test")
    admin = user(db, "admin@t.test")
    lid, _ = A.create_lead(db, admin, {"full_name": "Board Learner", "phone": "9300770501"})
    cid, _ = ST.create_candidate(db, admin, {"full_name": "Board Stylist", "phone": "9300770502"})
    soon = to_iso(now_utc() + timedelta(hours=1))
    db.update("academy_leads", lid, {"counsellor_id": me["id"], "next_follow_up_at": soon})
    db.update("staff_candidates", cid, {"recruiter_id": me["id"], "next_follow_up_at": soon})
    page = login("seller@t.test").get("/").data.decode()
    assert "Board Learner" in page and "Board Stylist" in page and "tone-academy" in page and "tone-staff" in page
    c = login("seller@t.test")
    tok = c.csrf
    r = c.c.post("/board/move", json={"type": "academy_lead", "id": lid, "to": "tomorrow"}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 200
    assert db.scalar("SELECT next_follow_up_at FROM academy_leads WHERE id = ?", (lid,)) > soon
    r = c.c.post("/board/move", json={"type": "staff_candidate", "id": cid, "to": "done"}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 400 and "Log the call" in r.json["error"]


def test_team_lead_sees_the_team_and_anyones_board(app, db, login):
    me = user(db, "seller@t.test")
    with app.test_request_context():
        _task(db, me, "Seller's own call", 1)
    lead = login("admin@t.test")
    page = lead.get("/").data.decode()
    assert "Team today" in page and "My board" in page
    theirs = lead.get(f"/?who={me['id']}").data.decode()
    assert "Seller&#39;s own call" in theirs or "Seller's own call" in theirs
