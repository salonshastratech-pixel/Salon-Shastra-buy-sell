"""The team's own working sheets: Meta lead tabs the team types remarks into (newest lead above the header, remarks
under a column the export calls "id"), tabs named after the person who works them, renamed / new tabs on a connected
sheet, a "Salon Owner/Buyer" column, and remarks typed later reaching the record on the next 10-minute check.
Fake people and 9300xxxxxx numbers only."""
import io

from conftest import user
from openpyxl import Workbook

from teamos.domain import connected_sheets as CS
from teamos.domain import sheet_sync as SS

META = ["created_time", "ad_id", "ad_name", "adset_id", "adset_name", "campaign_id", "campaign_name", "form_id",
        "form_name", "is_organic", "platform", "which_of_the_following_best_describes_you?", "full_name",
        "phone_number", "city", "company_name", "inbox_url", "lead_status"]


def _book(tabs: dict) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in tabs.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _lead(n, name, phone, describes="i_own_a_salon__", remark=""):
    return [f"l:10000{n}", f"2026-12-0{n}T03:11:21-05:00", "ag:1", "Struggling", "as:1", "S", "c:1", "S", "f:1",
            "Struggling Salon owners", "false", "fb", describes, name, f"p:+91{phone}", "Hyderabad", "Glow", "",
            "CREATED", remark]


def _team_tab(remark_for_two=""):
    """The export's shape: newest lead in row 1 with a copy of the header to its right; header in row 2 with a blank
    first cell and "id" over the team's remarks column."""
    return [
        _lead(4, "Newest Neha", "9300880001")[:19] + ["id"] + META,
        [" "] + META + ["id"],
        _lead(1, "Old Omkar", "9300880002", remark="not answering sent whats app msg"),
        _lead(2, "Busy Bala", "9300880003", remark=remark_for_two),
        _lead(3, "Opener Ojas", "9300880004", describes="i_am_planning_to_open_a_new_salon"),
    ]


def test_meta_tab_reads_the_lead_above_the_header_and_the_remarks(app, db):
    book = _book({"Struggling Salons - SHAHEEN": _team_tab("call back monday")})
    _b, tabs, raw = SS._tab_pass("New Salon Enquiry.xlsx", book)
    assert tabs[0]["kind"] == "seller" and tabs[0]["mapping"].get("Remarks") == "notes"
    names = [x["canon"]["full_name"] for x in raw]
    assert names == ["Newest Neha", "Old Omkar", "Busy Bala", "Opener Ojas"]
    assert any("not answering sent whats app msg" in n for n in raw[1]["notes"])
    assert not any("created_time" in n for x in raw for n in x["notes"])        # the header copy is not a remark


def test_new_leads_go_to_the_person_the_tab_is_named_after_on_their_side(app, db):
    admin = user(db, "admin@t.test")
    shaheen, harika = user(db, "seller@t.test"), user(db, "buyer@t.test")
    book = _book({"Struggling Salons - SHAHEEN": _team_tab()})
    with app.test_request_context():
        iid = SS.create_import(db, admin, "New Salon Enquiry.xlsx", book)
        SS.commit(db, admin, iid)
    own = lambda ph: db.one("SELECT o.kind, o.primary_owner_id FROM opportunities o JOIN contacts c ON "  # noqa: E731
                            "c.id = o.contact_id WHERE c.phone_normalized = ?", ("+91" + ph,))
    assert own("9300880001") == {"kind": "seller", "primary_owner_id": shaheen["id"]}
    assert own("9300880002")["primary_owner_id"] == shaheen["id"]
    assert own("9300880004") == {"kind": "buyer", "primary_owner_id": harika["id"]}   # an opener: Harika's side
    assert SS.tab_owner(db, "Harika-Investors", None, "buyer") == harika["id"]
    assert SS.tab_owner(db, "Sheet2", "New Salon Enquiry") is None


def test_salon_owner_buyer_column_decides_the_side(app, db):
    book = _book({"Harika-Investors": [
        ["Date", "Name", "Number", "Salon Owner/Buyer", "Lead Type", "call status", "Remarks"],
        ["2026-11-24", "Owner Usha", "9300880011", "Salon owner", "", "connected", "need staff"],
        ["2026-11-24", "Buyer Bhanu", "9300880012", "Buyer/investor", "", "connected", "15 lakhs budget"],
        ["2026-11-24", "Form Fathima", "9300880013", "", "i_own_a_salon__", "connected", "wants growth help"],
    ]})
    with app.test_request_context():
        p = SS.plan_many(db, [("Pilot.xlsx", book)])
    kinds = {r["canon"]["full_name"]: r["kind"] for r in p["rows"]}
    assert kinds == {"Owner Usha": "seller", "Buyer Bhanu": "buyer", "Form Fathima": "seller"}


