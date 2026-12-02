"""Offline validation, row-count reconciliation, warning reports and quarantine routing."""

import hashlib
import json
import math
import sqlite3
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from src.extract.geonames import COUNTRIES
from src.extract.verification import expect
from src.quality import validation as rules
from src.quality.storage import checksum, publish, quarantine_findings

DATASETS = ("earthquakes", "populated_places", "earthquake_nearest_places")
INPUTS = [f"{name}.jsonl" for name in (*DATASETS, "source_issues")] + ["profile.json"]


def read_rows(path: Path) -> list[dict]:
    """Keep nonfinite numeric tokens as text for rejection and valid audit JSON."""
    def read_float(token):
        value = float(token)
        return value if math.isfinite(value) else token

    rows = []
    with path.open(encoding="utf-8") as stream:
        for line, content in enumerate(stream, 1):
            try:
                row = json.loads(content, parse_constant=str, parse_float=read_float)
                if not isinstance(row, dict):
                    raise ValueError("expected a staged JSON object")
                for field in ("issues", "warnings"):
                    if not isinstance(row.get(field), list) or not all(isinstance(f, str) for f in row[field]):
                        raise ValueError(f"expected string list in {field}")
                rows.append(row)
            except ValueError as exc:
                raise ValueError(f"{path.name} line {line}: {exc}") from exc
    return rows


def reconcile_inputs(raw, profile, events, places, joined, notes):
    """Compare the pinned source manifests, scope partition and physical earthquake row coverage."""
    start, end = (date.fromisoformat(v) for v in profile["requested_utc_dates"])
    if start > end:
        raise ValueError("inverted extraction period")
    paths = [f"usgs/{start}_{end}/manifest.json", "geonames/manifest.json"]
    manifests = []
    for name in paths:
        body = (raw / name).read_bytes()
        expect(hashlib.sha256(body).hexdigest(), profile["input_manifests"][name], name)
        manifests.append(json.loads(body))
    usgs, geo = manifests
    expect([usgs["start_date_utc"], usgs["end_date_utc_inclusive"]], [str(start), str(end)], "source dates")
    event_total = usgs["summary"]["source_count"]
    expect(len(events), event_total, "earthquake staging vs source")
    expect(profile["usgs"]["total"], event_total, "earthquake profile")
    expect(len(joined), len(events), "analytical vs earthquake staging")
    expect(profile["join"]["output_rows"], len(joined), "analytical profile")
    def coverage(rows):
        return Counter((row.get("source_file"), row.get("source_row")) for row in rows)
    expect(coverage(events) == coverage(joined), True, "analytical coverage by earthquake source locator")
    scopes = profile["geonames"]["scope_counts"]
    countries = {}
    expect(sorted(c["country_code"] for c in geo["countries"]), sorted(COUNTRIES), "source country set")
    staged_files = Counter(p.get("source_file") for p in places)
    for source in geo["countries"]:
        code = source["country_code"]
        counts = profile["geonames"]["countries"][code]
        countries[code] = {k: counts[k] for k in ("total", "candidate", "excluded", "undetermined")}
        expect(sum(counts[k] for k in ("candidate", "excluded", "undetermined")), counts["total"], code)
        expect(counts["total"], source["total_records"], f"{code} source count")
        expect(counts["candidate"], source["populated_place_records"], f"{code} source candidates")
        expect(staged_files["geonames/" + source["path"]], counts["candidate"], f"{code} candidate staging")
    for k in ("candidate", "excluded", "undetermined"):
        expect(sum(c[k] for c in countries.values()), scopes[k], f"overall {k}")
    expect(len(places), scopes["candidate"], "candidate staging vs profile")
    expect(len(places), geo["populated_place_records"], "candidate staging vs source")
    expect(sum(scopes.values()), geo["total_records"], "GeoNames scope reconciliation")
    expect(profile["geonames"]["total"], geo["total_records"], "GeoNames source vs profile")
    expect(sum(n.get("scope") == "undetermined" for n in notes), scopes["undetermined"], "unclassified issue rows")
    return start, end, {"earthquakes": event_total, "geonames": geo["total_records"],
                        "scope": scopes, "by_country": countries}


def line_json(stream, record: dict):
    stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")


