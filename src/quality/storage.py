"""Publish complete accepted files and their quarantine findings as a single logical snapshot."""

import json
import sqlite3
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from hashlib import file_digest
from pathlib import Path


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def publish(stage: Path, output: Path, database: Path, snapshot: str, failures: list,
            *, connection: sqlite3.Connection | None = None) -> Path:
    """Commit the current-snapshot pointer only after its immutable files are in place."""
    target = output / snapshot
    database.parent.mkdir(parents=True, exist_ok=True)
    own_transaction = connection is None
    manager = closing(sqlite3.connect(database, isolation_level=None, timeout=30)) if own_transaction else nullcontext(connection)
    with manager as db:
        if own_transaction:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
        elif not db.in_transaction:
            raise ValueError("Quality publication requires an active pipeline transaction")
        moved = False
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS quality_snapshots (
                snapshot_id TEXT PRIMARY KEY, validated_at_utc TEXT NOT NULL,
                is_current INTEGER NOT NULL CHECK(is_current IN (0,1)))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS quality_one_current
                          ON quality_snapshots(is_current) WHERE is_current=1""")
            db.execute("""CREATE TABLE IF NOT EXISTS quality_quarantine (
                snapshot_id TEXT NOT NULL REFERENCES quality_snapshots(snapshot_id),
                dataset TEXT NOT NULL, staging_line INTEGER NOT NULL, source_record_id TEXT,
                source_locator TEXT NOT NULL, rule_id TEXT NOT NULL, rejection_reason TEXT NOT NULL,
                record_json TEXT NOT NULL CHECK(json_valid(record_json)), validated_at_utc TEXT NOT NULL,
                PRIMARY KEY(snapshot_id, dataset, staging_line, rule_id))""")
            now = datetime.now(UTC).isoformat()
            db.execute("UPDATE quality_snapshots SET is_current=0 WHERE is_current=1")
            db.execute("""INSERT INTO quality_snapshots VALUES(?,?,1)
                          ON CONFLICT(snapshot_id) DO UPDATE SET is_current=1""", (snapshot, now))
            stamp, = db.execute("SELECT validated_at_utc FROM quality_snapshots WHERE snapshot_id=?",
                                (snapshot,)).fetchone()
            db.execute("DELETE FROM quality_quarantine WHERE snapshot_id=?", (snapshot,))
            db.executemany("INSERT INTO quality_quarantine VALUES(?,?,?,?,?,?,?,?,?)",
                           ((snapshot, *failure, stamp) for failure in failures))
            if target.exists():
                # Reuse only after independently rebuilding and comparing every output.
                expected = {p.name: checksum(p) for p in stage.iterdir()}
                actual = {p.name: checksum(p) for p in target.iterdir()}
                if actual != expected:
                    raise ValueError(f"Previously published quality files differ in {target}")
            else:
                stage.rename(target)
                moved = True
            if own_transaction:
                db.commit()
        except BaseException:
            if moved:
                target.rename(stage)
            if own_transaction:
                db.rollback()
            raise
    return target


def quarantine_findings(dataset: str, line: int, row: dict, key: str, errors: dict) -> list:
    """Store one finding per rule, keyed to the physical staging row even if its ID is absent."""
    locator = f"{row.get('source_file')}#{row.get('source_row')}"
    if not row.get("source_file") or not row.get("source_row"):
        locator = f"{dataset}.jsonl#{line}"
    identifier = row.get(key)
    body = json.dumps(row, ensure_ascii=False, allow_nan=False)
    return [(dataset, line, None if identifier is None else str(identifier), locator, rule, reason, body)
            for rule, reason in errors.items()]
