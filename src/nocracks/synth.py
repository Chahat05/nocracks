"""Synthetic referral world generator.

Writes one "world": referrals as an intake app sees them (demographics read off a fax, with
read errors), plus daily EHR feed drops from three receiving health systems that each speak a
different format (HL7 v2 pipes, FHIR-style JSON, a nightly CSV export). It also writes truth.json:
what really happened to every referral, which EHR patient it really is, and which pipeline faults
were planted where. Every person and record here is made up.
"""
from __future__ import annotations

import csv
import io
import json
import random
import shutil
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

START = date(2026, 11, 2)  # a Monday
DAYS = 21
UTC = timezone.utc

SYSTEMS = {
    "lakeside": {"fmt": "hl7", "tz": "America/Chicago"},
    "harbor": {"fmt": "fhir", "tz": "UTC"},
    "pinecrest": {"fmt": "csv", "tz": "America/New_York"},
}

CLINIC_TZ = {"lakeside": "America/Chicago", "harbor": "America/New_York", "pinecrest": "America/New_York"}

FIRST = ["Robert", "William", "Elizabeth", "Katherine", "James", "Michael", "Jennifer", "Margaret",
         "Richard", "Joseph", "Thomas", "Christopher", "Daniel", "Patricia", "Susan", "Anthony",
         "Deborah", "Charles", "Edward", "Rebecca", "Maria", "Aisha", "Wei", "Priya", "Carlos",
         "Fatima", "Noah", "Olivia", "Liam", "Emma", "Sofia", "Mateo", "Grace", "Hannah", "Isaac",
         "Leah", "Omar", "Nina", "Victor", "Ruth", "Dmitri", "Keiko", "Andre", "Lucia", "Samuel"]
LAST = ["Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller", "Davis", "Rodriguez",
        "Martinez", "Hernandez", "Lopez", "Gonzalez", "Wilson", "Anderson", "Thomas", "Taylor",
        "Moore", "Jackson", "Martin", "Lee", "Perez", "Thompson", "White", "Harris", "Sanchez",
        "Clark", "Ramirez", "Lewis", "Robinson", "Walker", "Young", "Allen", "King", "Wright",
        "Scott", "Torres", "Nguyen", "Hill", "Flores", "Green", "Adams", "Nelson", "Baker", "Hall",
        "Rivera", "Campbell", "Mitchell", "Carter", "Roberts", "Okafor", "Kowalski", "Haddad"]
# The generator knows more nicknames than the matcher does, on purpose (see match.NICK).
NICKNAMES = {"Robert": ["Bob", "Rob", "Bobby"], "William": ["Bill", "Will", "Billy"],
             "Elizabeth": ["Liz", "Beth", "Betsy"], "Katherine": ["Kate", "Katie", "Kathy"],
             "James": ["Jim", "Jimmy"], "Michael": ["Mike", "Mikey"], "Jennifer": ["Jen", "Jenny"],
             "Margaret": ["Maggie", "Peggy", "Meg"], "Richard": ["Rick", "Dick", "Rich"],
             "Joseph": ["Joe", "Joey"], "Thomas": ["Tom", "Tommy"], "Christopher": ["Chris", "Kit"],
             "Daniel": ["Dan", "Danny"], "Patricia": ["Pat", "Trish", "Patty"], "Susan": ["Sue", "Suzy"],
             "Anthony": ["Tony"], "Deborah": ["Deb", "Debbie"], "Charles": ["Chuck", "Charlie"],
             "Edward": ["Ed", "Ted", "Eddie"], "Rebecca": ["Becky", "Becca"]}
SERVICES = ["sleep study", "MRI lumbar spine", "GI consult", "cardiology consult", "DME CPAP",
            "physical therapy eval", "dermatology consult", "echocardiogram"]
INTENDED = ["seen", "no_show", "cancelled", "never"]
INTENDED_W = [0.50, 0.10, 0.12, 0.28]
FAULT_KINDS = ["duplicate_batch", "schema_drift", "stale_feed", "tz_shift", "volume_drop",
               "mrn_format", "null_spike"]


@dataclass
class Patient:
    first: str
    last: str
    dob: date
    phone: str
    zip: str
    mrn: str


@dataclass
class Event:  # one EHR fact as the source system would emit it
    system: str
    day: int  # feed day it is delivered in
    kind: str  # register | book | cancel | noshow | arrive
    patient: Patient
    appt_id: str | None = None
    start_utc: datetime | None = None
    service: str | None = None
    event_utc: datetime | None = None


