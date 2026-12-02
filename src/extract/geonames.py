"""Download and verify the GeoNames country dumps for Lebanon, Turkey, and Cyprus.

Run from the project root with `python -m src.extract.geonames`. The three
original ZIPs and their manifest form one snapshot under data/raw/geonames/.
Paths in the manifest are relative to its directory.
"""

import hashlib
import io
import json
import logging
import zipfile
import zlib
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import requests

from src.extract.usgs import ExtractionError, make_session, publish

DUMP_URL = "https://download.geonames.org/export/dump"
COUNTRIES = ("LB", "TR", "CY")
RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw" / "geonames"
LOG = logging.getLogger(__name__)

# Column order from https://download.geonames.org/export/dump/readme.txt
COLUMNS = (
    "geonameid", "name", "asciiname", "alternatenames", "latitude", "longitude",
    "feature class", "feature code", "country code", "cc2", "admin1 code",
    "admin2 code", "admin3 code", "admin4 code", "population", "elevation",
    "dem", "timezone", "modification date",
)
COUNTRY_INDEX = COLUMNS.index("country code")
CLASS_INDEX = COLUMNS.index("feature class")


def count_records(path: Path, country: str) -> tuple[int, int]:
    """Check ZIP integrity and count all records and feature-class P records."""
    member = f"{country}.txt"
    with zipfile.ZipFile(path) as archive:
        if archive.namelist().count(member) != 1:
            raise ValueError(f"expected exactly one {member} in {path.name}")
        # Ancillary files belong to the raw archive and must pass CRC checks too.
        corrupt = archive.testzip()
        if corrupt is not None:
            raise ValueError(f"CRC check failed for {corrupt}")
        total = populated = 0
        with archive.open(member) as binary, io.TextIOWrapper(binary, encoding="utf-8") as rows:
            for line_number, line in enumerate(rows, start=1):
                # GeoNames uses literal tabs. Quotes in place names are ordinary text.
                fields = line.removesuffix("\n").split("\t")
                if len(fields) != len(COLUMNS):
                    raise ValueError(f"{member} line {line_number}: expected {len(COLUMNS)} "
                                     f"columns, found {len(fields)}")
                if fields[COUNTRY_INDEX] != country:
                    raise ValueError(f"{member} line {line_number}: expected country {country}, "
                                     f"found {fields[COUNTRY_INDEX]!r}")
                total += 1
                if fields[CLASS_INDEX] == "P":
                    populated += 1
    if total == 0:
        raise ValueError(f"{member} is empty")
    return total, populated


def download_country(session: requests.Session, country: str, stage: Path) -> dict:
    """Stream one archive into staging and return its verified provenance."""
    path = stage / f"{country}.zip"
    source_url = f"{DUMP_URL}/{path.name}"
    LOG.info("Downloading %s", source_url)
    digest = hashlib.sha256()
    try:
        with session.get(source_url, stream=True, timeout=(10, 90)) as response:
            response.raise_for_status()
            if response.status_code != 200 or "Content-Range" in response.headers:
                raise ValueError(f"expected a full HTTP 200 response, received {response.status_code}")
            with path.open("wb") as out:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    out.write(chunk)
                    digest.update(chunk)
            size = path.stat().st_size
            length = response.headers.get("Content-Length")
            # Content-Length refers to encoded bytes if HTTP compression is used.
            if length is not None and response.headers.get("Content-Encoding", "identity") == "identity":
                if size != int(length):
                    raise ValueError(f"expected {length} archive bytes, received {size}")
            downloaded_at = datetime.now(UTC).isoformat()
            final_url = response.url
        total, populated = count_records(path, country)
    except (requests.RequestException, OSError, ValueError, zipfile.BadZipFile,
            EOFError, RuntimeError, zlib.error) as exc:
        raise ExtractionError(f"{country} ({source_url}): {exc}") from exc
    LOG.info("%s: %d total records, %d populated places", country, total, populated)
    return {
        "country_code": country,
        "source_url": source_url,
        "response_url": final_url,
        "downloaded_at_utc": downloaded_at,
        "path": path.name,
        "size_bytes": size,
        "sha256": digest.hexdigest(),
        "total_records": total,
        "populated_place_records": populated,
    }


def extract(session: requests.Session, output: Path = RAW_DIR) -> Path:
    """Publish the three verified country files and manifest together on success."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".geonames-", dir=output.parent) as temp:
        stage = Path(temp) / "snapshot"
        stage.mkdir()
        sources = [download_country(session, code, stage) for code in COUNTRIES]
        manifest = {
            "source": "GeoNames",
            "completed_at_utc": datetime.now(UTC).isoformat(),
            "countries": sources,
            "total_records": sum(s["total_records"] for s in sources),
            "populated_place_records": sum(s["populated_place_records"] for s in sources),
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
        publish(stage, output)
    return output / "manifest.json"


def main() -> int:
    """Run the extraction and return a nonzero exit status on failure."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        with make_session() as session:
            manifest = extract(session)
    except (ExtractionError, OSError) as exc:
        LOG.error("GeoNames extraction failed: %s", exc)
        return 1
    LOG.info("Published all three country archives. Manifest: %s", manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
