"""Stage every USGS feature with its original file and one-based feature position."""

import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from src.extract.verification import STUDY_FILTERS, expect
from src.transform.fields import coordinate, mark_duplicates, missing, number, text_field


def utc_timestamp(value, issues: list[str]) -> datetime | None:
    """Interpret USGS integer Unix milliseconds in UTC, retaining millisecond precision."""
    if type(value) is int:
        try:
            return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=value)
        except OverflowError:
            pass
    issues.append("missing_event_time" if missing(value) else "invalid_event_time")
    return None


def stage_event(feature, source: str, index: int, start: date, end: date) -> dict:
    """Parse a source feature; issues affect eligibility but never erase its staging row."""
    issues, warnings = [], []
    feature = feature if isinstance(feature, dict) else {}
    if feature.get("type") != "Feature":
        issues.append("invalid_feature")
    props = feature.get("properties")
    props = props if isinstance(props, dict) else {}
    geom = feature.get("geometry")
    geom = geom if isinstance(geom, dict) else {}
    if geom.get("type") != "Point":
        issues.append("invalid_geometry")
    coords = geom.get("coordinates")
    coords = coords if isinstance(coords, list) else []
    lon_raw, lat_raw, depth_raw = (coords + [None] * 3)[:3]
    lon = coordinate(lon_raw, "longitude", issues)
    lat = coordinate(lat_raw, "latitude", issues)
    depth = number(depth_raw, "depth_km", issues)
    mag = number(props.get("mag"), "magnitude", issues)
    when = utc_timestamp(props.get("time"), issues)
    kind = text_field(props.get("type"), "event_type", issues)
    if kind is not None and kind != STUDY_FILTERS["eventtype"]:
        issues.append("outside_event_type")
    if mag is not None and mag < STUDY_FILTERS["minmagnitude"]:
        issues.append("below_minimum_magnitude")
    if lat is not None and lon is not None and not (
        STUDY_FILTERS["minlatitude"] <= lat <= STUDY_FILTERS["maxlatitude"] and
        STUDY_FILTERS["minlongitude"] <= lon <= STUDY_FILTERS["maxlongitude"]
    ):
        issues.append("outside_study_region")
    if when and not start <= when.date() <= end:
        issues.append("outside_study_dates")
    if depth is not None and depth < 0:
        warnings.append("negative_depth")
    return {"event_id": text_field(feature.get("id"), "event_id", issues),
            "event_time_utc": when.isoformat(timespec="milliseconds").replace("+00:00", "Z") if when else None,
            "event_date": str(when.date()) if when else None, "magnitude": mag, "depth_km": depth,
            "latitude": lat, "longitude": lon, "event_type": kind,
            "usgs_place_description": text_field(props.get("place"), "place_description", warnings),
            "source_file": source, "source_row": index, "issues": issues, "warnings": warnings}


def read_events(root: Path, folder: Path, manifest: dict, start: date, end: date) -> list[dict]:
    """Follow manifest order once; the proposal and overlapping sample are outside this input."""
    rows = []
    for entry in manifest["event_responses"]:
        path = folder / entry["path"]
        body = path.read_bytes()
        if entry["status_code"] == 204 and not body:
            features = []
        else:
            doc = json.loads(body)
            expect(doc["type"], "FeatureCollection", path.name)
            features = doc["features"]
            if not isinstance(features, list):
                raise ValueError(f"{path.name}: expected features array")
        expect(len(features), entry["record_count"], path.name)
        source = path.relative_to(root).as_posix()
        rows.extend(stage_event(f, source, i, start, end) for i, f in enumerate(features, 1))
    expect(len(rows), manifest["summary"]["retrieved_count"], "USGS input rows")
    mark_duplicates(rows, "event_id", Counter(r["event_id"] for r in rows))
    return rows