@dataclass
class World:
    seed: int
    referrals: list = field(default_factory=list)
    events: list = field(default_factory=list)
    truth: dict = field(default_factory=dict)
    faults: list = field(default_factory=list)


def _phone(r):
    return f"{r.randint(201, 989)}{r.randint(200, 999)}{r.randint(1000, 9999)}"


def _mrn(r, system):
    width = {"lakeside": 8, "harbor": 7, "pinecrest": 8}[system]
    return str(r.randint(1, 10 ** (width - 2))).zfill(width)  # leading zeros are common


def _clinic_time(r, d: date, tzname: str) -> datetime:
    local = datetime(d.year, d.month, d.day, r.randint(8, 16), r.choice([0, 15, 30, 45]),
                     tzinfo=ZoneInfo(tzname if tzname != "UTC" else "America/New_York"))
    return local.astimezone(UTC)


def _typo(r, s):
    if len(s) < 4:
        return s
    i = r.randint(1, len(s) - 2)
    swaps = {"a": "e", "e": "c", "i": "l", "l": "I", "o": "0", "n": "m", "m": "rn", "u": "v",
             "r": "n", "h": "b", "s": "5", "t": "f"}
    c = s[i].lower()
    return s[:i] + swaps.get(c, c * 2) + s[i + 1:]


def _fax_read(r, p: Patient, quirks: set) -> dict:
    """Demographics as read off a faxed referral packet: mostly right, sometimes not."""
    first, last, dob, phone, zip_, mrn = p.first, p.last, p.dob, p.phone, p.zip, p.mrn
    if r.random() < 0.18:
        last = _typo(r, last)
    if r.random() < 0.12:
        first = _typo(r, first)
    if r.random() < 0.04:
        first, last = last, first  # name fields swapped on the form
    if "nicknames" in quirks and first in NICKNAMES and r.random() < 0.45:
        first = r.choice(NICKNAMES[first])
    if "hyphen_names" in quirks and "-" in p.last and r.random() < 0.6:
        last = r.choice(p.last.split("-"))  # fax has only one half of a hyphenated surname
    if "dob_swap" in quirks and dob.day <= 12 and r.random() < 0.15:
        dob = date(dob.year, dob.day, dob.month)  # day/month swapped
    elif r.random() < 0.03:
        dob = dob.replace(year=dob.year - 1)  # wrong year digit
    if r.random() < 0.25:
        phone = None
    if r.random() < 0.10:
        zip_ = None
    mrn = mrn if r.random() < 0.35 else None  # only some referrals carry the receiving MRN
    return {"first": first, "last": last, "dob": dob.isoformat() if dob else None, "phone": phone,
            "zip": zip_, "mrn": mrn}


