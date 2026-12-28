"""Feed checks: is each health system's drop complete, on time and shaped like it was yesterday?

Each check compares a file against that same feed's own recent history, so nothing here is tuned
to one system. Checks that detect a lasting change (time zone, identifier format, columns) reset
their baseline after they fire, so a change is reported once, not every day after.
"""
from __future__ import annotations

import statistics
from datetime import date, timedelta
from zoneinfo import ZoneInfo

THRESH = {
    "volume_ratio": 0.40,   # file has under 40% of its usual event count
    "dup_share": 0.50,      # over half of a file's events were already loaded from an earlier file
    "hour_shift": 3.0,      # median clinic-local appointment hour moved 3+ hours
    "null_dob": 0.20,       # 20+ points more blank birth dates than usual
    "mrn_zero_drop": 0.50,  # share of identifiers with leading zeros fell 50+ points
    "min_rows": 5,
    "min_rows_tz": 8,
    "odd_hours": 0.25,      # and a quarter of starts fall outside 7am-7pm clinic time
    "min_history": 3,
}
# what each alert means for calling a referral lost on that day
BLOCKS_NEGATIVE_CALLS = {"stale_feed", "missing_batch", "schema_drift", "volume_drop"}


def _alert(system, day, kind, detail):
    return {"system": system, "day": day, "kind": kind, "detail": detail}


def run_checks(meta: dict, batches: list) -> list:
    alerts = []
    start = date.fromisoformat(meta["start"])
    days = meta["days"]
    for system, cfg in meta["systems"].items():
        mine = sorted([b for b in batches if b.system == system], key=lambda b: (b.day, b.resend_name))
        clinic = ZoneInfo(cfg.get("clinic_timezone", "UTC"))
        # 1. freshness: one file per day is expected
        have = {b.day for b in mine if not b.resend_name}
        missing = [d for d in range(days) if d not in have]
        tail = []
        for d in reversed(range(days)):
            if d in have:
                break
            tail.append(d)
        if tail:
            alerts.append(_alert(system, min(tail), "stale_feed",
                                 f"no file since day {min(tail) - 1}; {len(tail)} daily drops missing"))
        for d in missing:
            if d not in tail:
                alerts.append(_alert(system, d, "missing_batch", "daily drop missing"))
        seen_keys: set = set()
        hist = {"weekday": [], "weekend": []}
        hour_base, zero_base, null_base = [], [], []
        header0 = None
        for b in mine:
            n = len(b.events)
            # 2. duplicate delivery
            if n >= 3:
                dup = sum(e["event_key"] in seen_keys for e in b.events) / n
                if dup > THRESH["dup_share"]:
                    alerts.append(_alert(system, b.day, "duplicate_batch",
                                         f"{b.file}: {dup:.0%} of {n} events were already loaded"))
                    seen_keys.update(e["event_key"] for e in b.events)
                    continue  # a resent file says nothing about today's volume or shape
            seen_keys.update(e["event_key"] for e in b.events)
            # 3. columns changed
            if header0 is None:
                header0 = b.columns
            elif b.columns != header0:
                gone = [c for c in header0 if c not in b.columns]
                new = [c for c in b.columns if c not in header0]
                alerts.append(_alert(system, b.day, "schema_drift", f"{b.file}: missing {gone}, new {new}"))
                header0 = b.columns
            # 4. volume
            kind = "weekend" if (start + timedelta(days=b.day)).weekday() >= 5 else "weekday"
            past = hist[kind][-5:]
            if b.day > 0 and len(past) >= THRESH["min_history"]:
                base = statistics.median(past)
                if base >= THRESH["min_rows"] and n < THRESH["volume_ratio"] * base:
                    alerts.append(_alert(system, b.day, "volume_drop", f"{b.file}: {n} events vs usual {base:.0f}"))
            if b.day > 0:
                hist[kind].append(n)
            # 5. time zone: clinic-local hour of appointment starts
            hours = [e["start_utc"].astimezone(clinic).hour + e["start_utc"].astimezone(clinic).minute / 60
                     for e in b.events if e["start_utc"] is not None]
            if len(hours) >= THRESH["min_rows_tz"]:
                med = statistics.median(hours)
                odd = sum(h < 7 or h >= 19 for h in hours) / len(hours)
                pool = [h for hs in hour_base[-7:] for h in hs]
                if len(hour_base) >= THRESH["min_history"]:
                    usual = statistics.median(pool)
                    if abs(med - usual) >= THRESH["hour_shift"] and odd >= THRESH["odd_hours"]:
                        alerts.append(_alert(system, b.day, "tz_shift",
                                             f"{b.file}: median appt hour {med:.1f} vs usual {usual:.1f} clinic time, "
                                             f"{odd:.0%} outside 7am-7pm"))
                        hour_base = []
                hour_base.append(hours)
            # 6. identifier format
            mrns = [p["mrn_raw"] for p in b.patients if p["mrn_raw"]]
            if len(mrns) >= THRESH["min_rows"]:
                z = sum(m.startswith("0") for m in mrns) / len(mrns)
                if len(zero_base) >= 1 and statistics.median(zero_base[-7:]) - z >= THRESH["mrn_zero_drop"]:
                    alerts.append(_alert(system, b.day, "mrn_format",
                                         f"{b.file}: {z:.0%} of MRNs keep leading zeros vs usual "
                                         f"{statistics.median(zero_base[-7:]):.0%}"))
                    zero_base = []
                zero_base.append(z)
            # 7. blank birth dates
            pts = b.patients
            if len(pts) >= THRESH["min_rows"]:
                nd = sum(p["dob"] is None for p in pts) / len(pts)
                base = statistics.median(null_base[-7:]) if null_base else 0.0
                if nd - base >= THRESH["null_dob"]:
                    alerts.append(_alert(system, b.day, "null_spike",
                                         f"{b.file}: {nd:.0%} blank birth dates vs usual {base:.0%}"))
                else:
                    null_base.append(nd)
    return alerts


def unhealthy_days(alerts: list, days: int) -> dict:
    """system -> set of feed days on which a missing event can't be trusted to be really missing."""
    out: dict = {}
    for a in alerts:
        if a["kind"] not in BLOCKS_NEGATIVE_CALLS:
            continue
        s = out.setdefault(a["system"], set())
        if a["kind"] in ("stale_feed", "schema_drift"):
            s.update(range(a["day"], days))
        else:
            s.add(a["day"])
    return out
