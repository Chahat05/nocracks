import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from nocracks import cli, ingest, match, monitors, reconcile, synth

UTC = timezone.utc


@pytest.fixture(scope="session")
def world(tmp_path_factory):
    d = tmp_path_factory.mktemp("w7")
    synth.write_world(synth.make_world(7, n_faults=2), d)
    return d


@pytest.fixture(scope="session")
def con(world):
    return reconcile.run(world)


def planted(tmp_path, fault, seed=21):
    synth.write_world(synth.make_world(seed, faults=[fault] if fault else []), tmp_path)
    meta, refs, batches = ingest.load_world(tmp_path)
    return monitors.run_checks(meta, batches)


# ---------- ingest ----------

def test_norm_mrn_strips_leading_zeros_and_punctuation():
    assert ingest.norm_mrn("00451-234") == "451234"
    assert ingest.norm_mrn("0000") is None and ingest.norm_mrn(None) is None


def test_norm_phone_keeps_last_ten_digits():
    assert ingest.norm_phone("(212) 555-0101") == "2125550101"
    assert ingest.norm_phone("+1 212 555 0101") == "2125550101"
    assert ingest.norm_phone("555-0101") is None


def test_hl7_parse_reads_segments_and_converts_local_time(tmp_path):
    msg = ("MSH|^~\\&|X|LAKESIDE|||202611031115||SIU^S12|L1|P|2.5.1\r"
           "PID|1||00102811^^^LAKESIDE^MR||WILSON^KATHERINE||19840306||||^^^^40700||4987772889\r"
           "SCH|A1||||||GI consult||||^^^202611081030" + "|" * 14 + "Booked")
    p = tmp_path / "20261103.hl7"
    p.write_bytes((msg + "\n").encode())
    b = ingest.parse_hl7(p, "lakeside", "America/Chicago", date(2026, 11, 2))
    assert b.day == 1 and b.parse_errors == 0
    pt, ev = b.patients[0], b.events[0]
    assert (pt["mrn"], pt["last"], pt["first"], pt["dob"], pt["zip"]) == ("102811", "WILSON", "KATHERINE", date(1984, 3, 6), "40700")
    assert ev["status"] == "booked"
    assert ev["start_utc"] == datetime(2026, 11, 8, 16, 30, tzinfo=UTC)  # 10:30 CST


def test_hl7_bad_message_is_counted_not_dropped_silently(tmp_path):
    p = tmp_path / "20261103.hl7"
    p.write_bytes(b"MSH|^~\\&|X|L|||2026||SIU^S12|L1|P|2.5.1\rSCH|A1\n")
    b = ingest.parse_hl7(p, "lakeside", "America/Chicago", date(2026, 11, 2))
    assert b.parse_errors == 1 and not b.events


def test_fhir_parse_links_appointment_to_patient_identifier(tmp_path):
    bundle = {"entry": [
        {"resource": {"resourceType": "Patient", "id": "pt-1", "identifier": [{"value": "0042"}],
                      "name": [{"family": "Lee", "given": ["Grace"]}], "birthDate": "1990-01-02"}},
        {"resource": {"resourceType": "Appointment", "id": "A9", "status": "fulfilled", "start": "2026-11-05T15:00:00Z",
                      "meta": {"lastUpdated": "2026-11-05T15:30:00Z"}, "participant": [{"actor": {"reference": "Patient/pt-1"}}]}}]}
    p = tmp_path / "20261105.json"
    p.write_text(json.dumps(bundle))
    b = ingest.parse_fhir(p, "harbor", date(2026, 11, 2))
    assert b.events[0]["mrn"] == "42" and b.events[0]["status"] == "arrived"


def test_csv_parse_maps_codes_and_local_times(tmp_path):
    p = tmp_path / "20261104.csv"
    p.write_text(",".join(synth.CSV_COLS) + "\n"
                 '00941433,"DAVIS, CHARLES",05/28/1970,(212) 466-8163,73991,A5,11/20/2026 09:00,CAN,GI,11/04/2026 10:00\n')
    b = ingest.parse_csv(p, "pinecrest", "America/New_York", date(2026, 11, 2))
    e = b.events[0]
    assert e["status"] == "cancelled" and e["start_utc"] == datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
    assert b.patients[0]["first"] == "CHARLES"


