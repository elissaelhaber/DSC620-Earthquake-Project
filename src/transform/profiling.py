"""Reproducible row-level profiling and readable summaries for the staging snapshot."""

import json
from collections import Counter
from math import floor
from statistics import fmean


def distribution(values) -> dict:
    """Describe non-null measurements using linearly interpolated sample percentiles."""
    data = sorted(x for x in values if x is not None)

    def percentile(p):
        k = (len(data) - 1) * p
        i = floor(k)
        return data[i] + (k - i) * (data[min(i + 1, len(data) - 1)] - data[i])

    return {"count": len(data), "minimum": data[0] if data else None,
            "p25": percentile(.25) if data else None, "median": percentile(.5) if data else None,
            "mean": fmean(data) if data else None, "p75": percentile(.75) if data else None,
            "p95": percentile(.95) if data else None, "maximum": data[-1] if data else None}


def coordinate_issue(row: dict) -> bool:
    return any(flag in row["issues"] for flag in
               ("missing_latitude", "missing_longitude", "invalid_latitude", "invalid_longitude"))


def profile_events(events: list[dict]) -> dict:
    """Profile every staged feature, including flagged and duplicate rows."""
    flags = Counter(flag for r in events for flag in r["issues"])
    warnings = Counter(flag for r in events for flag in r["warnings"])
    times = sorted(r["event_time_utc"] for r in events if r["event_time_utc"])
    required = ("event_id", "event_time", "magnitude", "depth_km", "latitude", "longitude", "event_type")
    ids = Counter(r["event_id"] for r in events if r["event_id"] is not None)
    return {"total": len(events), "invalid_rows": sum(bool(r["issues"]) for r in events),
            "missing_required": {k: flags[f"missing_{k}"] for k in required},
            "duplicate_ids": sum(n > 1 for n in ids.values()), "duplicate_rows": flags["duplicate_event_id"],
            "invalid_or_missing_coordinate_rows": sum(map(coordinate_issue, events)),
            "first_utc": times[0] if times else None, "last_utc": times[-1] if times else None,
            "yearly_counts": dict(sorted(Counter(t[:4] for t in times).items())),
            "magnitude": distribution(r["magnitude"] for r in events),
            "depth_km": distribution(r["depth_km"] for r in events),
            "zero_depth_rows": sum(r["depth_km"] == 0 for r in events),
            "depth_exactly_10_km": sum(r["depth_km"] == 10 for r in events),
            "issue_counts": flags, "warning_counts": warnings}


def population_counts() -> Counter:
    return Counter(dict.fromkeys(("missing", "zero", "negative", "positive", "invalid"), 0))


def profile_places(records, issue_stream) -> tuple[list[dict], dict]:
    """Stream the whole gazetteer into profile counts, keeping only class P in candidate staging."""
    places, countries = [], {}
    duplicates = set()
    scopes = Counter(dict.fromkeys(("candidate", "excluded", "undetermined"), 0))
    flags, warnings = Counter(), Counter()
    all_population, candidate_population = population_counts(), population_counts()
    invalid = coordinates = duplicate_rows = 0
    for code, row in records:
        if code not in countries:
            countries[code] = {"total": 0, "candidate": 0, "excluded": 0, "undetermined": 0,
                               "population": population_counts(), "candidate_population": population_counts()}
        country = countries[code]
        scope, status = row["scope"], row["population_status"]
        scopes[scope] += 1
        country["total"] += 1
        country[scope] += 1
        country["population"][status] += 1
        all_population[status] += 1
        flags.update(row["issues"])
        warnings.update(row["warnings"])
        invalid += bool(row["issues"])
        coordinates += coordinate_issue(row)
        if "duplicate_geoname_id" in row["issues"]:
            duplicates.add(row["geoname_id"])
            duplicate_rows += 1
        if scope == "candidate":
            places.append(row)
            country["candidate_population"][status] += 1
            candidate_population[status] += 1
        if row["issues"] or row["warnings"]:
            issue_stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
    return places, {"total": scopes.total(), "scope_counts": scopes, "countries": countries,
                    "invalid_rows_all_classes": invalid, "invalid_candidate_rows": sum(bool(p["issues"]) for p in places),
                    "missing_place_ids": flags["missing_geoname_id"], "missing_names": flags["missing_place_name"],
                    "invalid_or_missing_coordinate_rows": coordinates, "duplicate_ids": len(duplicates),
                    "duplicate_rows": duplicate_rows, "population_all": all_population,
                    "population_candidates": candidate_population, "issue_counts": flags, "warning_counts": warnings}


