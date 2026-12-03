"""Read one committed warehouse snapshot per dashboard update."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from statistics import mean

DATABASE = Path(__file__).resolve().parents[1] / "data/warehouse/earthquakes.db"
COUNTRIES = {"LB": "Lebanon", "TR": "Turkey", "CY": "Cyprus"}
# The warehouse receipt contains an ID, but no extraction dates. These two verified
# receipts cover the same study period (before and after LF serialization).
STUDY_SNAPSHOTS = {
    "6f15a3e836fd4d2fe71fe9e59829fcac2a25f3ddc70f3675b0816dbb49a171f6",
    "491b804d2083e5351afd895fcdfb6d124de2547b1cad7eabe5ea96e78b8c418a",
}


class WarehouseError(Exception):
    """A setup or snapshot-selection problem that can be shown in the UI."""


@dataclass
class Snapshot:
    events: list[dict]
    start: date | None
    end: date | None
    known_period: bool


def connect(path: Path):
    """mode=ro fails closed for a missing file and forbids writes."""
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def read_snapshot(path: Path = DATABASE) -> Snapshot:
    if not path.is_file():
        raise WarehouseError(f"Warehouse missing at {path}. Run run_pipeline.py to build it, then refresh.")
    try:
        with closing(connect(path)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")  # Keep the receipt and joins on the same committed version.
            receipt = db.execute("""SELECT w.snapshot_id FROM warehouse_snapshot w
                JOIN quality_snapshots q ON q.snapshot_id=w.snapshot_id
                WHERE w.singleton=1 AND q.is_current=1""").fetchone()
            if receipt is None:
                raise WarehouseError("The warehouse and current quality snapshot differ. Complete the warehouse load, then refresh.")
            rows = db.execute("""SELECT f.event_id, f.event_time_utc, f.magnitude, f.depth_km,
                    f.latitude, f.longitude, f.distance_to_nearest_place_km AS distance_km,
                    d.full_date, d.year, p.geoname_id, p.place_name, p.country_code
                FROM fact_earthquake f
                JOIN dim_date d ON d.date_key=f.date_key
                LEFT JOIN dim_populated_place p ON p.place_key=f.nearest_place_key
                ORDER BY f.event_time_utc DESC, f.event_id""")
            events = [dict(row) for row in rows]
    except sqlite3.Error as exc:
        raise WarehouseError(f"Unable to read the modeled warehouse. Complete the pipeline and refresh. ({exc})") from exc
    known = receipt["snapshot_id"] in STUDY_SNAPSHOTS
    if known:
        return Snapshot(events, date(2020, 1, 1), date(2026, 12, 1), True)
    # Other receipts only prove the event dates. Never pad their timeline with
    # unobserved leading/trailing months using the original project's dates.
    start = date.fromisoformat(events[-1]["full_date"]) if events else None
    end = date.fromisoformat(events[0]["full_date"]) if events else None
    return Snapshot(events, start, end, False)


def filter_events(events, year="all", minimum=4.0, country="all"):
    return [r for r in events if (year == "all" or r["year"] == year)
            and r["magnitude"] >= minimum and (country == "all" or r["country_code"] == country)]


def metrics(rows):
    values = [r["magnitude"] for r in rows]
    return len(rows), max(values, default=None), mean(values) if values else None, sum(
        r["geoname_id"] is not None for r in rows)
