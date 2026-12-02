"""Shared parsing rules for nullable, typed staging values and row-level flags."""

import math
import re
from collections import Counter

INTEGER = re.compile(r"[+-]?[0-9]+")
DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def missing(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def number(value, name: str, issues: list[str], *, integer: bool = False) -> int | float | None:
    """Parse finite decimal values without interpreting blanks, booleans or fractional IDs as numbers."""
    if missing(value):
        issues.append(f"missing_{name}")
        return None
    pattern = INTEGER if integer else DECIMAL
    try:
        if not pattern.fullmatch(str(value).strip()):
            raise ValueError
        if integer:
            return int(value)
        result = float(value)
        if math.isfinite(result):
            return result
    except (ValueError, OverflowError):
        pass
    issues.append(f"invalid_{name}")
    return None


def text_field(value, name: str, issues: list[str]) -> str | None:
    if missing(value):
        issues.append(f"missing_{name}")
    elif isinstance(value, str):
        return value
    else:
        issues.append(f"invalid_{name}")
    return None


def coordinate(value, name: str, issues: list[str]) -> float | None:
    limit = 90 if name == "latitude" else 180
    result = number(value, name, issues)
    if result is not None and not -limit <= result <= limit:
        issues.append(f"invalid_{name}")
    return result


def mark_duplicates(rows: list[dict], key: str, counts: Counter) -> None:
    """Mark every occurrence of a repeated identifier, including the first."""
    for row in rows:
        if counts[row[key]] > 1 and row[key] is not None:
            row["issues"].append(f"duplicate_{key}")
