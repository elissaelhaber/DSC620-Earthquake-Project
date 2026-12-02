"""Materialize the three typed JSONL datasets inside the unpublished snapshot."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from src.extract.verification import expect

EVENT_COLUMNS = """
    event_id TEXT, event_time_utc TEXT, event_date TEXT, magnitude REAL, depth_km REAL,
    latitude REAL, longitude REAL, event_type TEXT, usgs_place_description TEXT"""
PLACE_COLUMNS = """
    geoname_id INTEGER, place_name TEXT, country_code TEXT, latitude REAL, longitude REAL,
    population INTEGER, population_status TEXT, feature_code TEXT, feature_class TEXT, scope TEXT"""
MATCH_COLUMNS = EVENT_COLUMNS + """,
    match_status TEXT, distance_km REAL, nearest_geoname_id INTEGER,
    nearest_country_code TEXT, nearest_place_name TEXT"""

# Business keys are indexed for inspection. Only physical source locators are unique.
TABLES = (
    ("earthquakes", "stg_usgs_earthquakes", EVENT_COLUMNS, "event_id"),
    ("populated_places", "stg_geonames_populated_places", PLACE_COLUMNS, "geoname_id"),
    ("earthquake_nearest_places", "stg_earthquake_nearest_places", MATCH_COLUMNS, "event_id"),
)


def sql_rows(lines):
    for line in lines:
        row = json.loads(line)
        row["record_json"] = line.rstrip("\n")
        for field in ("issues", "warnings"):
            row[field] = json.dumps(row[field], ensure_ascii=False)
        # Python integers can exceed SQLite INTEGER. Keep the exact value in record_json.
        for field in ("geoname_id", "population", "nearest_geoname_id"):
            value = row.get(field)
            if value is not None and not -(2**63) <= value < 2**63:
                row[field] = None
        yield row


def materialize(stage: Path, expected_counts: dict[str, int]) -> None:
    """Read the actual JSONL files and reconcile both inserted and stored counts before publication."""
    with closing(sqlite3.connect(stage / "staging.db")) as db, db:
        for dataset, table, columns, key in TABLES:
            db.execute(f"""CREATE TABLE {table} ({columns},
                source_file TEXT NOT NULL, source_row INTEGER NOT NULL,
                issues TEXT NOT NULL, warnings TEXT NOT NULL, record_json TEXT NOT NULL,
                PRIMARY KEY (source_file, source_row)) STRICT""")
            fields = db.execute(f"SELECT * FROM {table} LIMIT 0").description
            bindings = ", ".join(":" + field[0] for field in fields)
            with (stage / f"{dataset}.jsonl").open(encoding="utf-8") as lines:
                inserted = db.executemany(f"INSERT INTO {table} VALUES ({bindings})", sql_rows(lines))
            count, = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            expect(count, inserted.rowcount, f"{table} vs JSONL rows")
            expect(count, expected_counts[dataset], f"{table} vs staged rows")
            db.execute(f"CREATE INDEX {table}_{key} ON {table} ({key})")
