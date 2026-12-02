"""Transactional loading and read-only reconciliation of the current accepted snapshot."""

import hashlib
import json
import logging
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from src.load.snapshot import Snapshot, read_snapshot

LOG = logging.getLogger(__name__)
DATE = ("date_key", "full_date", "year", "quarter", "month", "month_name", "day")
PLACE = ("geoname_id", "place_name", "country_code", "latitude", "longitude", "population", "feature_code")
FACT = ("event_id", "date_key", "nearest_place_key", "event_time_utc", "magnitude", "depth_km",
        "latitude", "longitude", "usgs_place_description", "distance_to_nearest_place_km")

DDL = (
    """CREATE TABLE IF NOT EXISTS dim_date (
        date_key INTEGER PRIMARY KEY, full_date TEXT NOT NULL UNIQUE, year INTEGER NOT NULL,
        quarter INTEGER NOT NULL CHECK(quarter BETWEEN 1 AND 4), month INTEGER NOT NULL CHECK(month BETWEEN 1 AND 12),
        month_name TEXT NOT NULL, day INTEGER NOT NULL CHECK(day BETWEEN 1 AND 31),
        CHECK(date_key = year*10000 + month*100 + day)) STRICT""",
    """CREATE TABLE IF NOT EXISTS dim_populated_place (
        place_key INTEGER PRIMARY KEY, geoname_id INTEGER NOT NULL UNIQUE CHECK(geoname_id > 0),
        place_name TEXT NOT NULL CHECK(length(trim(place_name)) > 0),
        country_code TEXT NOT NULL CHECK(country_code IN ('LB','TR','CY')),
        latitude REAL NOT NULL CHECK(latitude BETWEEN -90 AND 90),
        longitude REAL NOT NULL CHECK(longitude BETWEEN -180 AND 180),
        population INTEGER CHECK(population >= 0), feature_code TEXT NOT NULL) STRICT""",
    """CREATE TABLE IF NOT EXISTS fact_earthquake (
        earthquake_key INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE CHECK(length(trim(event_id)) > 0),
        date_key INTEGER NOT NULL REFERENCES dim_date(date_key),
        nearest_place_key INTEGER NOT NULL REFERENCES dim_populated_place(place_key),
        event_time_utc TEXT NOT NULL, magnitude REAL NOT NULL CHECK(magnitude BETWEEN 4 AND 1.7976931348623157e308),
        depth_km REAL CHECK(depth_km BETWEEN 0 AND 1.7976931348623157e308),
        latitude REAL NOT NULL CHECK(latitude BETWEEN 32 AND 43),
        longitude REAL NOT NULL CHECK(longitude BETWEEN 27 AND 43), usgs_place_description TEXT,
        distance_to_nearest_place_km REAL NOT NULL CHECK(distance_to_nearest_place_km BETWEEN 0 AND 1.7976931348623157e308)
        ) STRICT""",
    "CREATE INDEX IF NOT EXISTS fact_earthquake_date ON fact_earthquake(date_key)",
    "CREATE INDEX IF NOT EXISTS fact_earthquake_place ON fact_earthquake(nearest_place_key)",
    """CREATE TABLE IF NOT EXISTS warehouse_snapshot (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        snapshot_id TEXT NOT NULL REFERENCES quality_snapshots(snapshot_id)) STRICT""",
)


def connect(path: Path, mode: str) -> sqlite3.Connection:
    """Open an existing database unless explicitly creating a backup destination."""
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True, isolation_level=None, timeout=30)
    db.execute("PRAGMA foreign_keys=ON")
    return db


def check_health(db: sqlite3.Connection) -> None:
    integrity = db.execute("PRAGMA integrity_check").fetchall()
    foreign = db.execute("PRAGMA foreign_key_check").fetchall()
    if integrity != [("ok",)] or foreign:
        raise ValueError(f"SQLite check failed: integrity={integrity}, foreign keys={foreign}")


