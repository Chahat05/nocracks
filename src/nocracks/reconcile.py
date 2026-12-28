"""Load a world into DuckDB, run the feed checks and patient matching, then build the status mart."""
from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import duckdb

from . import ingest, match, monitors

SQL = Path(__file__).resolve().parent / "referral_status.sql"
LOST_AFTER_DAYS = 7


def run(world: Path, db: str = ":memory:") -> duckdb.DuckDBPyConnection:
    meta, referrals, batches = ingest.load_world(world)
    alerts = monitors.run_checks(meta, batches)
    unhealthy = monitors.unhealthy_days(alerts, meta["days"])
    index = match.build_index(batches)
    con = duckdb.connect(db)
    con.execute("SET TimeZone='UTC'")
    start = datetime.combine(date.fromisoformat(meta["start"]), datetime.min.time(), timezone.utc)
    con.execute("CREATE OR REPLACE TABLE run_meta AS SELECT ?::TIMESTAMPTZ AS as_of, ?::TIMESTAMPTZ AS start_ts, "
                "?::INTEGER AS lost_after_days", [datetime.fromisoformat(meta["as_of"]), start, LOST_AFTER_DAYS])
    con.execute("CREATE OR REPLACE TABLE referrals (referral_id VARCHAR, received_at TIMESTAMPTZ, receiving_system VARCHAR,"
                " service VARCHAR, app_status VARCHAR, fax_first VARCHAR, fax_last VARCHAR, fax_dob DATE, fax_mrn VARCHAR)")
    con.executemany("INSERT INTO referrals VALUES (?,?,?,?,?,?,?,?,?)", [
        (r["referral_id"], datetime.fromisoformat(r["received_at"]), r["receiving_system"], r["service"], r["app_status"],
         r["patient"].get("first"), r["patient"].get("last"), r["patient"].get("dob"), r["patient"].get("mrn"))
        for r in referrals])
    links = [(r["referral_id"], *(lambda l: (l["mrn"], l["status"], l["score"], l["why"]))(match.link(r, index)))
             for r in referrals]
    con.execute("CREATE OR REPLACE TABLE links (referral_id VARCHAR, mrn VARCHAR, status VARCHAR, score DOUBLE, why VARCHAR)")
    con.executemany("INSERT INTO links VALUES (?,?,?,?,?)", links)
    con.execute("CREATE OR REPLACE TABLE stg_events (system VARCHAR, appt_id VARCHAR, mrn VARCHAR, status VARCHAR,"
                " start_utc TIMESTAMPTZ, updated_utc TIMESTAMPTZ, service VARCHAR, file VARCHAR, day INTEGER, event_key VARCHAR)")
    rows = [(e["system"], e["appt_id"], e["mrn"], e["status"], e["start_utc"], e["updated_utc"], e["service"], e["file"],
             e["day"], e["event_key"]) for b in batches for e in b.events]
    if rows:
        con.executemany("INSERT INTO stg_events VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    con.execute("CREATE OR REPLACE TABLE feed_alerts (system VARCHAR, day INTEGER, kind VARCHAR, detail VARCHAR)")
    if alerts:
        con.executemany("INSERT INTO feed_alerts VALUES (?,?,?,?)", [(a["system"], a["day"], a["kind"], a["detail"]) for a in alerts])
    con.execute("CREATE OR REPLACE TABLE feed_unhealthy (system VARCHAR, day INTEGER)")
    uh = [(s, d) for s, ds in unhealthy.items() for d in sorted(ds)]
    if uh:
        con.executemany("INSERT INTO feed_unhealthy VALUES (?,?)", uh)
    con.execute("CREATE OR REPLACE TABLE stg_batches (system VARCHAR, file VARCHAR, day INTEGER, n_events INTEGER,"
                " n_patients INTEGER, parse_errors INTEGER, null_status INTEGER)")
    con.executemany("INSERT INTO stg_batches VALUES (?,?,?,?,?,?,?)", [
        (b.system, b.file, b.day, len(b.events), len(b.patients), b.parse_errors, sum(e["status"] is None for e in b.events))
        for b in batches])
    for stmt in SQL.read_text().split(";\n"):
        body = "\n".join(l for l in stmt.splitlines() if not l.strip().startswith("--")).strip()
        if body:
            con.execute(body)
    return con