def make_world(seed: int, n_referrals: int = 360, quirks: set | None = None,
               n_faults: int = 4, distractors: int = 160, faults: list | None = None) -> World:
    quirks = set(quirks or ())
    r = random.Random(seed)
    w = World(seed=seed)
    roster: dict[str, list[Patient]] = {s: [] for s in SYSTEMS}
    background: dict[str, list[Patient]] = {s: [] for s in SYSTEMS}
    used_mrn: set = set()

    def new_patient(system, like: Patient | None = None, mode: str = ""):
        while True:
            m = _mrn(r, system)
            if (system, m) not in used_mrn:
                used_mrn.add((system, m))
                break
        first, last = r.choice(FIRST), r.choice(LAST)
        if "hyphen_names" in quirks and r.random() < 0.12:
            last = f"{last}-{r.choice(LAST)}"
        dob = date(r.randint(1940, 2004), r.randint(1, 12), r.randint(1, 28))
        if like is not None and mode == "twin":  # same surname and DOB, different first name
            last, dob = like.last, like.dob
            first = r.choice([f for f in FIRST if f != like.first])
        elif like is not None and mode == "namesake":  # same name, different DOB
            first, last = like.first, like.last
        p = Patient(first, last, dob, _phone(r), f"{r.randint(10000, 99999)}", m)
        roster[system].append(p)
        if mode != "referral":
            background[system].append(p)
        return p

    # referral patients: pick what the receiving side intends to do, play it out day by day, and
    # derive the truth from what had actually happened by the end of the window
    for i in range(n_referrals):
        system = r.choice(list(SYSTEMS))
        intended = r.choices(INTENDED, INTENDED_W)[0]
        p = new_patient(system, mode="referral")
        registered = intended != "never" or r.random() < 0.4
        if not registered:
            roster[system].remove(p)  # not in that EHR at all
        recv_day = r.randint(0, DAYS - 2)
        recv = datetime.combine(START + timedelta(days=recv_day), datetime.min.time(), UTC) + \
            timedelta(hours=r.randint(12, 22), minutes=r.randint(0, 59))
        service = r.choice(SERVICES)
        rid = f"R{seed:03d}{i:04d}"
        tzs = SYSTEMS[system]["tz"]
        mine = []
        if intended != "never":
            book_day = recv_day + r.randint(1, 4)
            appt_day = book_day + r.randint(2, 12)
            appt = f"A{seed:03d}{i:04d}"
            start = _clinic_time(r, START + timedelta(days=appt_day), tzs)

            def ev(k, d, a=appt, st=start):
                return Event(system, d, k, p, a, st, service, _clinic_time(r, START + timedelta(days=d), tzs))
            if intended == "seen" and r.random() < 0.1 and appt_day - book_day >= 3:
                # booked, cancelled and rebooked under a new appointment id before being seen
                mine += [ev("book", book_day), ev("cancel", book_day + 1), ev("book", book_day + 1, appt + "B")]
                appt = appt + "B"
            else:
                mine.append(ev("book", book_day))
            if intended == "seen":
                mine.append(ev("arrive", appt_day, appt))
            elif intended == "no_show":
                mine.append(ev("noshow", appt_day))
            elif intended == "cancelled":
                mine.append(ev("cancel", max(book_day + 1, appt_day - 1)))
        mine = [e for e in mine if e.day < DAYS]  # what had happened by the end of the window
        w.events += mine
        kinds = [e.kind for e in mine]
        as_of = datetime.combine(START + timedelta(days=DAYS), datetime.min.time(), UTC)
        if "arrive" in kinds:
            outcome = "seen"
        elif kinds and kinds[-1] == "book":
            outcome = "booked" if mine[-1].start_utc > as_of else "seen"
        elif kinds and kinds[-1] == "noshow":
            outcome = "no_show"
        elif kinds and kinds[-1] == "cancel":
            outcome = "cancelled_not_rebooked"
        else:
            outcome = "never_scheduled" if DAYS - recv_day >= 7 else "pending"
        app_status = "intake_complete"
        if outcome in ("seen", "booked", "no_show"):
            app_status = "scheduled" if r.random() < 0.9 else "intake_complete"
        elif outcome == "cancelled_not_rebooked":
            app_status = "scheduled" if r.random() < 0.8 else "intake_complete"
        elif outcome in ("never_scheduled", "pending"):
            app_status = r.choice(["intake_complete", "intake_complete", "patient_unreachable"])
        w.referrals.append({"referral_id": rid, "received_at": recv.isoformat(), "receiving_system": system,
                            "service": service, "app_status": app_status,
                            "patient": _fax_read(r, p, quirks)})
        w.truth[rid] = {"outcome": outcome, "system": system,
                        "mrn": p.mrn if registered else None, "recv_day": recv_day}
        # look-alikes in the same EHR make matching honest
        if registered and r.random() < 0.18:
            new_patient(system, p, "twin")
        if registered and r.random() < 0.12:
            new_patient(system, p, "namesake")

    for system in SYSTEMS:
        for _ in range(distractors):
            new_patient(system)
    # background appointment traffic from other patients, weekends lighter
    for system in SYSTEMS:
        for d in range(DAYS):
            weekend = (START + timedelta(days=d)).weekday() >= 5
            for _ in range(r.randint(3, 6) if weekend else r.randint(9, 15)):
                p = r.choice(background[system])
                appt = f"X{seed:03d}{system[0]}{d:02d}{r.randint(0, 99999):05d}"
                start = _clinic_time(r, START + timedelta(days=d + r.randint(1, 14)), SYSTEMS[system]["tz"])
                w.events.append(Event(system, d, r.choice(["book", "book", "arrive", "cancel"]), p, appt, start,
                                      r.choice(SERVICES), _clinic_time(r, START + timedelta(days=d), SYSTEMS[system]["tz"])))

    # planted pipeline faults
    kinds = r.sample(FAULT_KINDS, k=min(n_faults, len(FAULT_KINDS)))
    for k in kinds:
        if k == "schema_drift":
            sysn = "pinecrest"
        elif k == "tz_shift":
            sysn = "harbor"
        elif k == "mrn_format":
            sysn = r.choice(["pinecrest", "lakeside"])
        else:
            sysn = r.choice(list(SYSTEMS))
        day = r.randint(8, DAYS - 3) if k == "stale_feed" else r.randint(7, DAYS - 2)
        if (START + timedelta(days=day)).weekday() >= 5 and k in ("volume_drop", "tz_shift", "null_spike"):
            day += 2  # plant on a weekday so the check has enough rows to judge
            day = min(day, DAYS - 1)
        w.faults.append({"kind": k, "system": sysn, "day": day})
    if faults is not None:  # tests can plant exact faults
        w.faults = [dict(f) for f in faults]
    # a fault planted after a feed has gone silent can never be seen; drop it from the truth
    for f in list(w.faults):
        stale = [g["day"] for g in w.faults if g["system"] == f["system"] and g["kind"] == "stale_feed"]
        if f["kind"] != "stale_feed" and stale and f["day"] >= stale[0]:
            w.faults.remove(f)
    w.roster = roster
    return w


