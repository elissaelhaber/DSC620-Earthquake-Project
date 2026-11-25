from __future__ import annotations

import csv
import hashlib
import io
import json
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Output locations are relative to the project folder where the script runs.
RAW_DIR = Path("data/raw")
PROOF_DIR = Path("data/proof")
USGS_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
GEONAMES_URL = "https://download.geonames.org/export/dump/LB.zip"

# A fixed date range makes the proposal extraction reproducible. The limit
# caps this initial proof at 200 events; the final pipeline will extract more.
USGS_PARAMS = {
    "format": "geojson",
    "starttime": "2024-01-01",
    "endtime": "2026-11-10",
    "minmagnitude": 4,
    "minlatitude": 32,
    "maxlatitude": 43,
    "minlongitude": 27,
    "maxlongitude": 43,
    "orderby": "time",
    "limit": 200,
}


def session_with_retries() -> requests.Session:
    """Build a reusable HTTP session with identification and retry handling.

    Retries transient errors (including rate limits) and respects any
    Retry-After header supplied by the data provider.

    Returns:
        Configured requests.Session for both source downloads.
    """
    session = requests.Session()
    session.headers.update(
        {"User-Agent": "DSC620-university-project/1.0 (academic data extraction)"}
    )
    retries = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        respect_retry_after_header=True,
    )
    session.mount("https://", HTTPAdapter(max_retries=retries))
    return session


def download(session: requests.Session, url: str, target: Path, params=None):
    """Download a source file and preserve its response body unchanged.

    Args:
        session: Configured HTTP session.
        url: Source endpoint or downloadable file URL.
        target: Destination path in the raw-data directory.
        params: Optional HTTP query parameters (used for the USGS API).

    Returns:
        Final request URL, including query parameters when supplied.

    Raises:
        requests.HTTPError: If the response has an unsuccessful HTTP status.
    """
    response = session.get(url, params=params, timeout=90)
    response.raise_for_status()
    target.write_bytes(response.content)  # Preserve the response body untouched.
    return response.url


def write_csv(path: Path, fieldnames: list[str], records: list[dict]):
    """Save selected proof records in a consistently ordered UTF-8 CSV.

    The CSVs are derived evidence; original downloaded data remains in raw/.
    UTF-8 with BOM makes accented place names display reliably in Excel.
    """
    with path.open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.DictWriter(out, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)


def extract_usgs(session: requests.Session) -> dict:
    """Download earthquake events and prepare a 50-record proposal sample.

    USGS supplies GeoJSON: each event contains an ID, properties (including
    magnitude and timestamp), and geographic coordinates.

    Returns:
        Source metadata and record counts for the extraction manifest.
    """
    raw_path = RAW_DIR / "usgs_earthquakes.geojson"
    url = download(session, USGS_URL, raw_path, USGS_PARAMS)
    doc = json.loads(raw_path.read_bytes())
    features = doc.get("features", [])
    if len(features) < 50:
        raise RuntimeError(f"USGS returned only {len(features)} events; at least 50 needed")

    # The required proof
    proof = []
    for item in features[:50]:
        props = item.get("properties") or {}
        # GeoJSON coordinates are [longitude, latitude, depth], not lat/lon.
        coords = (item.get("geometry") or {}).get("coordinates") or [None, None, None]
        # USGS timestamps are Unix milliseconds; the CSV uses UTC ISO 8601.
        timestamp = props.get("time")
        observed_utc = (
            datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc).isoformat()
            if timestamp is not None else ""
        )
        proof.append({
            "event_id": item.get("id"),
            "event_time_utc": observed_utc,
            "magnitude": props.get("mag"),
            "place": props.get("place"),
            "latitude": coords[1],
            "longitude": coords[0],
            "depth_km": coords[2],
        })
    out_path = PROOF_DIR / "usgs_50_real_records.csv"
    write_csv(out_path, list(proof[0]), proof)
    # Include a SHA-256 checksum to document the exact downloaded raw file.
    return {
        "source": "USGS Earthquake Catalog (API)",
        "url": url,
        "raw_file": str(raw_path),
        "raw_sha256": hashlib.sha256(raw_path.read_bytes()).hexdigest(),
        "records_returned": len(features),
        "proof_file": str(out_path),
        "proof_records": len(proof),
        "example": proof[0],
    }


def extract_geonames(session: requests.Session) -> dict:
    """Download Lebanon's GeoNames archive and sample 50 populated places.

    Reads the TSV file inside the ZIP without modifying the original archive.
    GeoNames uses feature class 'P' to identify populated places.

    Returns:
        Source metadata and populated-place record counts for the manifest.
    """
    raw_path = RAW_DIR / "geonames_LB.zip"
    url = download(session, GEONAMES_URL, raw_path)
    proof = []
    count_places = 0
    with zipfile.ZipFile(raw_path) as archive:
        with archive.open("LB.txt") as binary_stream:
            rows = csv.reader(io.TextIOWrapper(binary_stream, encoding="utf-8"), delimiter="\t")
            for row in rows:
                # Skip malformed rows and non-populated features (e.g. hills).
                if len(row) < 19 or row[6] != "P":
                    continue  # Feature class P = populated place.
                count_places += 1
                # Count all valid places, but export only 50 for proposal proof.
                if len(proof) < 50:
                    proof.append({
                        "geoname_id": row[0],
                        "place_name": row[1],
                        "latitude": row[4],
                        "longitude": row[5],
                        "country": row[8],
                        "population": row[14],
                        "feature_code": row[7],
                    })
    if count_places < 50:
        raise RuntimeError(f"GeoNames contains only {count_places} populated places; 50 needed")
    out_path = PROOF_DIR / "geonames_50_real_records.csv"
    write_csv(out_path, list(proof[0]), proof)
    return {
        "source": "GeoNames Lebanon (downloadable ZIP/TXT file)",
        "url": url,
        "raw_file": str(raw_path),
        "raw_sha256": hashlib.sha256(raw_path.read_bytes()).hexdigest(),
        "records_returned": count_places,
        "proof_file": str(out_path),
        "proof_records": len(proof),
        "example": proof[0],
    }


def main() -> None:
    """Run the two extractions and record their outputs in a manifest.

    Existing output files are replaced on rerun rather than appended to,
    keeping the proof files free of duplicates from previous executions.
    """
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    PROOF_DIR.mkdir(parents=True, exist_ok=True)
    session = session_with_retries()
    print("Downloading USGS data...")
    usgs = extract_usgs(session)
    print("Downloading GeoNames Lebanon data...")
    geonames = extract_geonames(session)
    # The manifest provides provenance: extraction time, source URLs,
    # downloaded-file checksums, and raw/proof record counts.
    manifest = {
        "extracted_at_utc": datetime.now(timezone.utc).isoformat(),
        "sources": [usgs, geonames],
    }
    manifest_path = RAW_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    print("\nPROPOSAL PROOF: TWO DIFFERENT SOURCE TYPES")
    for source in manifest["sources"]:
        print(f"\nSource: {source['source']}")
        print(f"Real records found: {source['records_returned']}")
        print(f"Real records saved as proof: {source['proof_records']}")
        print(f"Proof CSV: {source['proof_file']}")
        print(f"Example record: {source['example']}")
    print(f"\nManifest: {manifest_path}")
    print("Capture the console output and retain both 50-row CSV proof files.")


if __name__ == "__main__":
    main()
