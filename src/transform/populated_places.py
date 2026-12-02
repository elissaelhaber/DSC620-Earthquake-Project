"""Profile all GeoNames rows; expose class-P candidates with their raw ZIP line numbers."""

import re
from collections import Counter
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from zipfile import ZipFile

from src.extract.geonames import COLUMNS, COUNTRIES
from src.extract.verification import expect
from src.transform.fields import INTEGER, coordinate, missing, number, text_field

FEATURE_CLASSES = frozenset("AHLPRSTUV")


def parse_population(raw, issues: list[str]) -> tuple[int | None, str]:
    """Preserve zero and negative integers and distinguish absence from malformed text."""
    if missing(raw):
        return None, "missing"
    value = number(raw, "population", issues, integer=True)
    if value is None:
        return None, "invalid"
    if value < 0:
        issues.append("negative_population")
        return value, "negative"
    return value, "zero" if value == 0 else "positive"


def stage_place(fields: list[str], country: str, source: str, line: int) -> dict:
    """Return a typed projection with scope and validation flags for one source line."""
    issues, warnings = [], []
    if len(fields) != len(COLUMNS):
        issues.append("invalid_field_count")
    # Padding allows field-level diagnostics on a short record. The original line is retained in the ZIP.
    record = dict(zip(COLUMNS, fields + [None] * max(0, len(COLUMNS) - len(fields))))
    identifier = number(record["geonameid"], "geoname_id", issues, integer=True)
    if identifier is not None and identifier <= 0:
        issues.append("invalid_geoname_id")
    kind = record["feature class"]
    scope = "candidate" if kind == "P" else "excluded"
    if kind not in FEATURE_CLASSES:
        issues.append("invalid_feature_class")
        scope = "undetermined"
    code = text_field(record["country code"], "country_code", issues)
    if code is not None and code != country:
        issues.append("country_code_mismatch")
    feature_code = text_field(record["feature code"], "feature_code", issues)
    if feature_code and not re.fullmatch(r"[A-Z][A-Z0-9]*", feature_code):
        issues.append("invalid_feature_code")
    population, status = parse_population(record["population"], issues)
    for key in ("elevation", "dem"):
        if not missing(record[key]) and not INTEGER.fullmatch(record[key]):
            warnings.append(f"invalid_{key}_format")
    try:
        modified = record["modification date"] or ""
        if date.fromisoformat(modified).isoformat() != modified:
            raise ValueError
    except ValueError:
        warnings.append("invalid_modification_date")
    return {"geoname_id": identifier, "place_name": text_field(record["name"], "place_name", issues),
            "country_code": code, "latitude": coordinate(record["latitude"], "latitude", issues),
            "longitude": coordinate(record["longitude"], "longitude", issues),
            "population": population, "population_status": status, "feature_code": feature_code,
            "feature_class": kind, "scope": scope, "source_file": source, "source_row": line,
            "issues": issues, "warnings": warnings}


def read_places(root: Path, folder: Path, manifest: dict) -> Iterator[tuple[str, dict]]:
    """Count IDs in a streaming first pass so duplicates are flagged across all three files."""
    entries = manifest["countries"]
    expect(sorted(e["country_code"] for e in entries), sorted(COUNTRIES), "GeoNames countries")
    ids = Counter()
    for entry in entries:
        code = entry["country_code"]
        with ZipFile(folder / entry["path"]) as archive, archive.open(f"{code}.txt") as stream:
            for line in stream:
                token = line.split(b"\t", 1)[0].decode("utf-8", errors="replace")
                identifier = number(token, "geoname_id", [], integer=True)
                if identifier is not None:
                    ids[identifier] += 1
    for entry in entries:
        code = entry["country_code"]
        path = folder / entry["path"]
        source = path.relative_to(root).as_posix()
        total = candidates = 0
        with ZipFile(path) as archive, archive.open(f"{code}.txt") as stream:
            for total, raw in enumerate(stream, 1):
                try:
                    line = raw.decode("utf-8")
                    encoding_error = False
                except UnicodeDecodeError:
                    line = raw.decode("utf-8", errors="replace")
                    encoding_error = True
                row = stage_place(line.rstrip("\r\n").split("\t"), code, source, total)
                if encoding_error:
                    row["issues"].append("invalid_utf8")
                if ids[row["geoname_id"]] > 1:
                    row["issues"].append("duplicate_geoname_id")
                candidates += row["scope"] == "candidate"
                yield code, row
        expect(total, entry["total_records"], f"{code} total rows")
        expect(candidates, entry["populated_place_records"], f"{code} class P rows")
