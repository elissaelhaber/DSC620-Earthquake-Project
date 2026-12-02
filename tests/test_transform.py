"""Offline Milestone 3 tests. All archives, features and snapshots are synthetic."""

import hashlib
import json
import random
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
from zipfile import ZipFile

import pytest

from src.transform import __main__ as pipeline
from src.transform.earthquakes import stage_event, utc_timestamp
from src.transform.fields import coordinate, number
from src.transform.matching import PlaceIndex, haversine_km, join_earthquakes
from src.transform.populated_places import parse_population, stage_place
from src.transform.sqlite_staging import materialize

DAY = date(2020, 1, 1)


def feature(event_id="alpha"):
    return {"type": "Feature", "id": event_id, "geometry": {"type": "Point", "coordinates": [36, 34, 7]},
            "properties": {"time": 1577836800001, "mag": 4.0, "type": "earthquake", "place": "Example"}}


def fields(identifier="1", country="LB", kind="P"):
    return [identifier, "Place", "", "", "34", "36", kind, "PPL", country, "", "", "", "", "",
            "0", "", "321", "Asia/Beirut", "2020-01-01"]


def place(identifier, lat, lon):
    row = stage_place(fields(str(identifier)), "LB", "geonames/LB.zip", identifier)
    return {**row, "latitude": lat, "longitude": lon}


