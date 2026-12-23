"""OSRM driving-route lookup (one external call per uncached request)."""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request

from django.conf import settings
from django.core.cache import cache

METRES_PER_MILE = 1609.344
CACHE_PREFIX = "osrm-route:v1:"


class RoutingError(Exception):
    """Raised when OSRM cannot produce a driving route."""


def _cache_key(start: dict, finish: dict) -> str:
    raw = (
        f"{start['longitude']:.5f},{start['latitude']:.5f};"
        f"{finish['longitude']:.5f},{finish['latitude']:.5f}"
    )
    return CACHE_PREFIX + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def fetch_route(start: dict, finish: dict) -> dict:
    """Call OSRM's free demo server once and return route geometry/summary.

    ``start``/``finish`` are dicts with ``latitude`` and ``longitude``.
    """
    key = _cache_key(start, finish)
    cached = cache.get(key)
    if cached is not None:
        return {**cached, "cached": True, "api_calls": 0, "elapsed_ms": 0}

    coordinates = (
        f"{start['longitude']:.6f},{start['latitude']:.6f};"
        f"{finish['longitude']:.6f},{finish['latitude']:.6f}"
    )
    params = "overview=full&geometries=geojson&steps=false&alternatives=false&annotations=false"
    url = f"{settings.OSRM_BASE_URL.rstrip('/')}/route/v1/driving/{coordinates}?{params}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": settings.GEOCODING_USER_AGENT,
            "Accept": "application/json",
        },
    )

    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=settings.EXTERNAL_HTTP_TIMEOUT) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RoutingError(f"Routing service failed: {exc}") from exc
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    if payload.get("code") != "Ok" or not payload.get("routes"):
        message = payload.get("message") or payload.get("code") or "no route returned"
        raise RoutingError(f"Routing service could not build a route: {message}")

    route = payload["routes"][0]
    coords = route.get("geometry", {}).get("coordinates") or []
    if len(coords) < 2:
        raise RoutingError("Routing service returned an empty geometry.")

    result = {
        "coordinates": coords,  # [[lon, lat], ...]
        "distance_miles": route["distance"] / METRES_PER_MILE,
        "duration_minutes": route["duration"] / 60.0,
    }
    cache.set(key, result)
    return {**result, "cached": False, "api_calls": 1, "elapsed_ms": elapsed_ms}