def quality_state(db: sqlite3.Connection) -> dict:
    """Fingerprint quality DDL, indexes and every ordered quality row, including timestamps."""
    digest = hashlib.sha256()
    queries = {
        "schema": """SELECT type,name,sql FROM sqlite_schema
                     WHERE tbl_name IN ('quality_snapshots','quality_quarantine') ORDER BY type,name""",
        "quality_snapshots": "SELECT * FROM quality_snapshots ORDER BY snapshot_id",
        "quality_quarantine": "SELECT * FROM quality_quarantine ORDER BY snapshot_id,dataset,staging_line,rule_id",
    }
    counts = {}
    for name, query in queries.items():
        digest.update(name.encode())
        counts[name] = 0
        for row in db.execute(query):
            digest.update(json.dumps(row, ensure_ascii=True).encode() + b"\n")
            counts[name] += 1
    return {**counts, "sha256": digest.hexdigest()}


def backup_database(database: Path, backups: Path) -> Path | None:
    """Copy committed SQLite pages (including WAL) while the loader holds the writer reservation."""
    backups.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".backup-", dir=backups) as tmp:
        staged = Path(tmp) / "earthquakes.db"
        with closing(connect(database, "ro")) as source, closing(connect(staged, "rwc")) as target:
            # The pipeline may have created quality metadata inside its still-open
            # transaction. Back up the previously committed database if it exists.
            if not source.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                return None
            baseline = quality_state(source)
            source.backup(target)
            check_health(target)
            if quality_state(target) != baseline:
                raise ValueError("Backup quality state differs from the live baseline")
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        destination = backups / f"earthquakes-before-load-{stamp}.db"
        staged.rename(destination)
    return destination


def upsert(db, table, columns, rows):
    """Use the first column (stable business key) to retain existing surrogate keys."""
    placeholders = ",".join("?" for _ in columns)
    updates = ",".join(f"{c}=excluded.{c}" for c in columns[1:])
    db.executemany(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders}) "
                   f"ON CONFLICT({columns[0]}) DO UPDATE SET {updates}", rows)


def load_rows(db: sqlite3.Connection, data: Snapshot) -> None:
    """Upsert the selected snapshot, then retire absent facts before absent dimensions."""
    for statement in DDL:
        db.execute(statement)  # executescript would implicitly commit an open transaction.
    upsert(db, "dim_date", DATE, data.dates.values())
    upsert(db, "dim_populated_place", PLACE, data.places.values())
    keys = dict(db.execute("SELECT geoname_id,place_key FROM dim_populated_place"))
    facts = ((event, day, keys[place], *measures) for event, day, place, *measures in data.facts.values())
    upsert(db, "fact_earthquake", FACT, facts)
    for table, key, keep in (("fact_earthquake", "event_id", data.facts),
                             ("dim_populated_place", "geoname_id", data.places),
                             ("dim_date", "date_key", data.dates)):
        stale = [(k,) for (k,) in db.execute(f"SELECT {key} FROM {table}") if k not in keep]
        db.executemany(f"DELETE FROM {table} WHERE {key}=?", stale)
    upsert(db, "warehouse_snapshot", ("singleton", "snapshot_id"), [(1, data.snapshot_id)])


def compare_rows(db, query: str, expected: dict, label: str):
    """Compare all stored attributes by source key, independent of file or SQLite row order."""
    count = 0
    for row in db.execute(query):
        if expected.get(row[0]) != row:
            raise ValueError(f"{label} differs from accepted inputs at key {row[0]!r}")
        count += 1
    if count != len(expected):
        raise ValueError(f"{label} row count: expected {len(expected)}, found {count}")


