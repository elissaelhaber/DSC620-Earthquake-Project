"""Exact spherical nearest-neighbour matching in geographic groups, using bounded memory."""

from collections import defaultdict
from math import asin, cos, floor, inf, radians, remainder, sin, sqrt

EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle surface distance in km. Longitudes at the same pole coincide."""
    dlat = radians(lat2 - lat1)
    dlon = radians(remainder(lon2 - lon1, 360))
    cos1 = 0.0 if abs(lat1) == 90 else cos(radians(lat1))
    cos2 = 0.0 if abs(lat2) == 90 else cos(radians(lat2))
    a = sin(dlat / 2) ** 2 + cos1 * cos2 * sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_KM * asin(sqrt(min(1.0, max(0.0, a))))


class PlaceIndex:
    """Group eligible candidates into one-degree cells and bound each cell by a spherical radius."""

    def __init__(self, places: list[dict]):
        groups = defaultdict(list)
        for p in places:
            if p["scope"] == "candidate" and not p["issues"]:
                groups[floor(p["latitude"]), floor(p["longitude"])].append(p)
        self.cells = []
        for (lat, lon), members in groups.items():
            center = (min(lat + 0.5, 90), lon + 0.5)
            radius = max(haversine_km(*center, p["latitude"], p["longitude"]) for p in members)
            self.cells.append((center, radius, members))

    def nearest(self, lat: float, lon: float) -> tuple[dict | None, float | None]:
        """Search cells by lower bound; equal computed distances resolve to the lowest numeric ID."""
        bounds = [(haversine_km(lat, lon, *center) - radius, i)
                  for i, (center, radius, _) in enumerate(self.cells)]
        best, distance = None, inf
        for lower, index in sorted(bounds):
            # Triangle inequality. A small numerical margin only widens the search.
            if lower > distance + 1e-7:
                break
            for place in self.cells[index][2]:
                km = haversine_km(lat, lon, place["latitude"], place["longitude"])
                if km < distance or (km == distance and place["geoname_id"] < best["geoname_id"]):
                    best, distance = place, km
        return best, distance if best is not None else None


def join_earthquakes(events: list[dict], places: list[dict]) -> list[dict]:
    """Preserve each earthquake row and record one match or an explicit unmatched reason."""
    index = PlaceIndex(places)
    output = []
    for event in events:
        place, km = None, None
        status = "invalid_earthquake"
        if not event["issues"]:
            place, km = index.nearest(event["latitude"], event["longitude"])
            status = "matched" if place else "no_valid_candidate"
        output.append({**event, "match_status": status, "distance_km": km,
                       "nearest_geoname_id": place["geoname_id"] if place else None,
                       "nearest_country_code": place["country_code"] if place else None,
                       "nearest_place_name": place["place_name"] if place else None})
    return output
