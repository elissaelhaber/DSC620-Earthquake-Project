"""Load or verify the production SQLite star schema using the current quality snapshot."""

import argparse
import json
import logging
import sqlite3
from pathlib import Path

from src.load.sqlite_loader import run_load


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-only", action="store_true", help="open SQLite read-only and compare every row")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        result = run_load(Path(__file__).resolve().parents[2], verify_only=args.verify_only)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        logging.error("Warehouse stage failed: %s", exc)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
