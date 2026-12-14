"""PRD v2 Phase 2 — Leads overview: every lead type on one ladder (New → Warm → Hot → Converted / Lost) and tags.
Only while the switch "lead_buckets_tags" is on (otherwise these pages don't exist)."""
from flask import Blueprint, abort, render_template, request, url_for

from ..db import get_db
from ..domain import buckets as BK
from ..domain import features as FT
from ..domain import tags as TG
from ..security import require

bp = Blueprint("leads", __name__, url_prefix="/leads")

LIST_SQL = {
    "seller": ("SELECT o.id, o.ref_code, o.stage, o.lead_temperature AS temp, c.full_name, c.phone_normalized AS phone, "
               "o.updated_at FROM opportunities o JOIN contacts c ON c.id = o.contact_id WHERE o.kind = 'seller' AND ",
               "o.stage", "o.lead_temperature"),
    "buyer": ("SELECT o.id, o.ref_code, o.stage, o.lead_temperature AS temp, c.full_name, c.phone_normalized AS phone, "
              "o.updated_at FROM opportunities o JOIN contacts c ON c.id = o.contact_id WHERE o.kind = 'buyer' AND ",
              "o.stage", "o.lead_temperature"),
    "academy": ("SELECT id, ref_code, stage, temperature AS temp, full_name, phone_normalized AS phone, updated_at "
                "FROM academy_leads WHERE ", "stage", "temperature"),
    "staff": ("SELECT id, ref_code, stage, temperature AS temp, full_name, phone_normalized AS phone, updated_at "
              "FROM staff_candidates WHERE ", "stage", "temperature"),
    "inquiry": ("SELECT id, ref_code, status AS stage, temperature AS temp, full_name, phone_normalized AS phone, "
                "updated_at FROM inquiries WHERE ", "status", "temperature"),
}


def _url(typ, rid):
    return {"seller": lambda: url_for("sellers.detail", opp_id=rid), "buyer": lambda: url_for("buyers.detail", opp_id=rid),
            "academy": lambda: url_for("academy.lead", lead_id=rid), "staff": lambda: url_for("staff.candidate", cid=rid),
            "inquiry": lambda: url_for("others.detail", iid=rid)}[typ]()


def _on(db):
    if not FT.is_on(db, "lead_buckets_tags"):
        abort(404)


@bp.route("/")
@require("crm.view")
def overview():
    db = get_db()
    _on(db)
    typ, bucket = request.args.get("type"), request.args.get("bucket")
    rows = []
    if typ in LIST_SQL and bucket in BK.LABEL:
        sql, sc, tc = LIST_SQL[typ]
        rows = db.all(sql + f"({BK.case_sql(typ, sc, tc)}) = ? ORDER BY 7 DESC LIMIT 200", (bucket,))
        for r in rows:
            r["url"] = _url(typ, r["id"])
    return render_template("leads/overview.html", grid=BK.overview(db), BUCKETS=BK.BUCKETS, rows=rows, typ=typ,
                           bucket=bucket, TYPE_LABEL=BK.TYPE_LABEL, tags=TG.all_tags(db))


@bp.route("/tags/<int:tag_id>")
@require("crm.view")
def tag(tag_id):
    db = get_db()
    _on(db)
    t = db.one("SELECT * FROM tags WHERE id = ?", (tag_id,))
    if not t:
        abort(404)
    return render_template("leads/tag.html", tag=t, rows=TG.tagged(db, tag_id), LABEL=BK.LABEL)
