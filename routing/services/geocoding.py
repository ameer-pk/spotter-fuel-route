"""Geocoding with an offline fast path and a free Nominatim fallback."""
from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.cache import cache

from .cities import US_STATES, parse_city_state_query, resolve_local

CACHE_PREFIX = "geocode:v1:"


class GeocodingError(Exception):
    """Raised when a location cannot be resolved to a US coordinate."""


# Common non-US province codes/names so an obvious Canadian input is rejected
# instead of being fuzzy-matched to a same-named street in the US.
_NON_US_PROVINCES = {
    "AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT",
    "ALBERTA", "BRITISH COLUMBIA", "MANITOBA", "NEW BRUNSWICK",
    "NEWFOUNDLAND AND LABRADOR", "NORTHWEST TERRITORIES", "NOVA SCOTIA",
    "NUNAVUT", "ONTARIO", "PRINCE EDWARD ISLAND", "QUEBEC", "QUÉBEC",
    "SASKATCHEWAN", "YUKON",
}


def is_in_usa(latitude: float, longitude: float) -> bool:
    """Coarse bounding box covering the contiguous US, Alaska, Hawaii and DC."""
    continental = 24.0 <= latitude <= 50.0 and -125.0 <= longitude <= -66.0
    alaska = 51.0 <= latitude <= 72.0 and -170.0 <= longitude <= -129.0
    hawaii = 18.0 <= latitude <= 23.0 and -161.0 <= longitude <= -154.0
    return continental or alaska or hawaii


def _looks_non_us(query: str) -> bool:
    parts = [p.strip() for p in query.split(",") if p.strip()]
    if len(parts) < 2:
        return False
    last = parts[-1].upper()
    return last in _NON_US_PROVINCES or last == "CANADA"


def _nominatim_lookup(query: str) -> dict:
    search = {
        "format": "jsonv2",
        "limit": 1,
        "addressdetails": 1,
        "countrycodes": "us",
    }
    parsed = parse_city_state_query(query)
    if parsed:
        city, state = parsed
        search["city"] = city
        search["state"] = US_STATES[state]
    else:
        search["q"] = query
    params = urllib.parse.urlencode(search)
    url = f"{settings.NOMINATIM_BASE_URL.rstrip('/')}/search?{params}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": settings.GEOCODING_USER_AGENT,
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.EXTERNAL_HTTP_TIMEOUT) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise GeocodingError(f"Geocoding service failed for {query!r}: {exc}") from exc

    if not payload:
        raise GeocodingError(
            f"Could not find location {query!r} within the United States."
        )

    item = payload[0]
    latitude = float(item["lat"])
    longitude = float(item["lon"])
    address = item.get("address") or {}
    country_code = (address.get("country_code") or "us").lower()
    if country_code != "us" or not is_in_usa(latitude, longitude):
        raise GeocodingError(
            f"Location {query!r} is not within the United States."
        )

    state_code = (address.get("ISO3166-2-lvl4") or "").split("-")[-1].upper()
    return {
        "query": query,
        "display_name": item.get("display_name") or query,
        "city": address.get("city")
        or address.get("town")
        or address.get("village")
        or address.get("hamlet")
        or address.get("municipality")
        or "",
        "state": state_code if state_code in US_STATES else "",
        "latitude": latitude,
        "longitude": longitude,
        "source": "nominatim",
    }


def geocode_location(query: str) -> dict:
    """Resolve a US location string to a coordinate.

    ``City, ST`` is answered from the bundled gazetteer with zero network
    calls.  Anything else uses OpenStreetMap Nominatim (one call, cached).
    """
    if not query or not query.strip():
        raise GeocodingError("Location must not be empty.")
    query = query.strip()
    key = CACHE_PREFIX + hashlib.sha256(query.lower().encode("utf-8")).hexdigest()
    cached = cache.get(key)
    if cached is not None:
        result = dict(cached)
        result["cached"] = True
        return result

    local = resolve_local(query)
    if local is not None:
        result = dict(local)
        result["cached"] = False
        cache.set(key, result)
        return result

    if _looks_non_us(query):
        raise GeocodingError(f"Location {query!r} is not within the United States.")

    result = _nominatim_lookup(query)
    result["cached"] = False
    cache.set(key, result)
    return result