def test_epoch_and_midnight_precision():
    assert utc_timestamp(-1, []).isoformat() == "1969-12-31T23:59:59.999000+00:00"
    event = stage_event(feature(), "test.geojson", 1, DAY, DAY)
    assert event["event_time_utc"] == "2020-01-01T00:00:00.001Z"
    assert event["event_date"] == "2020-01-01" and event["issues"] == []
    assert utc_timestamp(0, []) == datetime(1970, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("value", [True, "", None, "NaN", "inf", "1_000", "bad"])
def test_bad_number_produces_null_and_flag(value):
    flags = []
    assert number(value, "depth", flags) is None and flags
    assert number("1.25e1", "depth", []) == 12.5


@pytest.mark.parametrize(("value", "status", "parsed", "flags"), [
    ("", "missing", None, []), ("0", "zero", 0, []), ("17", "positive", 17, []),
    ("-1", "negative", -1, ["negative_population"]), ("7.5", "invalid", None, ["invalid_population"]),
])
def test_population(value, status, parsed, flags):
    issues = []
    assert parse_population(value, issues) == (parsed, status)
    assert issues == flags


def test_missing_ids_scope_and_invalid_coordinates():
    event = feature(None)
    event["geometry"]["coordinates"] = [181, -91]
    row = stage_event(event, "test", 1, DAY, DAY)
    assert set(row["issues"]) >= {"missing_event_id", "invalid_latitude", "invalid_longitude", "missing_depth_km"}
    assert coordinate("-90", "latitude", []) == -90
    row = stage_place(fields("", kind="A"), "LB", "LB", 1)
    assert row["scope"] == "excluded" and "missing_geoname_id" in row["issues"]
    row = stage_place(["42"], "LB", "LB", 2)
    assert row["scope"] == "undetermined" and "invalid_field_count" in row["issues"]


def test_haversine_and_equal_distance_ties():
    assert haversine_km(0, 0, 0, 1) == pytest.approx(111.19508, abs=.00001)
    assert haversine_km(90, 42, 90, -170) == 0
    assert haversine_km(0, 180, 0, -180) == 0
    a, b = place(10, 0, -1), place(2, 0, 1)
    for order in ([a, b], [b, a]):
        index = PlaceIndex(order)
        assert index.nearest(0, 0)[0]["geoname_id"] == 2
        assert index.nearest(0, -1) == (a, 0.0)


def test_group_pruning_agrees_with_exhaustive_search():
    rng = random.Random(620)
    places = [place(i, rng.uniform(-89, 89), rng.uniform(-180, 180)) for i in range(1, 501)]
    places.extend([place(503, 0, -179.99), place(504, 89.9, 179)])
    index = PlaceIndex(places)
    for lat, lon in [(0, 179.99), (89.99, -120)] + [(p["latitude"] + .02, p["longitude"]) for p in places[:20]]:
        expected = min((haversine_km(lat, lon, p["latitude"], p["longitude"]), p["geoname_id"]) for p in places)
        match, distance = index.nearest(lat, lon)
        assert (distance, match["geoname_id"]) == expected


def test_left_join_keeps_invalid_and_unmatched_events():
    events = [stage_event(feature(key), "events", i, DAY, DAY) for i, key in enumerate(("a", None), 1)]
    invalid = {**place(1, 34, 36), "issues": ["duplicate_geoname_id"]}
    for places, statuses in [([invalid], ["no_valid_candidate", "invalid_earthquake"]),
                             ([invalid, place(2, 34, 36)], ["matched", "invalid_earthquake"])]:
        rows = join_earthquakes(events, places)
        assert [r["source_row"] for r in rows] == [1, 2]
        assert [r["match_status"] for r in rows] == statuses
        assert rows[1]["distance_km"] is None and rows[1]["nearest_geoname_id"] is None


def test_sql_staging_preserves_physical_rows_and_quality_details(tmp_path):
    events = [stage_event(feature(key), "events", line, DAY, DAY)
              for line, key in enumerate(("dup", "dup", None), 1)]
    places = [stage_place(fields(key), "LB", "LB.zip", line)
              for line, key in enumerate(("1", "1", "", "-99999999999999999999"), 1)]
    for row in events[:2]:
        row["issues"].append("duplicate_event_id")
    for row in places[:2]:
        row["issues"].append("duplicate_geoname_id")
    places[0].update(place_name="Beyrouth — بيروت", warnings=["invalid_dem_format"])
    joined = join_earthquakes(events, places)
    datasets = {"earthquakes": events, "populated_places": places, "earthquake_nearest_places": joined}
    for name, rows in datasets.items():
        with (tmp_path / f"{name}.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            pipeline.write_rows(stream, rows)
    materialize(tmp_path, {name: len(rows) for name, rows in datasets.items()})
    with closing(sqlite3.connect(tmp_path / "staging.db")) as db:
        db.row_factory = sqlite3.Row
        for table, rows in (("stg_usgs_earthquakes", events), ("stg_geonames_populated_places", places),
                            ("stg_earthquake_nearest_places", joined)):
            stored = db.execute(f"SELECT * FROM {table} ORDER BY source_row")
            for actual, expected in zip(stored, rows, strict=True):
                columns = dict(actual)
                assert json.loads(columns.pop("record_json")) == expected
                for field in ("issues", "warnings"):
                    columns[field] = json.loads(columns[field])
                if expected.get("geoname_id") == -99999999999999999999:
                    expected = {**expected, "geoname_id": None}
                assert columns == expected


def test_snapshot_duplicates_scope_audit_and_failed_rerun(tmp_path, monkeypatch):
    raw, staging = tmp_path / "raw", tmp_path / "staging"
    usgs = raw / "usgs" / f"{DAY}_{DAY}"
    geo = raw / "geonames"
    usgs.mkdir(parents=True)
    geo.mkdir()
    file = usgs / "sample.geojson"
    file.write_text(json.dumps({"type": "FeatureCollection", "features": [feature(), feature(), feature("b")]}))
    event = {"path": file.name, "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
             "status_code": 200, "record_count": 3}
    (usgs / "manifest.json").write_text(json.dumps({
        "start_date_utc": str(DAY), "end_date_utc_inclusive": str(DAY), "filters": pipeline.STUDY_FILTERS,
        "status": "complete", "summary": {"retrieved_count": 3}, "event_responses": [event], "count_responses": []}))
    countries = []
    for code, identifier, kind in (("LB", "1", "P"), ("TR", "1", "A"), ("CY", "2", "P")):
        path = geo / f"{code}.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr(f"{code}.txt", "\t".join(fields(identifier, code, kind)))
        countries.append({"country_code": code, "path": path.name, "total_records": 1,
                          "populated_place_records": int(kind == "P"), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    (geo / "manifest.json").write_text(json.dumps({"countries": countries, "total_records": 3, "populated_place_records": 2}))
    target = pipeline.transform(raw, staging, DAY, DAY)
    report = json.loads((target / "profile.json").read_bytes())
    assert report["usgs"]["duplicate_rows"] == 2 and report["geonames"]["duplicate_rows"] == 2
    assert report["geonames"]["scope_counts"] == {"candidate": 2, "excluded": 1, "undetermined": 0}
    assert report["join"]["matched"] == 1 and report["join"]["unmatched"] == 2
    audit = [json.loads(line) for line in (target / "source_issues.jsonl").read_bytes().splitlines()]
    assert len(audit) == 4 and all(r["source_row"] and r["source_file"] for r in audit)
    before = {p.name: p.read_bytes() for p in target.iterdir()}

    def fail(*args):
        raise OSError("simulated staging failure")

    monkeypatch.setattr(pipeline, "markdown", fail)
    with pytest.raises(OSError, match="simulated"):
        pipeline.transform(raw, staging, DAY, DAY)
    assert before == {p.name: p.read_bytes() for p in target.iterdir()}
    assert list(staging.iterdir()) == [target]
    file.write_bytes(b"damaged")
    with pytest.raises(ValueError, match="SHA-256"):
        pipeline.transform(raw, staging, DAY, DAY)
