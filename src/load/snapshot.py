"""Read the hash-bound Milestone 4 report and project its accepted rows for SQLite."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from src.quality.validation import finite, nonblank, positive_id

MONTHS = "January February March April May June July August September October November December".split()


@dataclass
class Snapshot:
    snapshot_id: str
    dates: dict
    places: dict
    facts: dict
    accepted_events: int


def numeric(value, field: str, *, nullable: bool = False):
    if nullable and value is None:
        return None
    if not finite(value):
        raise ValueError(f"Expected finite numeric {field}, received {value!r}")
    return value


def accepted_rows(folder: Path, report: dict, dataset: str, key: str) -> dict:
    """Hash the same bytes that are parsed, rejecting duplicate keys before any upsert."""
    name = f"accepted_{dataset}.jsonl"
    digest = hashlib.sha256()
    rows = {}
    with (folder / name).open("rb") as stream:
        for line_number, line in enumerate(stream, 1):
            digest.update(line)
            try:
                row = json.loads(line)
                identifier = row[key]
                valid = positive_id(identifier) if key == "geoname_id" else nonblank(identifier)
                if not valid or identifier in rows:
                    raise ValueError(f"invalid or duplicate {key}: {identifier!r}")
                rows[identifier] = row
            except (TypeError, KeyError, ValueError) as exc:
                raise ValueError(f"{name} line {line_number}: {exc}") from exc
    if digest.hexdigest() != report["output_sha256"][name]:
        raise ValueError(f"SHA-256 mismatch for {name}")
    if not rows or len(rows) != report["datasets"][dataset]["accepted"]:
        raise ValueError(f"Empty or inconsistent accepted count for {name}: {len(rows)}")
    return rows


def read_snapshot(root: Path, snapshot_id: str) -> Snapshot:
    """Verify identity, counts, types and parent links without changing source measurements."""
    if not re.fullmatch("[a-f0-9]{64}", snapshot_id):
        raise ValueError("Invalid current quality snapshot identifier")
    folder = root / snapshot_id
    report = json.loads((folder / "quality_report.json").read_bytes())
    stated = report.pop("snapshot_id")
    computed = hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest()
    if stated != snapshot_id or computed != snapshot_id or report["reconciliation"] != "passed":
        raise ValueError("Quality report identity or reconciliation mismatch")
    events = accepted_rows(folder, report, "earthquakes", "event_id")
    dates = {}
    for row in events.values():
        day = date.fromisoformat(row["event_date"])
        instant = datetime.fromisoformat(row["event_time_utc"])
        if instant.utcoffset() != timedelta(0) or instant.date() != day or str(day) != row["event_date"]:
            raise ValueError(f"Inconsistent UTC date for {row['event_id']}")
        key = day.year * 10000 + day.month * 100 + day.day
        dates[key] = (key, str(day), day.year, (day.month - 1) // 3 + 1, day.month, MONTHS[day.month-1], day.day)

    places = {}
    for key, row in accepted_rows(folder, report, "populated_places", "geoname_id").items():
        pop = row["population"]
        if pop is not None and (type(pop) is not int or pop < 0):
            raise ValueError(f"Invalid population for place {key}")
        if not all(nonblank(row[k]) for k in ("place_name", "country_code", "feature_code")):
            raise ValueError(f"Missing place attributes for {key}")
        places[key] = (key, row["place_name"], row["country_code"], numeric(row["latitude"], "latitude"),
                       numeric(row["longitude"], "longitude"), pop, row["feature_code"])

    facts = {}
    joined = accepted_rows(folder, report, "earthquake_nearest_places", "event_id")
    if len(joined) != report["accepted_matches"]:
        raise ValueError("Analytical count differs from accepted_matches")
    for key, row in joined.items():
        event = events.get(key)
        if event is None or any(k not in row or type(row[k]) is not type(v) or row[k] != v for k, v in event.items()):
            raise ValueError(f"Missing or inconsistent accepted earthquake for {key}")
        place_id = row["nearest_geoname_id"]
        if not positive_id(place_id) or place_id not in places:
            raise ValueError(f"Unknown accepted place {place_id!r} for {key}")
        if row["match_status"] != "matched" or places[place_id][1:3] != (row["nearest_place_name"], row["nearest_country_code"]):
            raise ValueError(f"Inconsistent accepted match for {key}")
        facts[key] = (key, int(row["event_date"].replace("-", "")), place_id, row["event_time_utc"],
                      numeric(row["magnitude"], "magnitude"), numeric(row["depth_km"], "depth_km", nullable=True),
                      numeric(row["latitude"], "latitude"), numeric(row["longitude"], "longitude"),
                      row["usgs_place_description"], numeric(row["distance_km"], "distance_km"))
    return Snapshot(snapshot_id, dates, places, facts, len(events))
