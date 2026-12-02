"""Milestone 4 tests use synthetic staging files, source manifests and temporary SQLite databases."""

import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date

import pytest

from src.quality import validation as v
from src.quality.stage import DATASETS, run_quality

DAY = date(2024, 1, 1)


def earthquake(**changes):
    return {"event_id": "e1", "event_time_utc": "2024-01-01T23:59:59.999Z", "event_date": str(DAY),
            "event_type": "earthquake", "latitude": 32.0, "longitude": 43.0, "magnitude": 4.0, "depth_km": 10,
            "source_file": "usgs/events.geojson", "source_row": 1, "issues": [], "warnings": [], **changes}


def place(**changes):
    return {"geoname_id": 7, "country_code": "LB", "place_name": "City", "latitude": 32.0, "longitude": 43.0,
            "feature_class": "P", "scope": "candidate", "feature_code": "PPL", "population": 0,
            "population_status": "zero", "source_file": "geonames/LB.zip", "source_row": 1,
            "issues": [], "warnings": [], **changes}


def joined(**changes):
    return {**earthquake(), "nearest_geoname_id": 7, "nearest_place_name": "City",
            "nearest_country_code": "LB", "distance_km": 0.0, "match_status": "matched", **changes}


def test_valid_earthquake_and_optional_depth():
    assert not v.earthquake_errors(earthquake(), Counter(e1=1), DAY, DAY)
    assert not v.earthquake_errors(earthquake(depth_km=None, issues=["missing_depth_km"]), Counter(e1=1), DAY, DAY)


@pytest.mark.parametrize(("changes", "rule"), [
    ({"event_id": None}, "event.id"), ({"latitude": 91}, "latitude"), ({"longitude": None}, "longitude"),
    ({"longitude": 26}, "study.longitude"), ({"latitude": float("nan")}, "latitude"),
    ({"magnitude": True}, "event.magnitude"), ({"magnitude": 3.99}, "event.magnitude"),
    ({"magnitude": "4.1"}, "event.magnitude"), ({"depth_km": -1}, "event.depth"),
    ({"event_time_utc": "invalid"}, "event.time"), ({"event_time_utc": "2024-01-01T12:00:00+03:00"}, "event.time"),
    ({"event_time_utc": "2024-01-02T00:00:00Z"}, "event.period"), ({"event_date": None}, "event.date"),
])
def test_event_failures(changes, rule):
    assert rule in v.earthquake_errors(earthquake(**changes), Counter(), DAY, DAY)


@pytest.mark.parametrize(("changes", "rule"), [
    ({"geoname_id": None}, "place.id"), ({"place_name": "  "}, "place.name"),
    ({"population": -3}, "place.population"), ({"population": 1.5}, "place.population"),
    ({"population": True}, "place.population"), ({"population_status": "positive"}, "place.population_status"),
    ({"country_code": "GR"}, "place.country"), ({"feature_class": "A"}, "place.class"),
    ({"longitude": 181}, "longitude"),
])
def test_place_failures(changes, rule):
    assert rule in v.place_errors(place(**changes), Counter())


def test_zero_and_missing_population_pass():
    assert v.place_errors(place(), Counter({7: 1})) == {}
    assert v.place_errors(place(population=None, population_status="missing"), Counter()) == {}


@pytest.mark.parametrize(("changes", "rule"), [
    ({"nearest_geoname_id": 888}, "join.place_fk"), ({"event_id": "unknown"}, "join.event_fk"),
    ({"distance_km": -1}, "join.distance"), ({"distance_km": float("inf")}, "join.distance"),
    ({"distance_km": float("nan")}, "join.distance"), ({"distance_km": 5}, "join.distance_value"),
    ({"latitude": 33.0}, "join.event_attributes"), ({"nearest_country_code": "TR"}, "join.place_attributes"),
    ({"match_status": "no_valid_candidate"}, "join.unmatched"),
])
def test_join_failures(changes, rule):
    assert rule in v.analytical_errors(joined(**changes), Counter(), {"e1": earthquake()}, {7: place()})


def test_duplicate_keys_block_every_occurrence():
    events, places, matches = [earthquake()] * 2, [place()] * 2, [joined()] * 2
    for row in events:
        assert "event.duplicate" in v.earthquake_errors(row, v.key_counts(events, "event_id"), DAY, DAY)
    for row in places:
        assert "place.duplicate" in v.place_errors(row, v.key_counts(places, "geoname_id"))
    for row in matches:
        assert "join.duplicate" in v.analytical_errors(row, v.key_counts(matches, "event_id"), {}, {})


