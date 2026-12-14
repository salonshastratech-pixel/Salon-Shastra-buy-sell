"""PRD v2 Phase 2 — one simple ladder for every kind of lead: New → Warm → Hot → Converted / Lost.

Worked out from each module's own stage and hot / warm / cold mark; nothing is stored and no stage is replaced, so the
detailed stages keep working exactly as before. Switch "lead_buckets_tags" shows it (off by default).
"""
from __future__ import annotations

BUCKETS = [("new", "New", "Not talked to yet"), ("warm", "Warm", "In conversation"),
           ("hot", "Hot", "Marked hot, or close to a decision"), ("converted", "Converted", "Won / enrolled / placed"),
           ("lost", "Lost", "Not interested, not a fit, or closed")]
LABEL = {k: lab for k, lab, _w in BUCKETS}

# per type: (stages meaning converted, lost, hot, not-talked-yet)
RULES = {
    "seller": ({"closed_won"}, {"unqualified", "withdrawn", "closed_lost", "do_not_contact"},
               {"listing_approved", "active_matching", "negotiation", "handover"}, {"new", "contact_attempted"}),
    "buyer": ({"closed_won"}, {"unqualified", "closed_lost", "do_not_contact"},
              {"qualified_shortlist", "shortlist_shared", "viewing_offer", "transaction"}, {"new", "contact_attempted"}),
    "academy": ({"enrolled"}, {"lost"}, {"visit_booked", "visited", "slot_booked"}, {"new", "attempting"}),
    "staff": ({"placed"}, {"not_fit"}, {"interview", "approved", "proposed"}, {"new", "attempting"}),
    "inquiry": ({"placed", "sorted", "enrolled"}, {"not_suitable", "not_interested", "closed"}, {"interview", "demo"},
                {"new"}),
}
TABLES = {  # type: (table, stage column, temperature column, extra WHERE)
    "seller": ("opportunities", "stage", "lead_temperature", "kind = 'seller'"),
    "buyer": ("opportunities", "stage", "lead_temperature", "kind = 'buyer'"),
    "academy": ("academy_leads", "stage", "temperature", "1 = 1"),
    "staff": ("staff_candidates", "stage", "temperature", "1 = 1"),
    "inquiry": ("inquiries", "status", "temperature", "1 = 1"),
}
TYPE_LABEL = {"seller": "Salon owners", "buyer": "Buyers", "academy": "Academy", "staff": "Jobs", "inquiry": "Others / to sort"}


def bucket(typ: str, stage: str | None, temp: str | None) -> str | None:
    """The bucket of one record (None for a record that was moved to another module)."""
    if typ not in RULES or stage == "moved":
        return None
    won, lost, hot, fresh = RULES[typ]
    if stage in won:
        return "converted"
    if stage in lost:
        return "lost"
    if temp == "hot" or stage in hot:
        return "hot"
    if temp == "warm" or stage not in fresh:
        return "warm"
    return "new"


def _q(xs) -> str:
    return "(" + ",".join("'" + x + "'" for x in sorted(xs)) + ")"


def case_sql(typ: str, stage_col: str, temp_col: str) -> str:
    """The same rules as bucket(), as SQL (for counts and lists)."""
    won, lost, hot, fresh = RULES[typ]
    return (f"CASE WHEN {stage_col} = 'moved' THEN NULL WHEN {stage_col} IN {_q(won)} THEN 'converted' "
            f"WHEN {stage_col} IN {_q(lost)} THEN 'lost' WHEN {temp_col} = 'hot' OR {stage_col} IN {_q(hot)} THEN 'hot' "
            f"WHEN {temp_col} = 'warm' OR {stage_col} NOT IN {_q(fresh)} THEN 'warm' ELSE 'new' END")


def type_of(etype: str, kind: str | None = None) -> str | None:
    """Lead-card record → bucket type."""
    if etype == "opportunity":
        return "buyer" if (kind or "").lower() == "buyer" else "seller"
    return {"academy_lead": "academy", "staff_candidate": "staff", "inquiry": "inquiry"}.get(etype)


def overview(db) -> list[dict]:
    """Counts per lead type and bucket."""
    out = []
    for typ, (table, sc, tc, where) in TABLES.items():
        rows = db.all(f"SELECT {case_sql(typ, sc, tc)} AS b, COUNT(*) AS n FROM {table} WHERE {where} GROUP BY 1")
        counts = {r["b"]: r["n"] for r in rows if r["b"]}
        out.append({"type": typ, "label": TYPE_LABEL[typ], "counts": counts, "total": sum(counts.values())})
    return out
