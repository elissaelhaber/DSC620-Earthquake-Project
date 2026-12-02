"""Run offline quality checks against the existing Milestone 3 staging snapshot."""

import logging
from pathlib import Path

from src.quality.stage import run_quality


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        target = run_quality(Path(__file__).resolve().parents[2] / "data")
    except Exception as exc:
        logging.error("Quality stage failed: %s", exc)
        return 1
    logging.info("Published quality report: %s", target / "quality_report.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
