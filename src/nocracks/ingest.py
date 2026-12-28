"""Parse each health system's feed drop into one canonical shape.

Three wire formats, one output: patient rows, appointment event rows and per-file stats that the
feed checks read. Nothing is guessed: a row whose status column can't be found is kept with
status None and counted, never mapped to a default.
"""
from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UTC = timezone.utc
EXPECTED_CSV = ["PAT_MRN", "PAT_NAME", "BIRTH_DT", "PHONE", "ZIP", "APPT_ID", "APPT_DTTM", "APPT_STATUS", "DEPT",
                "UPDATED_DTTM"]
HL7_STATUS = {"Booked": "booked", "Cancelled": "cancelled", "Noshow": "noshow"}
FHIR_STATUS = {"booked": "booked", "cancelled": "cancelled", "noshow": "noshow", "fulfilled": "arrived"}
CSV_STATUS = {"SCH": "booked", "CAN": "cancelled", "NOS": "noshow", "ARR": "arrived"}


def norm_mrn(m: str | None) -> str | None:
    if not m:
        return None
    d = re.sub(r"\D", "", m).lstrip("0")
    return d or None


def norm_phone(p: str | None) -> str | None:
    if not p:
        return None
    d = re.sub(r"\D", "", p)
    return d[-10:] if len(d) >= 10 else None


@dataclass
class Batch:
    system: str
    file: str
    day: int
    resend_name: bool
    columns: tuple
    patients: list = field(default_factory=list)
    events: list = field(default_factory=list)
    parse_errors: int = 0


def _file_day(name: str, start: date) -> int:
    stamp = re.match(r"(\d{8})", name).group(1)
    return (datetime.strptime(stamp, "%Y%m%d").date() - start).days


def _pt(system, mrn, last, first, dob, phone, zip_, b: Batch):
    row = {"system": system, "mrn_raw": mrn, "mrn": norm_mrn(mrn), "last": (last or "").strip().upper(),
           "first": (first or "").strip().upper(), "dob": dob, "phone": norm_phone(phone), "zip": zip_ or None,
           "file": b.file, "day": b.day}
    b.patients.append(row)
    return row


def _ev(system, appt, mrn, status, start, updated, service, b: Batch):
    b.events.append({"system": system, "appt_id": appt, "mrn": norm_mrn(mrn), "status": status,
                     "start_utc": start, "updated_utc": updated, "service": (service or "").lower() or None,
                     "file": b.file, "day": b.day,
                     "event_key": f"{system}|{appt}|{status}|{updated.isoformat() if updated else ''}"})


def parse_hl7(path: Path, system: str, tz: str, start: date) -> Batch:
    z = ZoneInfo(tz)
    b = Batch(system, path.name, _file_day(path.name, start), "resend" in path.name, ("hl7",))
    ts = lambda s: datetime.strptime(s, "%Y%m%d%H%M").replace(tzinfo=z).astimezone(UTC) if s else None
    for msg in path.read_bytes().decode().split("\n\n"):
        if not msg.strip():
            continue
        try:
            seg = {s.split("|")[0]: s.split("|") for s in msg.strip().split("\r")}
            msh, pid = seg["MSH"], seg["PID"]
            trig = msh[8]
            last, _, first = pid[5].partition("^")
            dob = datetime.strptime(pid[7], "%Y%m%d").date() if pid[7] else None
            zip_ = pid[11].split("^")[4] if len(pid) > 11 and pid[11].count("^") >= 4 else None
            mrn = pid[3].split("^")[0]
            _pt(system, mrn, last, first, dob, pid[13] if len(pid) > 13 else None, zip_, b)
            if trig.startswith("SIU"):
                sch = seg["SCH"]
                _ev(system, sch[1], mrn, HL7_STATUS.get(sch[25]), ts(sch[11].split("^")[3]), ts(msh[6]), sch[7], b)
            elif trig == "ADT^A04" and "PV1" in seg:
                pv1 = seg["PV1"]
                _ev(system, pv1[19], mrn, "arrived", ts(pv1[44]), ts(msh[6]), None, b)
        except (KeyError, IndexError, ValueError):
            b.parse_errors += 1
    return b


