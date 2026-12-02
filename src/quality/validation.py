"""Blocking rules for typed Milestone 3 rows. Each rule has a stable audit identifier."""

from collections import Counter
from datetime import date, datetime, timedelta
from math import isfinite

from src.extract.geonames import COUNTRIES
from src.extract.verification import STUDY_FILTERS
from src.transform.matching import haversine_km

LONG_DISTANCE_KM = 100


def finite(value) -> bool:
    return type(value) is int or (type(value) is float and isfinite(value))


def nonblank(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def positive_id(value) -> bool:
    return type(value) is int and value > 0


def key_counts(rows: list[dict], field: str) -> Counter:
    """Count typed identifiers without letting a JSON boolean collide with integer 1."""
    valid = positive_id if field == "geoname_id" else nonblank
    return Counter(r[field] for r in rows if valid(r.get(field)))


def inherited(row: dict, *, optional_depth: bool = False) -> dict:
    """Keep staging failures that cannot be recovered from a nullable projection."""
    problems = {}
    for flag in row["issues"]:
        if optional_depth and flag == "missing_depth_km" and row.get("depth_km") is None:
            continue
        problems[f"staging.{flag}"] = f"Source staging flagged {flag}."
    return problems


def coordinates(row: dict, *, study: bool) -> dict:
    problems = {}
    for field, limit in (("latitude", 90), ("longitude", 180)):
        val = row.get(field)
        if not finite(val) or not -limit <= val <= limit:
            problems[field] = f"{field} must be a finite number in [{-limit}, {limit}]."
        elif study and not STUDY_FILTERS["min" + field] <= val <= STUDY_FILTERS["max" + field]:
            problems[f"study.{field}"] = f"{field} is outside the study rectangle."
    return problems


def earthquake_errors(row: dict, ids: Counter, start: date, end: date) -> dict:
    """Validate all applicable event rules against the inclusive snapshot period."""
    errors = inherited(row, optional_depth=True)
    key = row.get("event_id")
    if not nonblank(key):
        errors["event.id"] = "Expected a nonblank string event ID."
    elif ids[key] > 1:
        errors["event.duplicate"] = "Event ID occurs more than once in earthquake staging."
    try:
        instant = datetime.fromisoformat(row["event_time_utc"])
        if instant.utcoffset() != timedelta(0):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        errors["event.time"] = "Expected an ISO timestamp with an explicit zero UTC offset."
    else:
        if not start <= instant.date() <= end:
            errors["event.period"] = "UTC date falls outside the extraction period."
        if instant.date().isoformat() != row.get("event_date"):
            errors["event.date"] = "Stored calendar date differs from the UTC timestamp."
    if not finite(row.get("magnitude")) or row["magnitude"] < STUDY_FILTERS["minmagnitude"]:
        errors["event.magnitude"] = "Magnitude must be finite and at least 4.0."
    if row.get("event_type") != "earthquake":
        errors["event.type"] = "Expected an earthquake event."
    depth = row.get("depth_km")
    if depth is not None and (not finite(depth) or depth < 0):
        errors["event.depth"] = "A supplied depth must be finite and nonnegative."
    errors.update(coordinates(row, study=True))
    return errors


def place_errors(row: dict, ids: Counter) -> dict:
    """Check the populated-place candidate contract before building the accepted key set."""
    errors = inherited(row)
    key = row.get("geoname_id")
    if not positive_id(key):
        errors["place.id"] = "Expected a positive integer GeoNames ID."
    elif ids[key] > 1:
        errors["place.duplicate"] = "GeoNames ID occurs more than once in candidate staging."
    if not nonblank(row.get("place_name")):
        errors["place.name"] = "Place name must contain text."
    if row.get("country_code") not in COUNTRIES:
        errors["place.country"] = "Expected LB, TR or CY."
    if row.get("feature_class") != "P" or row.get("scope") != "candidate":
        errors["place.class"] = "Candidate staging requires feature class P and candidate scope."
    value = row.get("population")
    if value is not None and (type(value) is not int or value < 0):
        errors["place.population"] = "A supplied population must be a nonnegative integer."
    else:
        status = "missing" if value is None else "zero" if value == 0 else "positive"
        if row.get("population_status") != status:
            errors["place.population_status"] = "Population status disagrees with the numeric value."
    errors.update(coordinates(row, study=False))
    return errors


def analytical_errors(row: dict, ids: Counter, events: dict, places: dict) -> dict:
    """Validate join cardinality, accepted foreign keys, copied attributes and distance."""
    errors = {}
    key = row.get("event_id")
    event = events.get(key) if nonblank(key) else None
    if not nonblank(key):
        errors["join.id"] = "Analytical event ID is absent or invalid."
    elif ids[key] > 1:
        errors["join.duplicate"] = "Event ID occurs more than once in the analytical dataset."
    if event is None:
        errors["join.event_fk"] = "Event does not exist in accepted earthquakes."
    else:
        changed = [k for k, v in event.items() if k not in row or type(row[k]) is not type(v) or row[k] != v]
        if changed:
            errors["join.event_attributes"] = "Differs from accepted earthquake: " + ", ".join(changed)
    if row.get("match_status") != "matched":
        errors["join.unmatched"] = f"Staged match status is {row.get('match_status')!r}."
    place_id = row.get("nearest_geoname_id")
    place = places.get(place_id) if positive_id(place_id) else None
    if place is None:
        errors["join.place_fk"] = "Matched place does not exist in accepted populated places."
    elif (row.get("nearest_place_name"), row.get("nearest_country_code")) != (place["place_name"], place["country_code"]):
        errors["join.place_attributes"] = "Matched name or country differs from the accepted place."
    distance = row.get("distance_km")
    if not finite(distance) or distance < 0:
        errors["join.distance"] = "Distance must be a finite nonnegative number of kilometres."
    elif event and place:
        expected = haversine_km(event["latitude"], event["longitude"], place["latitude"], place["longitude"])
        if not expected - 1e-6 <= distance <= expected + 1e-6:
            errors["join.distance_value"] = "Distance disagrees with the endpoint Haversine calculation."
    return errors