def verify(db: sqlite3.Connection, data: Snapshot) -> dict:
    """Check complete projections, SQL uniqueness, foreign keys and physical database health."""
    if db.execute("SELECT snapshot_id FROM warehouse_snapshot WHERE singleton=1").fetchone() != (data.snapshot_id,):
        raise ValueError("Warehouse does not represent the current quality snapshot")
    compare_rows(db, "SELECT " + ",".join(DATE) + " FROM dim_date", data.dates, "dates")
    compare_rows(db, "SELECT " + ",".join(PLACE) + " FROM dim_populated_place", data.places, "places")
    compare_rows(db, """SELECT f.event_id,f.date_key,p.geoname_id,f.event_time_utc,f.magnitude,f.depth_km,
                        f.latitude,f.longitude,f.usgs_place_description,f.distance_to_nearest_place_km
                        FROM fact_earthquake f JOIN dim_populated_place p ON p.place_key=f.nearest_place_key
                        JOIN dim_date d ON d.date_key=f.date_key""", data.facts, "facts")
    fact_count, event_ids, bad_distances = db.execute("""SELECT COUNT(*),COUNT(DISTINCT event_id),
        COUNT(*) FILTER (WHERE distance_to_nearest_place_km IS NULL OR
        distance_to_nearest_place_km NOT BETWEEN 0 AND 1.7976931348623157e308) FROM fact_earthquake""").fetchone()
    place_count, place_ids = db.execute("SELECT COUNT(*),COUNT(DISTINCT geoname_id) FROM dim_populated_place").fetchone()
    if (fact_count, event_ids, bad_distances) != (len(data.facts), len(data.facts), 0) or place_count != place_ids:
        raise ValueError("Warehouse uniqueness, fact coverage or distance check failed")
    check_health(db)
    return {"dim_date": len(data.dates), "dim_populated_place": place_count, "fact_earthquake": fact_count,
            "distinct_event_ids": event_ids, "distinct_geoname_ids": place_ids, "invalid_distances": bad_distances,
            "accepted_earthquakes": data.accepted_events, "integrity_check": "ok", "foreign_key_check": []}


def load_current(db: sqlite3.Connection, project: Path, *, verify_only: bool = False,
                 expected_snapshot: str | None = None) -> dict:
    """Load and verify inside the caller's transaction, optionally pinning the quality selection."""
    if not db.in_transaction:
        raise ValueError("An active warehouse transaction is required")
    database = project / "data/warehouse/earthquakes.db"
    check_health(db)
    baseline = quality_state(db)
    current = db.execute("SELECT snapshot_id FROM quality_snapshots WHERE is_current=1").fetchall()
    if len(current) != 1:
        raise ValueError(f"Expected one current quality snapshot, found {len(current)}")
    snapshot_id = current[0][0]
    if expected_snapshot is not None and expected_snapshot != snapshot_id:
        raise ValueError("Current quality snapshot differs from the pipeline's validated snapshot")
    data = read_snapshot(project / "data/staging/milestone4", snapshot_id)
    receipt = db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='warehouse_snapshot'").fetchone()
    already_loaded = receipt and db.execute("SELECT snapshot_id FROM warehouse_snapshot WHERE singleton=1").fetchone() == (snapshot_id,)
    backup = None
    if not verify_only and not already_loaded:
        backup = backup_database(database, project / ".local_backup/warehouse")
        if backup:
            LOG.info("Verified pre-load backup: %s", backup)
        load_rows(db, data)
    result = verify(db, data)
    if quality_state(db) != baseline:
        raise ValueError("Quality schema or rows changed during warehouse loading")
    return {**result, "snapshot_id": snapshot_id, "quality_baseline": baseline,
            "operation": "verified" if verify_only or already_loaded else "loaded",
            "backup": str(backup) if backup else None}


def run_load(project: Path, *, verify_only: bool = False) -> dict:
    """Select one current quality snapshot, then validate or load it within one transaction."""
    database = project / "data/warehouse/earthquakes.db"
    with closing(connect(database, "ro" if verify_only else "rw")) as db, db:
        db.execute("BEGIN" if verify_only else "BEGIN IMMEDIATE")
        return load_current(db, project, verify_only=verify_only)