def test_csv_with_renamed_status_column_keeps_rows_but_never_guesses_status(tmp_path):
    cols = [c if c != "APPT_STATUS" else "APPT_STAT_CD" for c in synth.CSV_COLS]
    p = tmp_path / "20261104.csv"
    p.write_text(",".join(cols) + "\n1,\"A, B\",01/01/1990,,1,A5,11/20/2026 09:00,CAN,GI,11/04/2026 10:00\n")
    b = ingest.parse_csv(p, "pinecrest", "America/New_York", date(2026, 11, 2))
    assert len(b.events) == 1 and b.events[0]["status"] is None


# ---------- matching ----------

def test_jaro_winkler_reference_values():
    assert match.jaro_winkler("MARTHA", "MARHTA") == pytest.approx(0.961, abs=0.001)
    assert match.jaro_winkler("DIXON", "DICKSONX") == pytest.approx(0.813, abs=0.001)
    assert match.jaro_winkler("", "A") == 0.0


def test_nickname_and_ocr_digit_cleanup():
    assert match.first_sim("Bob", "ROBERT") >= 0.95
    assert match.last_sim("Th0mpson", "THOMPSON") == 1.0


def test_dob_partial_credit():
    assert match.dob_sim(date(1980, 3, 4), date(1980, 3, 4)) == 1.0
    assert match.dob_sim(date(1980, 4, 3), date(1980, 3, 4)) == 0.55  # day/month swapped
    assert match.dob_sim(date(1979, 3, 4), date(1980, 3, 4)) == 0.55
    assert match.dob_sim(date(1960, 1, 1), date(1980, 3, 4)) == 0.0


def _idx(*pts):
    return {"s": {p["mrn"]: p for p in pts}}


def _p(mrn, first, last, dob, phone=None, zip_=None):
    return {"mrn": mrn, "first": first, "last": last, "dob": dob, "phone": phone, "zip": zip_}


def _ref(first, last, dob, mrn=None, phone=None, zip_=None):
    return {"receiving_system": "s", "patient": {"first": first, "last": last, "dob": dob, "mrn": mrn, "phone": phone, "zip": zip_}}


def test_link_by_mrn_when_demographics_agree():
    idx = _idx(_p("77", "GRACE", "LEE", date(1990, 1, 2)))
    assert match.link(_ref("Grace", "Lee", "1990-01-02", mrn="0077"), idx)["status"] == "linked"


def test_mrn_pointing_at_someone_else_goes_to_review():
    idx = _idx(_p("77", "OMAR", "HADDAD", date(1950, 6, 6)))
    l = match.link(_ref("Grace", "Lee", "1990-01-02", mrn="77"), idx)
    assert l["status"] == "review"


def test_twin_with_same_surname_and_dob_is_not_auto_linked():
    idx = _idx(_p("1", "MARIA", "LOPEZ", date(1985, 5, 5)), _p("2", "MARIO", "LOPEZ", date(1985, 5, 5)))
    l = match.link(_ref("Mari", "Lopez", "1985-05-05"), idx)
    assert l["status"] != "linked"


def test_swapped_name_fields_still_link():
    idx = _idx(_p("1", "GRACE", "OKAFOR", date(1971, 2, 9), "2125550101"), _p("2", "NINA", "KING", date(1990, 3, 3)))
    l = match.link(_ref("Okafor", "Grace", "1971-02-09", phone="(212) 555-0101"), idx)
    assert l["status"] == "linked" and l["mrn"] == "1"


def test_patient_not_in_ehr_is_unmatched():
    idx = _idx(_p("1", "NINA", "KING", date(1990, 3, 3)))
    assert match.link(_ref("Victor", "Haddad", "1944-08-01"), idx)["status"] == "unmatched"


# ---------- feed checks ----------

def test_clean_world_raises_no_alerts(tmp_path):
    assert planted(tmp_path, None) == []


