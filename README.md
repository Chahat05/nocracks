# nocracks

Did every referral actually turn into a visit?

A referral gets faxed in, intake reads it, and the app marks it done. Whether the patient was ever
booked, seen, cancelled or simply forgotten lives in the receiving health system's EHR, which every
system sends in its own format, on its own schedule, with its own bugs. nocracks joins the two:
it loads each system's daily feed drop, checks the feed itself, links the fax demographics to the
right EHR patient, and calls each referral `seen`, `booked`, `no_show`, `cancelled_not_rebooked`,
`never_scheduled` or `pending`, with the evidence behind the call.

The rule it is built around: **a referral is never called lost while the feed that would show
otherwise is broken.** A stale feed, a renamed status column or a half-empty file makes missing
appointments look like lost patients. nocracks holds those referrals back as `unknown_feed_issue`
and says which file to fix, instead of sending a team chasing patients who were seen last week.

Everything here runs on generated data. No real patient, provider or health system is involved.

![demo](docs/demo.gif)

## What it does

- **Three wire formats, one shape.** HL7 v2 pipe messages (SIU scheduling, ADT arrivals, local
  times with no offset), FHIR-style JSON bundles (Patient + Appointment, UTC), and a nightly CSV
  export (`LAST, FIRST`, MM/DD/YYYY, local time). Each parses into the same patient and
  appointment-event rows, with times in UTC. A row whose status column can't be found is kept with
  status `NULL`, never mapped to a default.
- **Feed checks against each feed's own history.** Missing days and a feed that went quiet,
  a file resent under a new name, columns renamed, a partial file (volume vs the same weekday/weekend
  median), appointment times that jumped hours in clinic time (a time zone bug), identifiers that lost
  their leading zeros, and a spike in blank birth dates. Checks for lasting changes reset their
  baseline after firing, so a change is reported once.
- **Patient linking that prefers asking over guessing.** MRN when the referral carries one and the
  name or DOB agrees. Otherwise a score over DOB (partial credit for a wrong year digit or swapped
  day/month), Jaro-Winkler on names (fax read errors, swapped name fields, nicknames, one half of a
  hyphenated surname), phone and zip. A link needs a clear winner; close calls and an MRN that
  points at someone else go to a review queue.
- **A status mart in SQL.** `src/nocracks/referral_status.sql` dedupes events across resent files
  with `QUALIFY ROW_NUMBER()`, ties appointments to referrals by patient and first-seen time, and
  makes the call. It runs on DuckDB here and is written in syntax Snowflake also accepts; it has not
  been run on a Snowflake account.
- **Stale app status.** Flags referrals the app still shows as scheduled while the EHR shows a
  cancellation, a no-show or nothing at all.

## Try it

```bash
pip install -e .            # needs Python 3.10+ and duckdb
nocracks demo worlds/demo   # 360 referrals, 3 weeks of daily drops from 3 EHRs, 2 planted feed faults
nocracks run worlds/demo
nocracks feeds worlds/demo
nocracks lost worlds/demo
nocracks why worlds/demo R0070006
```

`run` writes `worlds/demo/nocracks.duckdb` with `stg_events`, `int_appointment`,
`int_referral_appt`, `referral_status`, `feed_alerts`, `links` and `stg_batches`, so the mart can be
queried directly.

## How well it works

Measured on generated worlds where the generator knows the truth (what really happened to each
referral, which EHR patient it really is, which faults were planted where). Each world has 360
referrals, ~160 unrelated patients per EHR, look-alikes (same surname and DOB, or same name and a
different DOB), fax read errors, and 4 planted feed faults. Rules were frozen before each held-out
set was generated (hashes in `eval/FREEZE.md`) and first runs are kept as they came out
(`eval/*_first_run.json`).

| set | worlds | lost referrals called | of those, right | lost held back (broken feed) | link precision / recall | feed faults caught | false alarms |
|---|---|---|---|---|---|---|---|
| dev (tuned on) | 5 | 191 | 191 | 187 | 100% / 99.9% | 18/18 | 0 |
| held-out 1, first run | 5 | 253 | 252 | 151 | 100% / 97.7% | 20/20 (1 a day late) | 0 |
| held-out 2, first run | 5 | 170 | 170 | 211 | 100% / 99.7% | 19/19 (1 a day late) | 1 |

Held-out 1 added quirks the dev set never had: nicknames the matcher's table doesn't know (the
generator knows about twice as many), hyphenated surnames with only one half on the fax, and
swapped day/month birth dates. Its first run sent 36 referrals to review instead of 8, and made one
wrong lost call: a patient with a hyphenated surname, an unknown nickname and a swapped DOB scored
just under the review line and was treated as not in the EHR. The round 1 fixes (compare each half
of a hyphenated surname, link a clear winner even at a lower score, widen the review band) were
frozen before held-out 2 was generated.

## Limits, plainly

- **The same person wrote the generator and the checks.** Real feeds will break in ways this
  generator doesn't. The held-out sets catch overfitting to seeds, not to my own imagination.
- **It holds back a lot.** In held-out 2, 211 of 381 lost referrals were not called because their
  feed had a stale period, a renamed column or a partial file after intake. That is the intended
  behavior, but it means a broken feed needs fixing before the list is complete.
- **Positive calls are not held back yet.** Held-out 2 made 2 wrong calls (99.7% accuracy when it
  called): both were `booked` where the cancellation sat in data the feed never delivered. Next
  fix: treat `booked` as unconfirmed while the feed is unhealthy.
- **One alert was a false alarm** (a quiet last day read as a partial file), and the time zone check
  needs at least 8 appointments in a file to judge.
- Not tested on real HL7 or FHIR from a real EHR, not run on Snowflake, no orchestration
  (Airflow/Dagster) wiring yet. Linking is O(referrals x patients) per system with no blocking keys.

## Layout

```
src/nocracks/synth.py      world generator (referrals, 3 EHR formats, planted faults, truth)
src/nocracks/ingest.py     HL7 v2 / FHIR JSON / CSV parsers into one shape
src/nocracks/monitors.py   feed checks and what each one blocks
src/nocracks/match.py      fax demographics to EHR patient linking
src/nocracks/referral_status.sql   the status mart
src/nocracks/reconcile.py  load into DuckDB, run checks, links and mart
eval/                      run_eval.py, FREEZE.md, REPORT.md, first-run results
tests/                     pytest
```

MIT license. Built as a weekend project; not affiliated with any company.