def _fhir_ts(s):
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)


def parse_fhir(path: Path, system: str, start: date) -> Batch:
    b = Batch(system, path.name, _file_day(path.name, start), "resend" in path.name, ("fhir",))
    bundle = json.loads(path.read_text())
    pts = {}
    for e in bundle.get("entry", []):
        r = e["resource"]
        if r["resourceType"] == "Patient":
            name = (r.get("name") or [{}])[0]
            mrn = (r.get("identifier") or [{}])[0].get("value")
            dob = date.fromisoformat(r["birthDate"]) if r.get("birthDate") else None
            phone = next((t["value"] for t in r.get("telecom", []) if t.get("system") == "phone"), None)
            zip_ = (r.get("address") or [{}])[0].get("postalCode")
            pts[r["id"]] = mrn
            _pt(system, mrn, name.get("family"), (name.get("given") or [""])[0], dob, phone, zip_, b)
    for e in bundle.get("entry", []):
        r = e["resource"]
        if r["resourceType"] != "Appointment":
            continue
        try:
            ref = r["participant"][0]["actor"]["reference"].split("/")[1]
            _ev(system, r["id"], pts.get(ref), FHIR_STATUS.get(r.get("status")), _fhir_ts(r.get("start")),
                _fhir_ts(r.get("meta", {}).get("lastUpdated")), (r.get("serviceType") or [{}])[0].get("text"), b)
        except (KeyError, IndexError, ValueError):
            b.parse_errors += 1
    return b


def parse_csv(path: Path, system: str, tz: str, start: date) -> Batch:
    z = ZoneInfo(tz)
    with open(path, newline="") as f:
        rows = list(csv.reader(f))
    header = tuple(rows[0]) if rows else ()
    b = Batch(system, path.name, _file_day(path.name, start), "resend" in path.name, header)
    idx = {c: i for i, c in enumerate(header)}
    get = lambda row, c: row[idx[c]] if c in idx and idx[c] < len(row) else ""
    ts = lambda s: datetime.strptime(s, "%m/%d/%Y %H:%M").replace(tzinfo=z).astimezone(UTC) if s else None
    for row in rows[1:]:
        try:
            last, _, first = get(row, "PAT_NAME").partition(",")
            dob = datetime.strptime(get(row, "BIRTH_DT"), "%m/%d/%Y").date() if get(row, "BIRTH_DT") else None
            mrn = get(row, "PAT_MRN")
            _pt(system, mrn, last, first, dob, get(row, "PHONE"), get(row, "ZIP"), b)
            if get(row, "APPT_ID"):
                status = CSV_STATUS.get(get(row, "APPT_STATUS")) if "APPT_STATUS" in idx else None
                _ev(system, get(row, "APPT_ID"), mrn, status, ts(get(row, "APPT_DTTM")), ts(get(row, "UPDATED_DTTM")),
                    get(row, "DEPT"), b)
        except (ValueError, IndexError):
            b.parse_errors += 1
    return b


def load_world(world: Path):
    world = Path(world)
    meta = json.loads((world / "world.json").read_text())
    start = date.fromisoformat(meta["start"])
    referrals = [json.loads(l) for l in (world / "app" / "referrals.jsonl").read_text().splitlines() if l.strip()]
    batches = []
    for system, cfg in meta["systems"].items():
        for path in sorted((world / "ehr" / system).glob("*")):
            if cfg["format"] == "hl7":
                batches.append(parse_hl7(path, system, cfg["timezone"], start))
            elif cfg["format"] == "fhir":
                batches.append(parse_fhir(path, system, start))
            elif cfg["format"] == "csv":
                batches.append(parse_csv(path, system, cfg["timezone"], start))
    return meta, referrals, batches
