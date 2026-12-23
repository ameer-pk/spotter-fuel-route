"""Fuel-station data access and projection onto a route."""
from __future__ import annotations

import math
from collections import defaultdict
from decimal import Decimal

from django.core.cache import cache

from ..models import FuelStation
from .station_loader import load_stations

REPRESENTATIVES_CACHE_KEY = "stations:v1:representatives"
EARTH_RADIUS_MILES = 3958.7613
DEFAULT_MAX_DETOUR_MILES = 25.0


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))


def ensure_stations_loaded() -> None:
    """Load the bundled CSV on first use so a fresh checkout just works."""
    if FuelStation.objects.exists():
        return
    load_stations(verbose=False)


def get_station_representatives() -> list[dict]:
    """Return the cheapest station in each city.

    The CSV carries only city/state (no street coordinates), so every station
    in a town shares the same coordinate.  At that identical point the
    cheapest station always dominates every more expensive one, so keeping
    the cheapest per city is exact for the cost optimisation and makes the
    per-request station set much smaller.
    """
    cached = cache.get(REPRESENTATIVES_CACHE_KEY)
    if cached is not None:
        return cached

    ensure_stations_loaded()
    cheapest: dict[tuple[str, str], FuelStation] = {}
    for station in FuelStation.objects.all().iterator(chunk_size=1000):
        key = (station.city.lower(), station.state)
        prev = cheapest.get(key)
        if prev is None or station.retail_price < prev.retail_price:
            cheapest[key] = station

    representatives = [
        {
            "opis_id": s.opis_id,
            "name": s.name,
            "address": s.address,
            "city": s.city,
            "state": s.state,
            "rack_id": s.rack_id,
            "price_per_gallon": float(s.retail_price),
            "latitude": s.latitude,
            "longitude": s.longitude,
        }
        for s in cheapest.values()
    ]
    cache.set(REPRESENTATIVES_CACHE_KEY, representatives)
    return representatives


def build_route_measure(coordinates: list[list[float]]) -> tuple[list[tuple[float, float]], list[float]]:
    """Convert OSRM ``[[lon, lat], ...]`` to ``[(lat, lon)]`` and cumulative miles."""
    points = [(float(c[1]), float(c[0])) for c in coordinates]
    cumulative = [0.0]
    for i in range(1, len(points)):
        cumulative.append(
            cumulative[-1] + haversine_miles(*points[i - 1], *points[i])
        )
    return points, cumulative


def project_stations_onto_route(
    route_points: list[tuple[float, float]],
    cumulative_miles: list[float],
    stations: list[dict],
    *,
    max_detour_miles: float = DEFAULT_MAX_DETOUR_MILES,
) -> list[dict]:
    """Attach ``route_distance_miles`` to stations within a detour threshold.

    Route vertices are bucketed into a 0.1-degree grid, so each station only
    checks route points in nearby cells.  That keeps the projection well under
    a tenth of a second for a coast-to-coast route.
    """
    if len(route_points) < 2 or not stations:
        return []

    cell = 0.1
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for index, (lat, lon) in enumerate(route_points):
        grid[(int(math.floor(lat / cell)), int(math.floor(lon / cell)))].append(index)

    candidates: list[dict] = []
    for station in stations:
        lat = station["latitude"]
        lon = station["longitude"]
        lat_radius = max_detour_miles / 69.0
        lon_radius = max_detour_miles / (69.0 * max(math.cos(math.radians(lat)), 0.2))
        lat_min = int(math.floor((lat - lat_radius) / cell))
        lat_max = int(math.floor((lat + lat_radius) / cell))
        lon_min = int(math.floor((lon - lon_radius) / cell))
        lon_max = int(math.floor((lon + lon_radius) / cell))

        best_distance_sq = float("inf")
        best_index = None
        cos_lat = math.cos(math.radians(lat))
        for cell_lat in range(lat_min, lat_max + 1):
            for cell_lon in range(lon_min, lon_max + 1):
                for index in grid.get((cell_lat, cell_lon), ()):
                    p_lat, p_lon = route_points[index]
                    dy = (p_lat - lat) * 69.0
                    dx = (p_lon - lon) * 69.0 * cos_lat
                    distance_sq = dx * dx + dy * dy
                    if distance_sq < best_distance_sq:
                        best_distance_sq = distance_sq
                        best_index = index

        if best_index is None:
            continue
        detour = math.sqrt(best_distance_sq)
        if detour > max_detour_miles:
            continue

        candidate = dict(station)
        candidate["route_distance_miles"] = cumulative_miles[best_index]
        candidate["distance_from_route_miles"] = detour
        candidate["route_point_index"] = best_index
        candidates.append(candidate)

    candidates.sort(key=lambda s: (s["route_distance_miles"], s["price_per_gallon"]))
    return candidates
