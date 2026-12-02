"""Read-only verification of the production snapshots for the DSC 620 study."""

import hashlib
import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from src.extract import geonames, usgs

STUDY_FILTERS = {"minmagnitude": 4.0, "minlatitude": 32, "maxlatitude": 43,
                 "minlongitude": 27, "maxlongitude": 43, "eventtype": "earthquake"}


def expect(actual, expected, label: str) -> None:
    """Report both sides of a discrepancy, including the field or file involved."""
    if actual != expected or (type(expected) is int and type(actual) is not int):
        raise ValueError(f"{label}: expected {expected!r}, found {actual!r}")


def timestamp(value: str, latest: datetime) -> datetime:
    """Require a UTC provenance timestamp no later than its enclosing operation."""
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() != timedelta(0) or stamp > latest:
        raise ValueError(f"inconsistent UTC timestamp {value!r} (latest {latest.isoformat()})")
    return stamp


def index_entries(entries: list, key: str) -> dict:
    """Reject duplicate manifest entries before indexing them."""
    result = {entry[key]: entry for entry in entries}
    expect(len(result), len(entries), f"distinct manifest entries by {key}")
    return result


def check_response(path: Path, entry: dict, method: str, params: dict, completed: datetime) -> bytes:
    """Verify the raw body and the recorded HTTP request that produced it."""
    expect(entry["parameters"], params, f"{path.name} request parameters")
    url = urlsplit(entry["url"])
    expect(url._replace(query="").geturl(), f"{usgs.SERVICE}/{method}", f"{path.name} endpoint")
    expect(sorted(parse_qsl(url.query, keep_blank_values=True)),
           sorted((k, str(v)) for k, v in entry["parameters"].items()), f"{path.name} URL query")
    timestamp(entry["extracted_at_utc"], completed)
    body = path.read_bytes()
    expect(hashlib.sha256(body).hexdigest(), entry["sha256"], f"{path.name} SHA-256")
    return body


def check_study_region(body: bytes, filters: dict) -> None:
    """Verify the actual event locations, magnitudes and types against the request."""
    for event in json.loads(body)["features"]:
        lon, lat = event["geometry"]["coordinates"][:2]
        props = event["properties"]
        if not (filters["minlatitude"] <= lat <= filters["maxlatitude"] and
                filters["minlongitude"] <= lon <= filters["maxlongitude"]):
            raise ValueError(f"{event['id']} falls outside the study rectangle")
        magnitude = props.get("mag")
        if type(magnitude) not in (int, float) or not magnitude >= filters["minmagnitude"]:
            raise ValueError(f"{event['id']} fails the minimum magnitude filter")
        expect(props.get("type"), filters["eventtype"], f"{event['id']} event type")


