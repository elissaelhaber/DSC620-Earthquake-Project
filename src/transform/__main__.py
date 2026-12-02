"""Build a complete Milestone 3 staging snapshot from local production files."""

import argparse
import hashlib
import json
import logging
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from src.extract.integrated import END, PROJECT, START
from src.extract.usgs import publish
from src.extract.verification import STUDY_FILTERS, expect
from src.transform.earthquakes import read_events
from src.transform.matching import join_earthquakes
from src.transform.populated_places import read_places
from src.transform.profiling import distribution, markdown, profile_events, profile_places
from src.transform.sqlite_staging import materialize


def check_files(folder: Path, entries: list[dict]) -> None:
    """Verify input identity independently of record quality, so damaged rows can still be profiled."""
    seen = set()
    for entry in entries:
        name = entry["path"]
        if not name or Path(name).name != name or name in seen:
            raise ValueError(f"Invalid or repeated manifest path: {name!r}")
        seen.add(name)
        with (folder / name).open("rb") as stream:
            expect(hashlib.file_digest(stream, "sha256").hexdigest(), entry["sha256"], f"{name} SHA-256")


def write_rows(stream, rows) -> None:
    """JSON Lines preserves integers, floats, strings, arrays and explicit null values."""
    for row in rows:
        stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")


def transform(raw: Path, staging: Path, start: date = START, end: date = END) -> Path:
    """Profile, stage, left-join and publish the selected snapshot as one directory."""
    if start > end:
        raise ValueError("start date must precede or equal end date")
    u_dir, g_dir = raw / "usgs" / f"{start}_{end}", raw / "geonames"
    inputs = {p / "manifest.json": (p / "manifest.json").read_bytes() for p in (u_dir, g_dir)}
    usgs, geo = (json.loads(inputs[p / "manifest.json"]) for p in (u_dir, g_dir))
    expect(usgs["status"], "complete", "USGS snapshot")
    expect(usgs["start_date_utc"], str(start), "start date")
    expect(usgs["end_date_utc_inclusive"], str(end), "end date")
    expect(usgs["filters"], STUDY_FILTERS, "study filters")
    check_files(u_dir, usgs["count_responses"] + usgs["event_responses"])
    check_files(g_dir, geo["countries"])
    events = read_events(raw, u_dir, usgs, start, end)
    staging.mkdir(parents=True, exist_ok=True)
    target = staging / "milestone3"
    with TemporaryDirectory(prefix=".transform-", dir=staging) as temp:
        stage = Path(temp) / "snapshot"
        stage.mkdir()
        with (stage / "source_issues.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            write_rows(stream, (r for r in events if r["issues"] or r["warnings"]))
            places, gazetteer = profile_places(read_places(raw, g_dir, geo), stream)
        expect(gazetteer["total"], geo["total_records"], "GeoNames profiled rows")
        expect(len(places), geo["populated_place_records"], "GeoNames staged rows")
        joined = join_earthquakes(events, places)
        # Reconcile by physical source row, even for earthquakes with missing or duplicate IDs.
        keys = [(r["source_file"], r["source_row"]) for r in events]
        expect(len(set(keys)), len(events), "distinct earthquake row locations")
        if [(r["source_file"], r["source_row"]) for r in joined] != keys:
            raise ValueError("Join changed earthquake row coverage or order")
        matches = Counter(r["match_status"] for r in joined)
        join_stats = {"input_rows": len(events), "output_rows": len(joined),
                      "eligible_events": sum(not r["issues"] for r in events),
                      "eligible_places": sum(not p["issues"] for p in places),
                      "matched": matches["matched"], "unmatched": len(joined) - matches["matched"],
                      "status_counts": matches, "distance_km": distribution(r["distance_km"] for r in joined)}
        report = {"input_manifests": {p.relative_to(raw).as_posix(): hashlib.sha256(b).hexdigest()
                                      for p, b in inputs.items()},
                  "requested_utc_dates": [str(start), str(end)], "usgs": profile_events(events),
                  "geonames": gazetteer, "join": join_stats}
        datasets = {"earthquakes": events, "populated_places": places, "earthquake_nearest_places": joined}
        for name, rows in datasets.items():
            with (stage / f"{name}.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
                write_rows(stream, rows)
        materialize(stage, {name: len(rows) for name, rows in datasets.items()})
        (stage / "profile.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n",
                                            encoding="utf-8", newline="\n")
        (stage / "profile.md").write_text(markdown(report), encoding="utf-8", newline="\n")
        # Source extractors publish data and manifests together. Detect a refresh during this run.
        for path, original in inputs.items():
            if path.read_bytes() != original:
                raise ValueError(f"Source snapshot changed during transformation: {path}")
        publish(stage, target)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-date", type=date.fromisoformat, default=START)
    parser.add_argument("--end-date", type=date.fromisoformat, default=END)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        target = transform(PROJECT / "data/raw", PROJECT / "data/staging", args.start_date, args.end_date)
    except Exception as exc:
        logging.error("Transformation failed: %s", exc)
        return 1
    logging.info("Published verified staging outputs and profile at %s", target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
