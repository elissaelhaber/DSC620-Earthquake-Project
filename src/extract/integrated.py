"""Run or verify both production extractors. See --help for the three CLI modes."""

import argparse
import hashlib
import json
import logging
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import mkdtemp

from src.extract import geonames, usgs
from src.extract.verification import STUDY_FILTERS, verify_geonames, verify_usgs

PROJECT = Path(__file__).resolve().parents[2]
START = date(2020, 1, 1)
END = date(2026, 12, 1)
LOG = logging.getLogger(__name__)


def run_sources(start: date, end: date, raw: Path, *, download: bool = False, fail_fast: bool = False) -> dict:
    """Return a unified result for both sources. By default read local snapshots only."""
    if end < start or end == date.max:
        raise ValueError("end date must be on or after start date and before 9999-12-31")
    manifests = {
        "USGS": raw / "usgs" / f"{start}_{end}" / "manifest.json",
        "GeoNames": raw / "geonames" / "manifest.json",
    }
    sources = {}
    for name, path in manifests.items():
        is_usgs = name == "USGS"
        result = {"source_type": "REST API (GeoJSON)" if is_usgs else "country ZIP downloads (TSV)",
                  "url": f"{usgs.SERVICE}/query" if is_usgs else f"{geonames.DUMP_URL}/",
                  "manifest": str(path), "directory": str(path.parent)}
        phase = "extraction" if download else "verification"
        try:
            if download:
                LOG.info("Extracting %s", name)
                with usgs.make_session() as session:
                    if is_usgs:
                        usgs.extract(session, start, end, STUDY_FILTERS, raw / "usgs")
                    else:
                        geonames.extract(session, raw / "geonames")
            phase = "verification"
            LOG.info("Verifying %s at %s", name, path)
            manifest_bytes = path.read_bytes()
            verified = verify_usgs(path, start, end) if is_usgs else verify_geonames(path)
            if path.read_bytes() != manifest_bytes:
                raise ValueError(f"Manifest changed during verification: {path}")
            result.update(verified, status="passed", manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest())
            LOG.info("%s passed (%d checksums)", name, verified["checksums_passed"])
        except Exception as exc:
            # At the source boundary, preserve the other source's independent result.
            result.update(status="failed", failed_phase=phase, error=f"{type(exc).__name__}: {exc}")
            LOG.error("%s %s failed: %s", name, phase, result["error"])
        sources[name] = result
        if fail_fast and result["status"] == "failed":
            break
    passed = all(source["status"] == "passed" for source in sources.values())
    return {"operation": "extract and verify" if download else "offline verification",
            "verified_at_utc": datetime.now(UTC).isoformat(), "status": "passed" if passed else "failed",
            "usgs_start_date_utc": str(start), "usgs_end_date_utc_inclusive": str(end), "sources": sources}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("verify", "report", "extract"),
                        help="verify prints JSON; report also saves it under logs/; extract downloads first")
    parser.add_argument("--start-date", type=date.fromisoformat, default=START)
    parser.add_argument("--end-date", type=date.fromisoformat, default=END)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    handler = None
    run_dir = None
    try:
        if args.mode != "verify":
            logs = PROJECT / "logs"
            logs.mkdir(exist_ok=True)
            prefix = f"{args.mode}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-"
            run_dir = Path(mkdtemp(dir=logs, prefix=prefix))
            handler = logging.FileHandler(run_dir / "run.log", encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
            logging.getLogger().addHandler(handler)
        summary = run_sources(args.start_date, args.end_date, PROJECT / "data" / "raw",
                              download=args.mode == "extract")
        output = json.dumps(summary, indent=2)
        if run_dir is not None:
            destination = run_dir / "summary.json"
            destination.write_text(output + "\n", encoding="utf-8", newline="\n")
            LOG.info("Unified summary: %s", destination)
        print(output)
        return 0 if summary["status"] == "passed" else 1
    except (OSError, ValueError) as exc:
        print(f"Extraction stage failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if handler is not None:
            logging.getLogger().removeHandler(handler)
            handler.close()


if __name__ == "__main__":
    raise SystemExit(main())