# ---------------- writers: each system's own wire format ----------------

def _hl7_ts(dt: datetime, tz: str) -> str:
    return dt.astimezone(ZoneInfo(tz)).strftime("%Y%m%d%H%M")


def _write_hl7(events, roster0, tz, faults_for, day):
    out = []
    n = 0
    mrn_strip = any(f["kind"] == "mrn_format" and day >= f["day"] for f in faults_for)
    null_dob = any(f["kind"] == "null_spike" and day == f["day"] for f in faults_for)

    def pid(p):
        m = p.mrn.lstrip("0") if mrn_strip else p.mrn
        dob = "" if null_dob else p.dob.strftime("%Y%m%d")
        return f"PID|1||{m}^^^LAKESIDE^MR||{p.last.upper()}^{p.first.upper()}||{dob}||||^^^^{p.zip}||{p.phone}"
    for p in roster0:
        n += 1
        out.append(f"MSH|^~\\&|EPICISH|LAKESIDE|||{START.strftime('%Y%m%d')}0600||ADT^A08|L{day:02d}{n:05d}|P|2.5.1\r{pid(p)}")
    trig = {"register": "ADT^A04", "book": "SIU^S12", "cancel": "SIU^S15", "noshow": "SIU^S26", "arrive": "ADT^A04"}
    for e in events:
        n += 1
        msh = f"MSH|^~\\&|EPICISH|LAKESIDE|||{_hl7_ts(e.event_utc, tz)}||{trig[e.kind]}|L{day:02d}{n:05d}|P|2.5.1"
        if e.kind == "arrive":
            body = "PV1|1|O|CLINIC" + "|" * 16 + e.appt_id + "|" * 25 + _hl7_ts(e.start_utc, tz)
        else:
            status = {"book": "Booked", "cancel": "Cancelled", "noshow": "Noshow"}[e.kind]
            body = f"SCH|{e.appt_id}||||||{e.service}||||^^^{_hl7_ts(e.start_utc, tz)}" + "|" * 14 + status
        out.append("\r".join([msh, pid(e.patient), body]))
    return "\n\n".join(out) + "\n"


def _write_fhir(events, roster0, faults_for, day):
    shift = any(f["kind"] == "tz_shift" and day >= f["day"] for f in faults_for)
    null_dob = any(f["kind"] == "null_spike" and day == f["day"] for f in faults_for)
    mrn_strip = any(f["kind"] == "mrn_format" and day >= f["day"] for f in faults_for)
    res = []

    def patient(p):
        return {"resourceType": "Patient", "id": f"pt-{p.mrn}",
                "identifier": [{"system": "urn:harbor:mrn", "value": p.mrn.lstrip("0") if mrn_strip else p.mrn}],
                "name": [{"family": p.last, "given": [p.first]}],
                "birthDate": None if null_dob else p.dob.isoformat(),
                "telecom": [{"system": "phone", "value": p.phone}], "address": [{"postalCode": p.zip}]}

    def ts(dt):
        if shift:  # bug: local wall time stamped as UTC
            return dt.astimezone(ZoneInfo("America/New_York")).replace(tzinfo=None).isoformat() + "Z"
        return dt.astimezone(UTC).replace(tzinfo=None).isoformat() + "Z"
    for p in roster0:
        res.append(patient(p))
    for e in events:
        res.append(patient(e.patient))
        status = {"book": "booked", "cancel": "cancelled", "noshow": "noshow", "arrive": "fulfilled"}[e.kind]
        res.append({"resourceType": "Appointment", "id": e.appt_id, "status": status, "start": ts(e.start_utc),
                    "meta": {"lastUpdated": ts(e.event_utc)}, "serviceType": [{"text": e.service}],
                    "participant": [{"actor": {"reference": f"Patient/pt-{e.patient.mrn}"}}]})
    return json.dumps({"resourceType": "Bundle", "type": "collection", "entry": [{"resource": x} for x in res]})