def markdown(report: dict) -> str:
    """Render the main comparisons; the companion JSON contains all counters and provenance."""
    u, g, j = report["usgs"], report["geonames"], report["join"]
    lines = ["# Milestone 3 production profile", "", "## Earthquakes", "",
             f"{u['total']:,} staged events span {u['first_utc']} through {u['last_utc']}. "
             f"{u['invalid_rows']} rows have blocking issues. {u['duplicate_ids']} distinct IDs repeat.",
             "", "| UTC year | Events |", "|---|---:|"]
    lines += [f"| {year} | {n:,} |" for year, n in u["yearly_counts"].items()]
    lines += ["", "## Measurements", "",
              "| Measurement | Count | Minimum | P25 | Median | Mean | P75 | P95 | Maximum |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for label, stats in (("Magnitude", u["magnitude"]), ("Depth (km)", u["depth_km"]),
                         ("Nearest distance (km)", j["distance_km"])):
        cells = ["—" if v is None else f"{v:,.3f}" for k, v in stats.items() if k != "count"]
        lines.append(f"| {label} | {stats['count']:,} | " + " | ".join(cells) + " |")
    lines += ["", f"Exactly {u['depth_exactly_10_km']:,} events report a depth of 10 km. "
              f"{u['zero_depth_rows']} report zero depth.", "", "## Geographic records", "",
              "| Country | All rows | Class P | Other known classes | Unknown class |",
              "|---|---:|---:|---:|---:|"]
    for code, counts in g["countries"].items():
        lines.append(f"| {code} | {counts['total']:,} | {counts['candidate']:,} | "
                     f"{counts['excluded']:,} | {counts['undetermined']:,} |")
    lines += ["", "| Population status | All geography | Class P |", "|---|---:|---:|"]
    for status, n in g["population_all"].items():
        lines.append(f"| {status} | {n:,} | {g['population_candidates'][status]:,} |")
    lines += ["", "## Data quality and matching", "",
              f"GeoNames has {g['duplicate_ids']} repeated identifiers, {g['missing_place_ids']} missing IDs, "
              f"{g['missing_names']} missing names and {g['invalid_or_missing_coordinate_rows']} rows with "
              f"coordinate issues. {g['invalid_candidate_rows']} class-P rows have blocking issues.",
              "", f"The left join retained {j['output_rows']:,} of {j['input_rows']:,} earthquake rows. "
              f"{j['matched']:,} matched and {j['unmatched']:,} are unmatched. "
              "Distances use only eligible places in the Lebanon, Turkey and Cyprus snapshots.", ""]
    for label, counts in (("USGS missing required fields", u["missing_required"]), ("USGS issues", u["issue_counts"]),
                          ("USGS warnings", u["warning_counts"]), ("GeoNames issues", g["issue_counts"]),
                          ("GeoNames warnings", g["warning_counts"])):
        details = ", ".join(f"{k} ({n:,})" for k, n in sorted(counts.items()) if n)
        lines.append(f"- {label} — {details or 'none'}")
    lines += ["", "The machine-readable profile includes per-country population counts and input manifest hashes. "
              "Flagged rows can be located in the unchanged sources using their file and one-based row.", ""]
    return "\n".join(lines)