@pytest.mark.parametrize("fault", [
    {"kind": "stale_feed", "system": "lakeside", "day": 12},
    {"kind": "duplicate_batch", "system": "harbor", "day": 9},
    {"kind": "schema_drift", "system": "pinecrest", "day": 10},
    {"kind": "volume_drop", "system": "lakeside", "day": 11},
    {"kind": "tz_shift", "system": "harbor", "day": 10},
    {"kind": "mrn_format", "system": "pinecrest", "day": 9},
    {"kind": "null_spike", "system": "lakeside", "day": 12},
])
def test_each_planted_fault_is_caught_on_its_day(tmp_path, fault):
    alerts = planted(tmp_path, fault)
    assert (fault["system"], fault["day"], fault["kind"]) in {(a["system"], a["day"], a["kind"]) for a in alerts}
    assert len(alerts) == 1, alerts  # and reported once, not every day after


def test_unhealthy_days_only_for_alerts_that_hide_events():
    al = [{"system": "a", "day": 5, "kind": "stale_feed"}, {"system": "b", "day": 3, "kind": "volume_drop"},
          {"system": "c", "day": 3, "kind": "tz_shift"}]
    u = monitors.unhealthy_days(al, 8)
    assert u == {"a": {5, 6, 7}, "b": {3}}


# ---------- reconcile ----------

def test_every_referral_gets_exactly_one_call(con):
    n, d = con.execute("SELECT COUNT(*), COUNT(DISTINCT referral_id) FROM referral_status").fetchone()
    assert n == d == 360


def test_lost_calls_never_come_from_an_unhealthy_feed(con):
    bad = con.execute("""SELECT COUNT(*) FROM referral_status s WHERE outcome = 'never_scheduled' AND EXISTS
                         (SELECT 1 FROM feed_unhealthy u WHERE u.system = s.receiving_system AND u.day >= s.recv_day)""").fetchone()[0]
    assert bad == 0


def test_stale_feed_referrals_are_held_back(con):
    n = con.execute("SELECT COUNT(*) FROM referral_status WHERE receiving_system='lakeside' AND outcome='unknown_feed_issue'").fetchone()[0]
    assert n > 0


def test_resent_file_does_not_double_count(tmp_path):
    synth.write_world(synth.make_world(5, faults=[{"kind": "duplicate_batch", "system": "harbor", "day": 9}]), tmp_path)
    c = reconcile.run(tmp_path)
    dup = c.execute("SELECT COUNT(*) FROM (SELECT system, appt_id FROM int_appointment GROUP BY 1,2 HAVING COUNT(*) > 1)").fetchone()[0]
    assert dup == 0


def test_calls_match_truth_on_demo_world(world, con):
    truth = json.loads((world / "truth.json").read_text())["referrals"]
    rows = con.execute("SELECT referral_id, outcome FROM referral_status WHERE outcome NOT IN ('unknown_feed_issue','needs_review')").fetchall()
    right = sum(truth[r]["outcome"] == o for r, o in rows)
    assert right / len(rows) > 0.95


def test_stale_app_status_flag(con):
    rows = con.execute("SELECT app_status, raw_outcome FROM referral_status WHERE stale_app_status").fetchall()
    assert rows and all(a == "scheduled" and o in ("never_scheduled", "cancelled_not_rebooked", "no_show") for a, o in rows)


# ---------- synth + cli ----------

def test_same_seed_same_world(tmp_path):
    a, b = synth.make_world(3), synth.make_world(3)
    assert a.referrals == b.referrals and a.truth == b.truth and a.faults == b.faults


def test_truth_lost_means_no_delivered_booking():
    w = synth.make_world(4)
    booked = {(e.system, e.patient.mrn) for e in w.events if e.appt_id and e.appt_id.startswith("A")}
    for rid, t in w.truth.items():
        if t["outcome"] == "never_scheduled" and t["mrn"]:
            assert (t["system"], t["mrn"]) not in booked


def test_cli_demo_run_why(tmp_path, capsys):
    cli.main(["demo", str(tmp_path), "--seed", "7"])
    cli.main(["run", str(tmp_path)])
    out = capsys.readouterr().out
    assert "360 referrals reconciled" in out
    rid = json.loads((tmp_path / "app" / "referrals.jsonl").read_text().splitlines()[0])["referral_id"]
    cli.main(["why", str(tmp_path), rid])
    assert "call:" in capsys.readouterr().out
