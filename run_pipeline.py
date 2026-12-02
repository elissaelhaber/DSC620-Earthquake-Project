"""Run the DSC 620 earthquake pipeline from live downloads or verified local inputs."""

import argparse
import hashlib
import json
import logging
import time
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import mkdtemp

from src.extract.integrated import END, PROJECT, START, run_sources
from src.extract.verification import expect
from src.load.sqlite_loader import connect, load_current
from src.quality.stage import run_quality
from src.quality.storage import checksum
from src.transform.__main__ import transform

LOG = logging.getLogger("pipeline")
STAGES = ("extraction", "transformation", "quality", "warehouse")


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def protected_files(project: Path, reuse_raw: bool) -> dict:
    """Fingerprint existing proposal files and, in offline mode, the entire raw directory."""
    raw = project / "data/raw"
    files = list(raw.rglob("*") if reuse_raw else raw.glob("*"))
    files.extend((project / "data/proof").rglob("*"))
    files.append(project / "src/extract/proposal_proof.py")
    return {p.relative_to(project).as_posix(): (checksum(p), p.stat().st_mtime_ns)
            for p in files if p.is_file()}


def save_summary(report: dict, folder: Path) -> None:
    scratch = folder / "summary.tmp"
    scratch.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    scratch.replace(folder / "summary.json")


@contextmanager
def stage(report: dict, name: str, folder: Path):
    """Time a dependency, retain partial diagnostics and propagate any failure."""
    record = report["stages"][name]
    record.update(status="running", started_at_utc=utc_now())
    tick = time.perf_counter()
    save_summary(report, folder)
    LOG.info("Starting %s", name)
    try:
        yield record
    except (Exception, KeyboardInterrupt) as exc:
        record.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    else:
        record["status"] = "passed"
    finally:
        record.update(finished_at_utc=utc_now(), duration_seconds=round(time.perf_counter() - tick, 3))
        LOG.info("%s %s", name, json.dumps(record))
        save_summary(report, folder)


def execute(project: Path, folder: Path, report: dict, start: date, end: date, reuse_raw: bool) -> None:
    """Run the four stages, reconciling their counts and snapshot references at each handoff."""
    data = project / "data"
    raw = data / "raw"
    with stage(report, "extraction", folder) as step:
        if start > end or end >= datetime.now(UTC).date():
            raise ValueError("Choose ordered dates ending on a completed UTC day")
        protected = protected_files(project, reuse_raw)
        result = run_sources(start, end, raw, download=not reuse_raw, fail_fast=True)
        step["sources"] = result["sources"]
        if result["status"] != "passed":
            failed = [f"{name}: {s['error']}" for name, s in result["sources"].items() if s["status"] == "failed"]
            raise ValueError("; ".join(failed))
        sources = result["sources"]
        manifests = {Path(s["manifest"]).relative_to(raw).as_posix(): s["manifest_sha256"] for s in sources.values()}

    with stage(report, "transformation", folder) as step:
        staging = transform(raw, data / "staging", start, end)
        profile_path = staging / "profile.json"
        body = profile_path.read_bytes()
        profile_hash = hashlib.sha256(body).hexdigest()
        profile = json.loads(body)
        expect(profile["input_manifests"], manifests, "verified vs transformed manifests")
        expect(profile["requested_utc_dates"], [str(start), str(end)], "transformation dates")
        geo = profile["geonames"]
        scopes = geo["scope_counts"]
        events = profile["usgs"]["total"]
        expect(events, sources["USGS"]["source_count"], "earthquake input count")
        expect(geo["total"], sources["GeoNames"]["total_records"], "GeoNames input count")
        expect(scopes["candidate"], sources["GeoNames"]["populated_place_records"], "candidate count")
        step.update(profile=str(profile_path), profile_sha256=profile_hash, earthquakes=events,
                    geographic_records=geo["total"], scope=scopes, join=profile["join"])

    # Closing an uncommitted connection rolls back both quality metadata and warehouse changes.
    with ExitStack() as resources:
        with stage(report, "quality", folder) as step:
            database = data / "warehouse/earthquakes.db"
            database.parent.mkdir(parents=True, exist_ok=True)
            db = resources.enter_context(closing(connect(database, "rwc")))
            db.execute("BEGIN IMMEDIATE")
            accepted = run_quality(data, connection=db)
            quality_path = accepted / "quality_report.json"
            quality = json.loads(quality_path.read_bytes())
            expect(quality["input_sha256"]["profile.json"], profile_hash, "validated transformation profile")
            expect(quality["source_manifest_sha256"], manifests, "validated source manifests")
            expect(quality["snapshot_id"], accepted.name, "published quality snapshot")
            counts = quality["datasets"]
            for name, staged in (("earthquakes", events), ("populated_places", scopes["candidate"]),
                                 ("earthquake_nearest_places", profile["join"]["output_rows"])):
                expect(counts[name]["staged"], staged, f"{name} quality input")
                expect(counts[name]["accepted"] + counts[name]["quarantined"], staged, f"{name} disposition")
            step.update(report=str(quality_path), snapshot_id=accepted.name, datasets=counts,
                        quarantined_records=quality["quarantined_records"], quarantine_findings=quality["quarantine_findings"],
                        warning_counts=quality["warning_counts"], warning_occurrences=quality["warning_occurrences"])

        with stage(report, "warehouse", folder) as step:
            result = load_current(db, project, expected_snapshot=accepted.name)
            expect(result["fact_earthquake"], counts["earthquake_nearest_places"]["accepted"], "loaded matches")
            expect(result["dim_populated_place"], counts["populated_places"]["accepted"], "loaded places")
            expect(result["accepted_earthquakes"], counts["earthquakes"]["accepted"], "accepted event count")
            if protected_files(project, reuse_raw) != protected:
                raise ValueError("Protected input files changed during the run")
            db.commit()  # The loader has verified every projection, foreign key and SQLite integrity.
            step.update(result, database=str(database), protected_files_preserved=len(protected))