def write_rows(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


@pytest.fixture
def staging(tmp_path):
    source = tmp_path / "staging/milestone3"
    source.mkdir(parents=True)
    usgs_name = f"usgs/{DAY}_{DAY}/manifest.json"
    geo_name = "geonames/manifest.json"
    geo = {"countries": [{"country_code": c, "path": f"{c}.zip", "total_records": int(c == "LB") * 2,
                          "populated_place_records": int(c == "LB")} for c in ("LB", "TR", "CY")],
           "total_records": 2, "populated_place_records": 1}
    hashes = {}
    for name, manifest in [(usgs_name, {"start_date_utc": str(DAY), "end_date_utc_inclusive": str(DAY),
                                        "summary": {"source_count": 1}}), (geo_name, geo)]:
        path = tmp_path / "raw" / name
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    profile = {"requested_utc_dates": [str(DAY)] * 2, "input_manifests": hashes, "usgs": {"total": 1},
               "join": {"output_rows": 1}, "geonames": {"total": 2, "scope_counts": {"candidate": 1,
               "excluded": 1, "undetermined": 0}, "countries": {c: {"candidate": int(c == "LB"),
               "excluded": int(c == "LB"), "undetermined": 0, "total": 2 * int(c == "LB")} for c in ("LB", "CY", "TR")}}}
    (source / "profile.json").write_text(json.dumps(profile), encoding="utf-8")
    for name, row in zip(DATASETS, (earthquake(), place(), joined()), strict=True):
        write_rows(source / f"{name}.jsonl", [row])
    write_rows(source / "source_issues.jsonl", [place(geoname_id=8, source_row=2, scope="excluded",
               feature_class="S", issues=["missing_feature_code"])])
    return source


def test_clean_run_empty_table_and_audited_warnings(tmp_path, staging):
    out = run_quality(tmp_path)
    r = json.loads((out / "quality_report.json").read_bytes())
    assert r["quarantine_findings"] == r["quarantined_records"] == 0
    assert r["warning_counts"] == {"population.zero": 1, "depth.concentration": 1, "excluded.missing_feature_code": 1}
    assert all(c == {"staged": 1, "accepted": 1, "quarantined": 0} for c in r["datasets"].values())
    with closing(sqlite3.connect(tmp_path / "warehouse/earthquakes.db")) as db:
        assert db.execute("SELECT COUNT(*) FROM quality_quarantine").fetchone() == (0,)
        assert db.execute("SELECT snapshot_id FROM quality_snapshots WHERE is_current=1").fetchone() == (out.name,)


def test_multiple_reasons_rejected_parent_and_identical_rerun(tmp_path, staging):
    write_rows(staging / "populated_places.jsonl", [place(place_name=" ", population=-1, longitude=float("inf"))])
    out = run_quality(tmp_path)
    assert run_quality(tmp_path) == out
    r = json.loads((out / "quality_report.json").read_bytes())
    assert r["quarantined_records"] == 2 and r["quarantine_findings"] == 4
    for dataset in DATASETS[1:]:
        assert r["datasets"][dataset]["quarantined"] == 1
        assert (out / f"accepted_{dataset}.jsonl").read_bytes() == b""
    with closing(sqlite3.connect(tmp_path / "warehouse/earthquakes.db")) as db:
        rows = db.execute("SELECT dataset,rule_id,record_json,source_locator FROM quality_quarantine").fetchall()
        assert {rule for _, rule, _, _ in rows} == {"place.name", "place.population", "longitude", "join.place_fk"}
        assert len(rows) == 4
        assert all(json.loads(body) and "#" in locator for _, _, body, locator in rows)


def test_failed_commit_restores_current_files_and_quarantine(tmp_path, staging):
    prior = run_quality(tmp_path)
    original = {p.name: p.read_bytes() for p in prior.iterdir()}
    database = tmp_path / "warehouse/earthquakes.db"
    with closing(sqlite3.connect(database)) as db:
        # Fail at commit, after the new snapshot files have been prepared and renamed.
        db.executescript("""CREATE TABLE test_guard(key TEXT REFERENCES quality_snapshots(snapshot_id)
                            DEFERRABLE INITIALLY DEFERRED);
                            CREATE TRIGGER fail_commit AFTER INSERT ON quality_quarantine BEGIN
                            INSERT INTO test_guard VALUES ('missing'); END;""")
    write_rows(staging / "populated_places.jsonl", [place(population=-1)])
    with pytest.raises(sqlite3.IntegrityError):
        run_quality(tmp_path)
    assert list(prior.parent.iterdir()) == [prior]
    assert original == {p.name: p.read_bytes() for p in prior.iterdir()}
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT snapshot_id,is_current FROM quality_snapshots").fetchall() == [(prior.name, 1)]
        assert db.execute("SELECT COUNT(*) FROM quality_quarantine").fetchone() == (0,)


def test_count_mismatch_aborts_before_publication(tmp_path, staging):
    write_rows(staging / "earthquake_nearest_places.jsonl", [])
    with pytest.raises(ValueError, match="analytical vs earthquake staging"):
        run_quality(tmp_path)
    assert not (tmp_path / "warehouse/earthquakes.db").exists()
