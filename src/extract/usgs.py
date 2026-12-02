"""Extract USGS earthquake catalog responses for inclusive UTC calendar dates.

The default rectangle defines an Eastern Mediterranean study region. It covers
portions of the region rather than the complete territories of Lebanon, Turkey,
and Cyprus. One directory per requested date range holds the latest successful
run for those dates, including its filters, source bodies, and manifest.
"""

import argparse
import hashlib
import json
import logging
import math
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SERVICE = "https://earthquake.usgs.gov/fdsnws/event/1"
RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw" / "usgs"
MAX_EVENTS = 20_000
MS = timedelta(milliseconds=1)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
LOG = logging.getLogger(__name__)


class ExtractionError(Exception):
    """The requested extraction could not be verified as complete."""


def utc_text(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class Window:
    """UTC interval with an inclusive start and an exclusive stop."""

    start: datetime
    stop: datetime

    def parameters(self) -> dict:
        # USGS includes both endpoints and reports event times in milliseconds.
        return {"starttime": utc_text(self.start), "endtime": utc_text(self.stop - MS)}

    def filename_stem(self) -> str:
        if self.start.time() == self.stop.time() == time.min:
            return f"{self.start.date()}_{(self.stop - MS).date()}"
        return "_".join(t.replace(":", "") for t in self.parameters().values())


def monthly_windows(start: date, end: date) -> Iterator[Window]:
    """Cover both requested dates, clipping the first and last calendar months."""
    if start > end or end == date.max:
        raise ValueError("end date must be on or after start date and before 9999-12-31")
    cursor = datetime.combine(start, time.min, UTC)
    stop = datetime.combine(end + timedelta(days=1), time.min, UTC)
    while cursor < stop:
        boundary = stop
        if (cursor.year, cursor.month) != (end.year, end.month):
            year = cursor.year + (cursor.month == 12)
            boundary = cursor.replace(year=year, month=cursor.month % 12 + 1, day=1)
        yield Window(cursor, boundary)
        cursor = boundary


def make_session() -> requests.Session:
    """Retry transient GET failures with backoff and honor Retry-After."""
    retry = Retry(total=3, backoff_factor=1, allowed_methods={"GET"},
                  status_forcelist=(429, 500, 502, 503, 504))
    session = requests.Session()
    session.headers.update({"User-Agent": "DSC620-earthquake-extractor/1.0",
                            "Accept-Encoding": "identity"})
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def fetch(session: requests.Session, method: str, params: dict) -> requests.Response:
    try:
        response = session.get(f"{SERVICE}/{method}", params=params, timeout=(10, 90))
        response.raise_for_status()
        return response
    except requests.RequestException as exc:
        raise ExtractionError(f"{method} {params['starttime']} to {params['endtime']}: {exc}") from exc


def validate_geojson(body: bytes, window: Window, expected: int) -> list[str]:
    """Check the USGS envelope, counts, IDs, and window membership without editing data."""
    doc = json.loads(body)
    if not isinstance(doc, dict) or doc.get("type") != "FeatureCollection":
        raise ValueError("expected a GeoJSON FeatureCollection")
    features = doc.get("features")
    metadata = doc.get("metadata")
    if not isinstance(features, list) or not isinstance(metadata, dict):
        raise ValueError("expected a features array and metadata object")
    count = metadata.get("count")
    if type(count) is not int or count != len(features) or count != expected:
        raise ValueError(f"count disagreement: /count={expected}, metadata={count}, features={len(features)}")

    start_ms = (window.start - EPOCH) // MS
    stop_ms = (window.stop - EPOCH) // MS
    ids = []
    for index, feature in enumerate(features):
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise ValueError(f"invalid Feature at index {index}")
        event_id = feature.get("id")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError(f"missing event ID at index {index}")
        props, geometry = feature.get("properties"), feature.get("geometry")
        if not isinstance(props, dict) or not isinstance(geometry, dict) or geometry.get("type") != "Point":
            raise ValueError(f"expected properties and Point geometry for {event_id}")
        coords = geometry.get("coordinates")
        if (not isinstance(coords, list) or len(coords) < 2
                or any(type(value) not in (int, float) for value in coords)):
            raise ValueError(f"invalid Point coordinates for {event_id}")
        timestamp = props.get("time")
        if type(timestamp) is not int or not start_ms <= timestamp < stop_ms:
            raise ValueError(f"missing or out-of-window event time for {event_id}")
        ids.append(event_id)
    return ids


def save_body(directory: Path, name: str, response: requests.Response, params: dict) -> dict:
    """Save the original response body in staging and describe it for the manifest."""
    (directory / name).write_bytes(response.content)
    return {"path": name, "url": response.url, "parameters": params,
            "status_code": response.status_code, "extracted_at_utc": utc_text(datetime.now(UTC)),
            "sha256": hashlib.sha256(response.content).hexdigest()}


def extract_window(session: requests.Session, window: Window, filters: dict, stage: Path,
                   counts: list, downloads: list, ids: Counter) -> int:
    """Count first, bisect oversized windows, and verify every downloaded feature."""
    params = {**filters, **window.parameters(), "format": "geojson"}
    response = fetch(session, "count", params)
    stem = window.filename_stem()
    try:
        payload = response.json()
        expected = payload.get("count") if isinstance(payload, dict) else None
        if type(expected) is not int or expected < 0:
            raise ValueError("expected a non-negative integer from /count")
        counts.append({**save_body(stage, f"count_{stem}.json", response, params),
                       "record_count": expected})
        if expected > MAX_EVENTS:
            half_ms = ((window.stop - window.start) // MS) // 2
            if half_ms == 0:
                raise ValueError(f"{expected} events in one millisecond exceeds the query limit")
            middle = window.start + half_ms * MS
            LOG.info("Splitting %s (%d events)", stem, expected)
            left = extract_window(session, Window(window.start, middle), filters, stage, counts, downloads, ids)
            right = extract_window(session, Window(middle, window.stop), filters, stage, counts, downloads, ids)
            if left + right != expected:
                raise ValueError(f"subwindow total {left + right} differs from parent count {expected}")
            return expected

        # Omit limit: USGS must reject an oversized query instead of truncating it.
        query = {**params, "orderby": "time-asc"}
        response = fetch(session, "query", query)
        if response.status_code == 204 and expected == 0 and not response.content:
            event_ids = []
            name = f"events_{stem}.empty"  # A 204 has no GeoJSON document to serialize.
        else:
            event_ids = validate_geojson(response.content, window, expected)
            name = f"events_{stem}.geojson"
        downloads.append({**save_body(stage, name, response, query), "record_count": len(event_ids)})
        ids.update(event_ids)
        LOG.info("%s: source %d, retrieved %d", stem, expected, len(event_ids))
        return expected
    except (ValueError, OSError) as exc:
        raise ExtractionError(f"{stem}: {exc}") from exc


def publish(stage: Path, target: Path) -> None:
    """Swap complete range directories under a short-lived per-range writer lock."""
    lock = target.with_suffix(".lock")
    backup = target.with_suffix(".previous")
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise ExtractionError(f"Publication locked at {lock}. Check for an active writer.") from exc
    try:
        if backup.exists():
            raise ExtractionError(f"Interrupted publication. Inspect previous snapshot at {backup}.")
        if target.exists():
            target.rename(backup)
        try:
            stage.rename(target)
        except OSError:
            if backup.exists():
                backup.rename(target)
            raise
        if backup.exists():
            # TemporaryDirectory cleans up the superseded snapshot on exit.
            backup.rename(stage)
    finally:
        lock.rmdir()


def extract(session: requests.Session, start: date, end: date, filters: dict,
            output: Path = RAW_DIR) -> Path:
    """Stage and verify an entire range before publishing its manifest and raw files."""
    windows = list(monthly_windows(start, end))
    target = output / f"{start}_{end}"
    # An open UTC day can gain events even when every current source count matches.
    status = "complete" if end < datetime.now(UTC).date() else "provisional"
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".usgs-", dir=output) as temp:
        stage = Path(temp) / "snapshot"
        stage.mkdir()
        counts, downloads = [], []
        ids = Counter()
        source_total = sum(extract_window(session, w, filters, stage, counts, downloads, ids)
                           for w in windows)
        duplicates = {key: n for key, n in ids.items() if n > 1}
        if duplicates:
            raise ExtractionError(f"Retrieved {ids.total()} records, {len(ids)} unique IDs. "
                                  f"Duplicate event IDs (occurrences): {duplicates}")
        summary = {"source_count": source_total, "retrieved_count": ids.total(),
                   "unique_event_ids": len(ids), "duplicate_event_ids": duplicates}
        manifest = {"status": status, "completed_at_utc": utc_text(datetime.now(UTC)),
                    "start_date_utc": str(start), "end_date_utc_inclusive": str(end),
                    "filters": filters, "monthly_windows": len(windows), "summary": summary,
                    "count_responses": counts, "event_responses": downloads}
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
        publish(stage, target)
    if status == "provisional":
        LOG.warning("Requested period was still open at extraction time. Rerun after %s UTC.", end)
    LOG.info("%s: %d retrieved, %d unique IDs, 0 duplicate IDs. Manifest: %s",
             status.capitalize(), ids.total(), len(ids), target / "manifest.json")
    return target / "manifest.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-date", type=date.fromisoformat, default=date(2020, 1, 1))
    parser.add_argument("--end-date", type=date.fromisoformat, default=date(2026, 12, 2),
                        help="inclusive UTC date (default: 2026-12-02)")
    parser.add_argument("--min-magnitude", type=float, default=4.0)
    parser.add_argument("--min-latitude", type=float, default=32)
    parser.add_argument("--max-latitude", type=float, default=43)
    parser.add_argument("--min-longitude", type=float, default=27)
    parser.add_argument("--max-longitude", type=float, default=43)
    parser.add_argument("--dry-run", action="store_true", help="print planned UTC windows and exit")
    args = parser.parse_args(argv)
    if not -90 <= args.min_latitude < args.max_latitude <= 90:
        parser.error("latitudes must increase within [-90, 90]")
    if not -360 <= args.min_longitude < args.max_longitude <= 360:
        parser.error("longitudes must increase within [-360, 360]")
    if not math.isfinite(args.min_magnitude):
        parser.error("minimum magnitude must be finite")
    filters = {"minmagnitude": args.min_magnitude, "minlatitude": args.min_latitude,
               "maxlatitude": args.max_latitude, "minlongitude": args.min_longitude,
               "maxlongitude": args.max_longitude, "eventtype": "earthquake"}
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        if args.dry_run:
            for window in monthly_windows(args.start_date, args.end_date):
                print(*window.parameters().values(), sep=" through ")
        else:
            with make_session() as session:
                extract(session, args.start_date, args.end_date, filters)
    except (ExtractionError, OSError, ValueError) as exc:
        LOG.error("Extraction failed: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