def verify_usgs(path: Path, start: date, end: date) -> dict:
    """Reconstruct the requested windows and reconcile saved counts against event IDs."""
    manifest = json.loads(path.read_bytes())
    completed = timestamp(manifest["completed_at_utc"], datetime.now(UTC))
    expect(manifest["status"], "complete", "USGS snapshot status")
    if completed.date() <= end:
        raise ValueError("USGS snapshot completed before the requested UTC end day had closed")
    expect(manifest["start_date_utc"], str(start), "USGS start date")
    expect(manifest["end_date_utc_inclusive"], str(end), "USGS inclusive end date")
    expect(manifest["filters"], STUDY_FILTERS, "USGS study filters")
    windows = list(usgs.monthly_windows(start, end))
    expect(manifest["monthly_windows"], len(windows), "monthly windows")
    counts = index_entries(manifest["count_responses"], "path")
    events = index_entries(manifest["event_responses"], "path")
    files_checked = len(counts) + len(events)
    ids = Counter()

    def verify_window(window: usgs.Window) -> int:
        stem = window.filename_stem()
        params = {**STUDY_FILTERS, **window.parameters(), "format": "geojson"}
        name = f"count_{stem}.json"
        entry = counts.pop(name)
        expect(entry["status_code"], 200, f"{name} HTTP status")
        body = check_response(path.parent / name, entry, "count", params, completed)
        count = json.loads(body)["count"]
        if type(count) is not int or count < 0:
            raise ValueError(f"{name}: invalid source count {count!r}")
        expect(entry["record_count"], count, f"{name} record count")

        # Match the extractor's millisecond bisection. Only leaf queries contain events.
        if count > usgs.MAX_EVENTS:
            half = ((window.stop - window.start) // usgs.MS) // 2
            if half == 0:
                raise ValueError(f"{name}: unsplittable oversized window")
            mid = window.start + half * usgs.MS
            children = verify_window(usgs.Window(window.start, mid)) + verify_window(usgs.Window(mid, window.stop))
            expect(children, count, f"{name} child counts")
            return count

        name = f"events_{stem}.geojson"
        if name not in events and count == 0:
            name = f"events_{stem}.empty"
        entry = events.pop(name)
        body = check_response(path.parent / name, entry, "query", {**params, "orderby": "time-asc"}, completed)
        expect(entry["record_count"], count, f"{name} source vs retrieved count")
        if name.endswith(".empty"):
            expect(entry["status_code"], 204, f"{name} HTTP status")
            expect(body, b"", name)
        else:
            expect(entry["status_code"], 200, f"{name} HTTP status")
            try:
                ids.update(usgs.validate_geojson(body, window, count))
                check_study_region(body, params)
            except ValueError as exc:
                raise ValueError(f"{name}: {exc}") from exc
        return count

    source_count = sum(verify_window(window) for window in windows)
    if counts or events:
        raise ValueError(f"unexpected response windows: {list(counts) + list(events)}")
    duplicates = {key: n for key, n in ids.items() if n > 1}
    if duplicates:
        raise ValueError(f"duplicate event IDs: {duplicates}")
    summary = {"source_count": source_count, "retrieved_count": ids.total(),
               "unique_event_ids": len(ids), "duplicate_event_ids": duplicates}
    for key, value in summary.items():
        expect(manifest["summary"][key], value, f"USGS summary {key}")
    return {**summary, "monthly_windows": len(windows), "checksums_passed": files_checked,
            "extracted_at_utc": completed.isoformat(),
            "validation": "SHA-256, metadata, UTC coverage, study filters, source counts, GeoJSON and IDs passed"}


def verify_geonames(path: Path) -> dict:
    """Reopen each ZIP, validate all country rows, and reconcile the manifest totals."""
    manifest = json.loads(path.read_bytes())
    expect(manifest["source"], "GeoNames", "source name")
    completed = timestamp(manifest["completed_at_utc"], datetime.now(UTC))
    entries = index_entries(manifest["countries"], "country_code")
    expect(sorted(entries), sorted(geonames.COUNTRIES), "GeoNames country set")
    countries = {}
    for code in geonames.COUNTRIES:
        entry = entries[code]
        archive = path.with_name(f"{code}.zip")
        expect(entry["path"], archive.name, f"{code} archive path")
        url = f"{geonames.DUMP_URL}/{archive.name}"
        expect(entry["source_url"], url, f"{code} source URL")
        response_url = urlsplit(entry["response_url"])
        if response_url.scheme != "https" or not response_url.hostname:
            raise ValueError(f"{code}: invalid response URL")
        timestamp(entry["downloaded_at_utc"], completed)
        with archive.open("rb") as stream:
            expect(hashlib.file_digest(stream, "sha256").hexdigest(), entry["sha256"], f"{code} SHA-256")
        expect(entry["size_bytes"], archive.stat().st_size, f"{code} file size")
        total, places = geonames.count_records(archive, code)
        expect(entry["total_records"], total, f"{code} records")
        expect(entry["populated_place_records"], places, f"{code} populated places")
        countries[code] = {"total_records": total, "populated_place_records": places,
                           "url": url, "path": str(archive)}
    totals = {}
    for key in ("total_records", "populated_place_records"):
        totals[key] = sum(country[key] for country in countries.values())
        expect(manifest[key], totals[key], f"GeoNames {key}")
    return {**totals, "countries": countries, "checksums_passed": len(countries),
            "extracted_at_utc": completed.isoformat(),
            "validation": "SHA-256, metadata, file sizes, ZIP integrity, country codes and record counts passed"}