def test_renamed_and_new_tabs_still_come_in():
    pick = {"pick": ["Struggling Salons"], "seen": ["Struggling Salons", "Sheet1", "whats apptext"]}
    assert SS.tab_selected(pick, "Struggling Salons")
    assert SS.tab_selected(pick, "buyers/investors 2 - HARIKA")             # new since the tabs were ticked
    assert not SS.tab_selected(pick, "whats apptext ")                      # unticked then: stays out
    assert SS.tab_selected(["buyers/invstors 1 - HARIKA"], "buyersinvstors 1 - HARIKA")   # the export drops "/"
    assert not SS.tab_selected(["Sheet1"], "Sheet2") and SS.tab_selected(None, "x")


def test_remarks_typed_later_reach_the_record_on_the_next_check(app, db, monkeypatch):
    admin = user(db, "admin@t.test")
    data = {"b": _book({"Struggling Salons - SHAHEEN": _team_tab()})}
    monkeypatch.setattr(CS, "fetch", lambda u: ("New Salon Enquiry.xlsx", data["b"]))
    sid = CS.add(db, admin, "Meta ad leads", "https://docs.google.com/spreadsheets/d/" + "M" * 30, auto=True)
    with app.test_request_context():
        assert "new lead(s) added" in CS.check(db, db.one("SELECT * FROM connected_sheets WHERE id = ?", (sid,)))
        data["b"] = _book({"Struggling Salons - SHAHEEN": _team_tab("visited the salon, wants a proposal")})
        res = CS.check(db, db.one("SELECT * FROM connected_sheets WHERE id = ?", (sid,)))
    assert "no new people" in res and "updated" in res
    opp = db.scalar("SELECT o.id FROM opportunities o JOIN contacts c ON c.id = o.contact_id "
                    "WHERE c.phone_normalized = '+919300880003'")
    bodies = " ".join(r["body"] or "" for r in db.all(
        "SELECT body FROM activities WHERE entity_type = 'opportunity' AND entity_id = ?", (opp,)))
    assert "visited the salon, wants a proposal" in bodies


def test_two_checks_at_once_never_make_the_same_person_twice(app, db, monkeypatch):
    admin = user(db, "admin@t.test")
    book = _book({"Struggling Salons - SHAHEEN": _team_tab()})
    with app.test_request_context():
        a = SS.create_import(db, admin, "New Salon Enquiry.xlsx", book)
        b = SS.create_import(db, admin, "New Salon Enquiry.xlsx", book)      # planned before either was saved
        SS.commit(db, admin, a)
        SS.commit(db, admin, b)
    assert db.scalar("SELECT COUNT(*) FROM opportunities o JOIN contacts c ON c.id = o.contact_id "
                     "WHERE c.phone_normalized = '+919300880001'") == 1
    assert db.scalar("SELECT COUNT(*) FROM opportunities") == 4
    # and only one worker checks the sheets at a time
    assert CS._lock(db) and not CS._lock(db)
    assert CS.check_all(db) == "a check is already running"
    CS._unlock(db)
    assert CS._lock(db)


def test_a_sheet_whose_cells_did_not_change_is_not_imported_again(app, db):
    """Google stamps each download with a new time; the same cells must not make a new import every 10 minutes."""
    import io
    from openpyxl import Workbook
    from teamos.domain import connected_sheets as CS

    def book(stamp):
        wb = Workbook()
        ws = wb.active
        ws.title = "Leads"
        ws.append(["Name", "Phone", "Remarks"])
        ws.append(["Test Owner", "9300000123", "call back"])
        wb.properties.modified = __import__("datetime").datetime(2026, 1, 1, 0, stamp)
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()
    admin = db.one("SELECT * FROM users WHERE role = 'super_admin' ORDER BY id LIMIT 1")
    sid = db.insert("connected_sheets", {"name": "T", "url": "https://docs.google.com/spreadsheets/d/x", "sheet_key": "x",
                                         "active": 1, "auto_import": 1, "created_by": admin["id"],
                                         "created_at": "2026-01-01T00:00:00Z"})
    with app.test_request_context():
        for stamp in (1, 2, 3):
            sheet = db.one("SELECT * FROM connected_sheets WHERE id = ?", (sid,))
            CS.check(db, sheet, admin, fetcher=lambda url, s=stamp: ("t.xlsx", book(s)))
    n = db.scalar("SELECT COUNT(*) FROM sheet_imports")
    assert n <= 2          # the first import (and at most one sync of known people), never one per check
    assert "No change" in db.scalar("SELECT last_result FROM connected_sheets WHERE id = ?", (sid,))