def run_pipeline(project: Path, start: date, end: date, *, reuse_raw: bool) -> tuple[dict, Path]:
    """Create a distinct run log and JSON summary, including for unsuccessful runs."""
    logs = project / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    folder = Path(mkdtemp(prefix=f"pipeline-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-", dir=logs))
    report = {"run_id": folder.name, "started_at_utc": utc_now(), "status": "running",
              "mode": "reuse-raw" if reuse_raw else "full", "start_date": str(start), "end_date": str(end),
              "stages": {name: {"status": "not_run"} for name in STAGES}}
    tick = time.perf_counter()
    root = logging.getLogger()
    old_level = root.level
    handler = logging.FileHandler(folder / "run.log", encoding="utf-8")
    formatter = logging.Formatter("%(asctime)sZ %(levelname)s %(name)s %(message)s")
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        LOG.info("%s %s %s through %s UTC", folder.name, report["mode"], start, end)
        execute(project, folder, report, start, end, reuse_raw)
        report["status"] = "passed"
    except (Exception, KeyboardInterrupt) as exc:
        report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        LOG.exception("Pipeline failed")
    finally:
        try:
            report.update(finished_at_utc=utc_now(), duration_seconds=round(time.perf_counter() - tick, 3))
            LOG.info("Pipeline %s in %.3f seconds", report["status"], report["duration_seconds"])
            save_summary(report, folder)
        finally:
            root.removeHandler(handler)
            handler.close()
            root.setLevel(old_level)
    return report, folder


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-date", type=date.fromisoformat, default=START)
    parser.add_argument("--end-date", type=date.fromisoformat, default=END)
    parser.add_argument("--reuse-raw", action="store_true", help="verify and reuse local sources offline")
    args = parser.parse_args(argv)
    report, folder = run_pipeline(PROJECT, args.start_date, args.end_date, reuse_raw=args.reuse_raw)
    print(f"{report['mode']} pipeline {report['status']} in {report['duration_seconds']:.3f}s")
    if report["status"] == "passed":
        w = report["stages"]["warehouse"]
        print(f"Verified {w['fact_earthquake']:,} facts, {w['dim_populated_place']:,} places and {w['dim_date']:,} dates.")
    else:
        print(report["error"])
    print(f"Details: {folder / 'summary.json'}")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