def build(stage: Path, rows: dict, notes: list, start: date, end: date) -> tuple[dict, list]:
    """Route each staged row once. Only accepted parents enter the analytical lookup tables."""
    failures, tally = [], {}
    warnings, blocked = Counter(), Counter()
    parents = {name: {} for name in DATASETS[:2]}
    with (stage / "warnings.jsonl").open("w", encoding="utf-8", newline="\n") as advisory:
        def warn(rule, dataset, line, detail):
            warnings[rule] += 1
            line_json(advisory, {"rule_id": rule, "dataset": dataset, "staging_line": line, "detail": detail})

        for dataset in DATASETS:
            records = rows[dataset]
            key = "geoname_id" if dataset == "populated_places" else "event_id"
            ids = rules.key_counts(records, key)
            rejected = 0
            with (stage / f"accepted_{dataset}.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
                for line, row in enumerate(records, 1):
                    if dataset == "earthquakes":
                        errors = rules.earthquake_errors(row, ids, start, end)
                    elif dataset == "populated_places":
                        errors = rules.place_errors(row, ids)
                        if type(row.get("population")) is int and row["population"] == 0:
                            warn("population.zero", dataset, line, row.get(key))
                    else:
                        errors = rules.analytical_errors(row, ids, parents["earthquakes"], parents["populated_places"])
                        distance = row.get("distance_km")
                        if row.get("match_status") == "matched" and rules.finite(distance) and distance >= rules.LONG_DISTANCE_KM:
                            warn("distance.long", dataset, line, {"event_id": row.get(key), "distance_km": distance})
                    if dataset != "earthquake_nearest_places":
                        for flag in row["warnings"]:
                            if flag != "negative_depth":  # Milestone 4 treats negative depths as blocking.
                                warn("staging." + flag, dataset, line, row.get(key))
                    if errors:
                        rejected += 1
                        failures.extend(quarantine_findings(dataset, line, row, key, errors))
                        blocked.update(errors.keys())
                    else:
                        line_json(stream, row)
                        if dataset in parents:
                            parents[dataset][row[key]] = row
            tally[dataset] = {"staged": len(records), "accepted": len(records)-rejected, "quarantined": rejected}

        undetermined = 0
        for line, row in enumerate(notes, 1):
            if row.get("scope") == "excluded":
                for flag in sorted(set(row["issues"] + row["warnings"])):
                    warn("excluded." + flag, "source_issues", line,
                         {"id": row.get("geoname_id"), "file": row.get("source_file"), "row": row.get("source_row")})
            elif row.get("scope") == "undetermined":
                errors = {**rules.inherited(row), "scope.unknown": "Source feature class cannot establish scope."}
                failures.extend(quarantine_findings("source_issues", line, row, "geoname_id", errors))
                blocked.update(errors.keys())
                undetermined += 1
        depths = [r["depth_km"] for r in rows["earthquakes"] if rules.finite(r.get("depth_km")) and r["depth_km"] >= 0]
        tens = depths.count(10)
        if depths and tens * 2 >= len(depths):
            warn("depth.concentration", "earthquakes", None, {"at_10_km": tens, "measured_rows": len(depths)})

    analytical = rows["earthquake_nearest_places"]
    matched = sum(r.get("match_status") == "matched" for r in analytical)
    quarantined = undetermined + sum(d["quarantined"] for d in tally.values())
    expect(len({(f[0], f[1]) for f in failures}), quarantined, "distinct quarantined records")
    return {"datasets": tally, "matched_staging": matched, "unmatched_staging": len(analytical)-matched,
            "accepted_matches": tally["earthquake_nearest_places"]["accepted"],
            "unclassified_quarantined": undetermined, "quarantined_records": quarantined,
            "quarantine_findings": len(failures), "blocking_rules": dict(blocked),
            "warning_counts": dict(warnings), "warning_occurrences": warnings.total(),
            "depth_observation": {"at_10_km": tens, "measured_rows": len(depths)},
            "review_thresholds": {"long_distance_km_inclusive": rules.LONG_DISTANCE_KM,
                                  "fraction_at_exactly_10_km_inclusive": 0.5}}, failures


def summary_text(report: dict) -> str:
    source = report["source"]
    lines = ["# Milestone 4 quality summary", "", f"Snapshot `{report['snapshot_id']}`", "",
             f"UTC extraction period {report['period'][0]} through {report['period'][1]}. "
             f"Reconciled {source['earthquakes']:,} source events and {source['geonames']:,} geographic rows. "
             f"{source['scope']['excluded']:,} geographic rows fall outside class P. "
             f"{source['scope']['undetermined']:,} have undetermined scope.", "",
             "| Dataset | Staged | Accepted | Quarantined |", "|---|---:|---:|---:|"]
    for name, counts in report["datasets"].items():
        lines.append(f"| {name} | {counts['staged']:,} | {counts['accepted']:,} | {counts['quarantined']:,} |")
    lines += ["", f"Analytical staging has {report['matched_staging']:,} marked matched and "
              f"{report['unmatched_staging']:,} unmatched. {report['accepted_matches']:,} matches passed validation.",
              "", f"SQLite quarantine contains {report['quarantined_records']:,} distinct records and "
              f"{report['quarantine_findings']:,} rule findings for this snapshot.",
              "", f"## Review warnings ({report['warning_occurrences']:,} occurrences)", ""]
    lines += [f"- {rule} — {count:,}" for rule, count in sorted(report["warning_counts"].items())] or ["None."]
    return "\n".join(lines) + "\n"


def run_quality(data: Path, *, connection: sqlite3.Connection | None = None) -> Path:
    """Build in temporary storage, check for concurrent input changes, then publish."""
    source = data / "staging/milestone3"
    output = data / "staging/milestone4"
    hashes = {name: checksum(source / name) for name in INPUTS}
    profile = json.loads((source / "profile.json").read_bytes())
    rows = {name: read_rows(source / f"{name}.jsonl") for name in DATASETS}
    notes = read_rows(source / "source_issues.jsonl")
    start, end, counts = reconcile_inputs(data / "raw", profile, *rows.values(), notes)
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".quality-", dir=output) as temp:
        stage = Path(temp) / "snapshot"
        stage.mkdir()
        report, failures = build(stage, rows, notes, start, end)
        report.update(rules_version=1, period=[str(start), str(end)], source=counts, input_sha256=hashes,
                      source_manifest_sha256=profile["input_manifests"], reconciliation="passed",
                      output_sha256={p.name: checksum(p) for p in sorted(stage.iterdir())})
        snapshot = hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest()
        report["snapshot_id"] = snapshot
        (stage / "quality_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
        (stage / "summary.md").write_text(summary_text(report), encoding="utf-8", newline="\n")
        if any(checksum(source / name) != digest for name, digest in hashes.items()):
            raise ValueError("Milestone 3 inputs changed during validation")
        return publish(stage, output, data / "warehouse/earthquakes.db", snapshot, failures, connection=connection)