CSV_COLS = ["PAT_MRN", "PAT_NAME", "BIRTH_DT", "PHONE", "ZIP", "APPT_ID", "APPT_DTTM", "APPT_STATUS", "DEPT", "UPDATED_DTTM"]


def _write_csv(events, roster0, tz, faults_for, day):
    cols = list(CSV_COLS)
    if any(f["kind"] == "schema_drift" and day >= f["day"] for f in faults_for):
        cols[cols.index("APPT_STATUS")] = "APPT_STAT_CD"
    mrn_strip = any(f["kind"] == "mrn_format" and day >= f["day"] for f in faults_for)
    null_dob = any(f["kind"] == "null_spike" and day == f["day"] for f in faults_for)
    buf = io.StringIO()
    wr = csv.writer(buf)
    wr.writerow(cols)
    loc = lambda dt: dt.astimezone(ZoneInfo(tz)).strftime("%m/%d/%Y %H:%M")

    def base(p):
        return [p.mrn.lstrip("0") if mrn_strip else p.mrn, f"{p.last.upper()}, {p.first.upper()}",
                "" if null_dob else p.dob.strftime("%m/%d/%Y"), f"({p.phone[:3]}) {p.phone[3:6]}-{p.phone[6:]}", p.zip]
    for p in roster0:
        wr.writerow(base(p) + ["", "", "", "", ""])
    code = {"book": "SCH", "cancel": "CAN", "noshow": "NOS", "arrive": "ARR"}
    for e in events:
        wr.writerow(base(e.patient) + [e.appt_id, loc(e.start_utc), code[e.kind], e.service.upper(), loc(e.event_utc)])
    return buf.getvalue()


def write_world(w: World, out: Path) -> Path:
    out = Path(out)
    for sub in ("app", "ehr"):
        if (out / sub).exists():
            shutil.rmtree(out / sub)  # never mix files from an older world
    (out / "app").mkdir(parents=True, exist_ok=True)
    with open(out / "app" / "referrals.jsonl", "w") as f:
        for ref in w.referrals:
            f.write(json.dumps(ref) + "\n")
    for system, cfg in SYSTEMS.items():
        d_ = out / "ehr" / system
        d_.mkdir(parents=True, exist_ok=True)
        faults = [f for f in w.faults if f["system"] == system]
        stale_from = min([f["day"] for f in faults if f["kind"] == "stale_feed"], default=None)
        for day in range(DAYS):
            if stale_from is not None and day >= stale_from:
                break
            evs = [e for e in w.events if e.system == system and e.day == day]
            if any(f["kind"] == "volume_drop" and f["day"] == day for f in faults):
                r = random.Random(w.seed * 1000 + day)
                evs = [e for e in evs if r.random() < 0.25]  # partial file
            roster0 = w.roster[system] if day == 0 else []
            stamp = (START + timedelta(days=day)).strftime("%Y%m%d")
            if cfg["fmt"] == "hl7":
                body, ext = _write_hl7(evs, roster0, cfg["tz"], faults, day), "hl7"
            elif cfg["fmt"] == "fhir":
                body, ext = _write_fhir(evs, roster0, faults, day), "json"
            else:
                body, ext = _write_csv(evs, roster0, cfg["tz"], faults, day), "csv"
            (d_ / f"{stamp}.{ext}").write_bytes(body.encode())
            if any(f["kind"] == "duplicate_batch" and f["day"] == day + 1 for f in faults) and day + 1 < DAYS:
                nxt = (START + timedelta(days=day + 1)).strftime("%Y%m%d")
                (d_ / f"{nxt}_resend.{ext}").write_bytes(body.encode())  # yesterday's file delivered again
    truth = {"seed": w.seed, "as_of": (datetime.combine(START + timedelta(days=DAYS), datetime.min.time(), UTC)).isoformat(),
             "referrals": w.truth, "faults": w.faults}
    (out / "truth.json").write_text(json.dumps(truth, indent=1))
    (out / "world.json").write_text(json.dumps({
        "start": START.isoformat(), "days": DAYS,
        "as_of": truth["as_of"],
        "systems": {s: {"format": c["fmt"], "timezone": c["tz"], "clinic_timezone": CLINIC_TZ[s], "cadence": "daily"}
                     for s, c in SYSTEMS.items()}}, indent=1))
    return out
