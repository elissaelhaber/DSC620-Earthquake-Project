"""Exercise the warehouse loader with temporary SQLite and synthetic quality snapshots."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from src.load.sqlite_loader import connect, quality_state, run_load
from src.quality.storage import publish


def event(key, day):
    return {"event_id": key, "event_date": day, "event_time_utc": day + "T12:00:00.123Z",
            "magnitude": 4.25, "depth_km": None, "latitude": 35.0, "longitude": 34.0, "usgs_place_description": None}


def place(key, name, population):
    return {"geoname_id": key, "place_name": name, "country_code": "CY", "population": population,
            "latitude": 35.0, "longitude": 34.0, "feature_code": "PPL"}


def match(e, p):
    return {**e, "nearest_geoname_id": p["geoname_id"], "nearest_place_name": p["place_name"],
            "nearest_country_code": p["country_code"], "match_status": "matched", "distance_km": 0.125}


def fixtures():
    events = [event("a", "2024-02-29"), event("b", "2024-04-01")]
    places = [place(777, "Coastal village", 0), place(12, "Inland village", None)]
    return events, places, [match(e, places[0]) for e in events]


def database(project):
    return project / "data/warehouse/earthquakes.db"


def snapshot(project, events, places, matches):
    root = project / "data/staging/milestone4"
    stage = root / "pending"
    stage.mkdir(parents=True)
    report = {"reconciliation": "passed", "datasets": {}, "output_sha256": {}, "accepted_matches": len(matches)}
    for name, rows in (("earthquakes", events), ("populated_places", places), ("earthquake_nearest_places", matches)):
        filename = "accepted_" + name + ".jsonl"
        body = "".join(json.dumps(row) + "\n" for row in rows).encode()
        (stage / filename).write_bytes(body)
        report["datasets"][name] = {"accepted": len(rows)}
        report["output_sha256"][filename] = hashlib.sha256(body).hexdigest()
    sid = hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest()
    (stage / "quality_report.json").write_text(json.dumps({**report, "snapshot_id": sid}), encoding="utf-8")
    failure = ("places", 5, None, "example#5", "place.id", "Synthetic missing ID", '{"id":null}')
    return publish(stage, root, database(project), sid, [failure])


def sql_state(path):
    with closing(connect(path, "ro")) as db:
        return list(db.iterdump())


def test_schema_dates_places_facts_and_foreign_keys(tmp_path):
    snapshot(tmp_path, *fixtures())
    result = run_load(tmp_path)
    assert result["dim_date"] == result["dim_populated_place"] == result["fact_earthquake"] == 2
    with closing(connect(database(tmp_path), "rw")) as db:
        assert db.execute("SELECT * FROM dim_date ORDER BY date_key").fetchall() == [
            (20240229, "2024-02-29", 2024, 1, 2, "February", 29), (20240401, "2024-04-01", 2024, 2, 4, "April", 1)]
        assert db.execute("SELECT geoname_id,population FROM dim_populated_place ORDER BY geoname_id").fetchall() == [(12, None), (777, 0)]
        rows = db.execute("""SELECT event_id,full_date,p.geoname_id,f.magnitude,f.depth_km,f.distance_to_nearest_place_km
            FROM fact_earthquake f JOIN dim_date USING(date_key) JOIN dim_populated_place p ON p.place_key=f.nearest_place_key
            ORDER BY event_id""").fetchall()
        assert rows == [("a", "2024-02-29", 777, 4.25, None, 0.125), ("b", "2024-04-01", 777, 4.25, None, 0.125)]
        assert {r[2] for r in db.execute("PRAGMA foreign_key_list(fact_earthquake)")} == {"dim_date", "dim_populated_place"}
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("UPDATE fact_earthquake SET nearest_place_key=-1")


def test_backup_includes_committed_wal_and_quality_metadata(tmp_path):
    snapshot(tmp_path, *fixtures())
    path = database(tmp_path)
    with closing(connect(path, "rw")) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE user_notes (note TEXT)")
        writer.execute("INSERT INTO user_notes VALUES ('committed in WAL')")
        before = sql_state(path)
        baseline = quality_state(writer)
        result = run_load(tmp_path)
        assert sql_state(Path(result["backup"])) == before
        assert quality_state(writer) == baseline == result["quality_baseline"]
        assert baseline["quality_quarantine"] == 1


def test_identical_snapshot_and_readonly_verification(tmp_path):
    snapshot(tmp_path, *fixtures())
    run_load(tmp_path)
    before = sql_state(database(tmp_path))
    for check_only in (False, True):
        result = run_load(tmp_path, verify_only=check_only)
        assert result["operation"] == "verified" and not result["backup"]
        assert sql_state(database(tmp_path)) == before
    assert len(list((tmp_path / ".local_backup/warehouse").glob("*.db"))) == 1


@pytest.mark.parametrize("damage", ["duplicate event", "duplicate place", "duplicate match", "foreign key",
                                    "empty", "malformed", "checksum", "snapshot identity", "missing file"])
def test_bad_input_fails_without_installing_tables(tmp_path, damage):
    events, places, matches = fixtures()
    if damage == "duplicate event":
        events.append(events[0])
    elif damage == "duplicate place":
        places.append(places[0])
    elif damage == "duplicate match":
        matches.append(matches[1])
    elif damage == "foreign key":
        matches[0]["nearest_geoname_id"] = 100
    elif damage == "empty":
        places.clear()
    elif damage == "malformed":
        del events[0]["event_time_utc"]
    folder = snapshot(tmp_path, events, places, matches)
    if damage == "checksum":
        path = folder / "accepted_earthquakes.jsonl"
        path.write_bytes(b" " + path.read_bytes())
    elif damage == "snapshot identity":
        path = folder / "quality_report.json"
        doc = json.loads(path.read_bytes())
        doc["accepted_matches"] += 1
        path.write_text(json.dumps(doc))
    elif damage == "missing file":
        (folder / "accepted_earthquakes.jsonl").unlink()
    before = sql_state(database(tmp_path))
    with pytest.raises((ValueError, KeyError, FileNotFoundError)):
        run_load(tmp_path)
    assert sql_state(database(tmp_path)) == before


def test_new_snapshot_removes_stale_rows_and_preserves_surviving_keys(tmp_path):
    snapshot(tmp_path, *fixtures())
    run_load(tmp_path)
    def keys(db):
        return (db.execute("SELECT earthquake_key FROM fact_earthquake WHERE event_id='a'").fetchone(),
                db.execute("SELECT place_key FROM dim_populated_place WHERE geoname_id=777").fetchone())
    with closing(connect(database(tmp_path), "ro")) as db:
        original = keys(db)
    events = [event("a", "2024-07-01"), event("c", "2024-07-02")]
    places = [place(777, "Updated village", 123), place(90, "New village", 0)]
    folder = snapshot(tmp_path, events, places, [match(events[0], places[1])])
    with pytest.raises(ValueError, match="current quality snapshot"):
        run_load(tmp_path, verify_only=True)
    result = run_load(tmp_path)
    assert result["fact_earthquake"] == 1 and result["dim_date"] == result["accepted_earthquakes"] == 2
    with closing(connect(database(tmp_path), "ro")) as db:
        assert keys(db) == original
        assert db.execute("SELECT snapshot_id FROM warehouse_snapshot").fetchone() == (folder.name,)
        assert set(db.execute("SELECT date_key FROM dim_date")) == {(20240701,), (20240702,)}
        assert db.execute("SELECT event_id,geoname_id FROM fact_earthquake JOIN dim_populated_place ON place_key=nearest_place_key").fetchall() == [("a", 90)]
        assert set(db.execute("SELECT geoname_id,population FROM dim_populated_place")) == {(777, 123), (90, 0)}


def test_failed_write_rolls_back_both_dimensions_and_facts(tmp_path):
    events, places, matches = fixtures()
    snapshot(tmp_path, events, places, matches)
    run_load(tmp_path)
    places[0]["population"] = 202
    events.append(event("new", "2025-02-01"))
    matches.append(match(events[-1], places[0]))
    snapshot(tmp_path, events, places, matches)
    with closing(connect(database(tmp_path), "rw")) as db:
        db.execute("""CREATE TRIGGER reject_new BEFORE INSERT ON fact_earthquake WHEN NEW.event_id='new'
                      BEGIN SELECT RAISE(ABORT,'synthetic load failure'); END""")
    before = sql_state(database(tmp_path))
    with pytest.raises(sqlite3.IntegrityError, match="synthetic load failure"):
        run_load(tmp_path)
    assert sql_state(database(tmp_path)) == before


def test_verify_detects_measurement_drift_without_writes(tmp_path):
    snapshot(tmp_path, *fixtures())
    run_load(tmp_path)
    with closing(connect(database(tmp_path), "rw")) as db:
        db.execute("UPDATE fact_earthquake SET magnitude=5")
    before = sql_state(database(tmp_path))
    with pytest.raises(ValueError, match="differs from accepted"):
        run_load(tmp_path, verify_only=True)
    assert sql_state(database(tmp_path)) == before
