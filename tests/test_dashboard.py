"""Dashboard checks use small temporary warehouses with the project's real star schema."""

import sqlite3
from contextlib import closing
from datetime import date

import pytest

from dashboard import app, figures
from dashboard.data_access import WarehouseError, connect, filter_events, metrics, read_snapshot
from src.load.sqlite_loader import DDL


@pytest.fixture
def warehouse(tmp_path):
    path = tmp_path / "test warehouse.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE quality_snapshots(snapshot_id TEXT PRIMARY KEY, is_current INTEGER)")
        db.execute("INSERT INTO quality_snapshots VALUES ('fixture', 1)")
        for statement in DDL:
            db.execute(statement)
        db.execute("INSERT INTO warehouse_snapshot VALUES (1,'fixture')")
        db.executemany("INSERT INTO dim_date VALUES (?,?,?,?,?,?,?)", [
            (20231201, "2023-12-01", 2023, 4, 12, "December", 1),
            (20240229, "2024-02-29", 2024, 1, 2, "February", 29)])
        db.executemany("INSERT INTO dim_populated_place VALUES (?,?,?,?,?,?,?,?)", [
            (1, 100, "Town A", "LB", 33, 35, 0, "PPL"), (2, 200, "Town B", "CY", 35, 33, None, "PPL")])
        db.executemany("INSERT INTO fact_earthquake VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            (1, "a", 20231201, 1, "2023-12-01T08:00:00.001Z", 4.0, None, 34, 36, "one", 2.123456),
            (2, "b", 20240229, 2, "2024-02-29T11:00:00.002Z", 4.5, 10, 36, 34, "two", 5.67),
            (3, "c", 20240229, 1, "2024-02-29T11:00:00.002Z", 6.0, 12, 37, 35, "three", 6.78)])
    return path


def test_joined_records_and_readonly_access(warehouse):
    snapshot = read_snapshot(warehouse)
    event = snapshot.events[-1]
    assert (event["event_id"], event["full_date"], event["place_name"], event["country_code"],
            event["geoname_id"], event["latitude"], event["longitude"]) == ("a", "2023-12-01", "Town A", "LB", 100, 34, 36)
    assert not snapshot.known_period and (snapshot.start, snapshot.end) == (date(2023, 12, 1), date(2024, 2, 29))
    with closing(connect(warehouse)) as db, pytest.raises(sqlite3.OperationalError, match="readonly"):
        db.execute("DELETE FROM fact_earthquake")


def test_missing_db_setup_message_without_creation(tmp_path):
    missing = tmp_path / "missing.db"
    with pytest.raises(WarehouseError, match="Warehouse missing.*run_pipeline"):
        read_snapshot(missing)
    assert "Warehouse missing" in app.dashboard_values(missing, "all", 4, "all")[0]
    assert not missing.exists()


@pytest.mark.parametrize("year,minimum,country,ids", [
    ("all", 4, "all", ["b", "c", "a"]), (2024, 4, "all", ["b", "c"]),
    ("all", 4.5, "all", ["b", "c"]), ("all", 4, "LB", ["c", "a"]),
    (2024, 6, "LB", ["c"]), (2023, 4.5, "CY", [])])
def test_filters(warehouse, year, minimum, country, ids):
    rows = filter_events(read_snapshot(warehouse).events, year, minimum, country)
    assert [r["event_id"] for r in rows] == ids


def test_months_and_kpis(warehouse):
    s = read_snapshot(warehouse)
    months, counts = figures.monthly_counts(s.events, s.start, s.end, "all")
    assert months == ["2023-12", "2024-01", "2024-02"] and counts == [1, 0, 2]
    assert sum(counts) == len(s.events)
    assert metrics(s.events) == (3, 6, pytest.approx(14.5 / 3), 3)
    assert metrics([]) == (0, None, None, 0)
    assert figures.monthly_counts([], s.start, s.end, 2024) == (months[1:], [0, 0])


def test_figures_and_table(warehouse):
    result = app.dashboard_values(warehouse, "all", 4, "all")
    frequency, geo, histogram, table = result[-4:]
    assert result[3:7] == ("3", "6.0", "4.83", "3")
    assert list(frequency.data[0].y) == [1, 0, 2]
    assert list(histogram.data[0].y) == [1, 1, 0, 0, 1]
    assert sum(histogram.data[0].y) == len(table)
    assert geo.data[0].fill == "toself" and len(geo.data[0].x) > 100
    assert list(geo.data[-1].x) == [34, 35, 36] and list(geo.data[-1].y) == [36, 37, 34]
    assert geo.data[-1].customdata[-1] == ["2023-12-01T08:00:00.001Z", 4, "Unavailable", "Town A", "Lebanon", 2.123456]
    assert [r["event_id"] for r in table] == ["b", "c", "a"]
    assert (table[-1]["depth_km"], table[-1]["event_time"], table[-1]["distance_km"]) == (
        None, "2023-12-01 08:00:00.001", 2.123456)


def test_registered_callback_and_startup_preserve_database(warehouse):
    before = warehouse.read_bytes()
    dashboard = app.create_app(warehouse)
    client = dashboard.server.test_client()
    assert client.get("/").status_code == client.get("/_dash-layout").status_code == 200
    key, callback = next((k, v) for k, v in dashboard.callback_map.items() if "coverage.children" in k)
    for country, total in (("LB", 1), ("CY", 0)):
        response = client.post("/_dash-update-component", json={
            "output": key, "outputs": [{"id": o.component_id, "property": o.component_property} for o in callback["output"]],
            "inputs": [{"id": name, "property": "value", "value": value}
                       for name, value in (("year", 2024), ("minimum", 6.0), ("country", country))],
            "state": [], "changedPropIds": ["country.value"]})
        assert response.status_code == 200
        view = response.get_json()["response"]
        assert view["total"]["children"] == view["matched"]["children"] == str(total)
        assert len(view["events"]["rowData"]) == len(view["map"]["figure"]["data"][-1]["x"]) == total
        assert sum(view["frequency"]["figure"]["data"][0]["y"]) == sum(view["magnitudes"]["figure"]["data"][0]["y"]) == total
        if not total:
            assert view["average"]["children"] == view["maximum"]["children"] == "—"
    assert warehouse.read_bytes() == before


def test_changed_snapshot_is_read_on_next_update(warehouse):
    assert app.dashboard_values(warehouse, "all", 4, "all")[3] == "3"
    with closing(sqlite3.connect(warehouse)) as db, db:
        db.execute("DELETE FROM fact_earthquake WHERE event_id='c'")
    assert app.dashboard_values(warehouse, "all", 4, "all")[3:5] == ("2", "4.5")
    with closing(sqlite3.connect(warehouse)) as db, db:
        db.execute("UPDATE quality_snapshots SET is_current=0")
    with pytest.raises(WarehouseError, match="warehouse and current quality snapshot differ"):
        read_snapshot(warehouse)
