"""nocracks command line.

    nocracks demo  WORLD [--seed N] [--quirks nicknames,hyphen_names,dob_swap]
    nocracks run   WORLD            load feeds, check them, link patients, build the mart
    nocracks feeds WORLD            what is wrong with each feed, and what that blocks
    nocracks lost  WORLD            referrals that never turned into a booking, with the evidence
    nocracks why   WORLD REFERRAL   one referral's trail: link, appointments, call
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import duckdb

from . import reconcile, synth

BLOCKS = {"stale_feed": "no negative calls for this system from that day on",
          "missing_batch": "no negative calls for referrals open on that day",
          "schema_drift": "status unreadable from that day on, no negative calls",
          "volume_drop": "partial file, no negative calls for referrals open on that day",
          "duplicate_batch": "nothing (events deduped by key)",
          "tz_shift": "appointment times from that day are suspect; statuses still used",
          "mrn_format": "nothing (identifiers normalized before linking)",
          "null_spike": "nothing for status; matching leans on name, phone, zip"}


def _db(world: Path) -> Path:
    return Path(world) / "nocracks.duckdb"


def _con(world: Path, fresh: bool = False):
    db = _db(world)
    if fresh or not db.exists():
        if db.exists():
            db.unlink()
        reconcile.run(world, str(db)).close()
    return duckdb.connect(str(db), read_only=True)


def cmd_demo(a):
    quirks = set(q for q in (a.quirks or "").split(",") if q)
    w = synth.make_world(a.seed, quirks=quirks, n_faults=a.faults)
    synth.write_world(w, Path(a.world))
    if _db(Path(a.world)).exists():
        _db(Path(a.world)).unlink()
    n = sum(1 for _ in (Path(a.world) / "ehr").rglob("*.*"))
    print(f"wrote {len(w.referrals)} synthetic referrals and {n} EHR feed files "
          f"(HL7 v2, FHIR JSON, CSV) to {a.world}")


def cmd_run(a):
    con = _con(Path(a.world), fresh=True)
    total = con.execute("SELECT COUNT(*) FROM referral_status").fetchone()[0]
    print(f"{total} referrals reconciled against 3 EHR feeds\n")
    print(f"{'outcome':<24}{'count':>6}")
    for o, n in con.execute("SELECT outcome, COUNT(*) FROM referral_status GROUP BY 1 ORDER BY 2 DESC").fetchall():
        print(f"{o:<24}{n:>6}")
    stale = con.execute("SELECT COUNT(*) FROM referral_status WHERE stale_app_status").fetchone()[0]
    nal = con.execute("SELECT COUNT(*) FROM feed_alerts").fetchone()[0]
    print(f"\napp says 'scheduled' but the EHR disagrees: {stale}")
    print(f"feed alerts: {nal}  (nocracks feeds)")


def cmd_feeds(a):
    con = _con(Path(a.world))
    rows = con.execute("SELECT system, day, kind, detail FROM feed_alerts ORDER BY system, day").fetchall()
    if not rows:
        print("all feeds look normal")
    for s, d, k, det in rows:
        print(f"{s:<10} day {d:>2}  {k:<16} {det}")
        print(f"{'':<10}         blocks: {BLOCKS.get(k, '?')}")
    held = con.execute("SELECT receiving_system, COUNT(*) FROM referral_status WHERE outcome='unknown_feed_issue' "
                       "GROUP BY 1 ORDER BY 1").fetchall()
    for s, n in held:
        print(f"held back on {s}: {n} referrals not called lost/cancelled until the feed is fixed")


def cmd_lost(a):
    con = _con(Path(a.world))
    rows = con.execute("""SELECT s.referral_id, s.receiving_system, s.age_days, s.app_status, r.service, l.status, l.why
                          FROM referral_status s JOIN referrals r USING (referral_id) JOIN links l USING (referral_id)
                          WHERE s.outcome = 'never_scheduled' ORDER BY s.age_days DESC, 1""").fetchall()
    print(f"{len(rows)} referrals with no booking 7+ days after intake, on feeds that were healthy the whole time\n")
    for rid, s, age, app, svc, ls, why in rows[: a.limit]:
        pt = "patient not in this EHR" if ls == "unmatched" else f"patient linked ({why})"
        flag = "  <- app still says scheduled" if app == "scheduled" else ""
        print(f"{rid}  {s:<10} {age:>2}d  {svc:<22} app: {app}{flag}")
        print(f"{'':<12}{pt}; no appointment after intake")
    if len(rows) > a.limit:
        print(f"... {len(rows) - a.limit} more")


def cmd_why(a):
    con = _con(Path(a.world))
    r = con.execute("""SELECT s.referral_id, s.receiving_system, r.received_at, r.service, s.app_status, l.status, l.mrn,
                              l.why, s.raw_outcome, s.outcome
                       FROM referral_status s JOIN referrals r USING (referral_id) JOIN links l USING (referral_id)
                       WHERE s.referral_id = ?""", [a.referral]).fetchone()
    if not r:
        sys.exit(f"no referral {a.referral}")
    rid, sysn, recv, svc, app, ls, mrn, why, raw, out = r
    print(f"{rid}: {svc} to {sysn}, received {recv:%Y-%m-%d %H:%M} UTC, app status '{app}'")
    print(f"link: {ls}" + (f" to MRN {mrn}" if mrn else "") + f" ({why})")
    appts = con.execute("""SELECT appt_id, status, start_utc, updated_utc, file FROM stg_events
                           WHERE system = ? AND mrn = ? AND status IS NOT NULL ORDER BY updated_utc""", [sysn, mrn]).fetchall() if mrn else []
    for ap, st, start, upd, f in appts:
        print(f"  {upd:%m-%d %H:%M}  {ap:<12} {st:<10} appt {start:%m-%d %H:%M} UTC   from {f}")
    if not appts:
        print("  no appointment events for this patient in the feed")
    starts = {}
    for ap, st, start, upd, f in appts:
        starts.setdefault(ap, []).append((start, f))
    for ap, xs in starts.items():
        hrs = {round((s - xs[0][0]).total_seconds() / 3600, 1) for s, _ in xs}
        if len(hrs) > 1:
            moved = max(abs(h) for h in hrs)
            print(f"  careful: {ap} start time moves {moved:g}h between files ({xs[0][1]} vs {xs[-1][1]}); "
                  f"check that feed's time zone")
    print(f"call: {out}" + (f" (would be {raw}, but the feed was unhealthy after intake)" if out != raw else ""))


def main(argv=None):
    p = argparse.ArgumentParser(prog="nocracks", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo"); d.add_argument("world"); d.add_argument("--seed", type=int, default=7); d.add_argument("--quirks"); d.add_argument("--faults", type=int, default=2)
    for name in ("run", "feeds"):
        s = sub.add_parser(name); s.add_argument("world")
    l = sub.add_parser("lost"); l.add_argument("world"); l.add_argument("--limit", type=int, default=8)
    w = sub.add_parser("why"); w.add_argument("world"); w.add_argument("referral")
    a = p.parse_args(argv)
    {"demo": cmd_demo, "run": cmd_run, "feeds": cmd_feeds, "lost": cmd_lost, "why": cmd_why}[a.cmd](a)


if __name__ == "__main__":
    main()
