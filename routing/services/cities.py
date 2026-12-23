"""Offline US place-name lookup.

The API only needs coordinates for two kinds of things:

* fuel-station rows, which contain only ``City`` and ``State``; and
* API callers who type a normal ``City, ST`` query.

Both are resolved from a compact GeoNames-derived gazetteer bundled in
``routing/data/us_cities.csv``.  Arbitrary street addresses fall back to the
Nominatim geocoder.
"""
from __future__ import annotations

import csv
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
US_CITIES_FILE = DATA_DIR / "us_cities.csv"

US_STATES = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "DC": "District of Columbia",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
}

_STATE_NAMES = {name.lower(): code for code, name in US_STATES.items()}


def normalize_place_name(value: str) -> str:
    """Normalise a place name for fuzzy-but-deterministic matching."""
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.lower().replace("'", "").replace(".", "")
    value = re.sub(r"\bsaint\b", "st", value)
    value = re.sub(r"\bfort\b", "ft", value)
    value = re.sub(r"\bmount\b", "mt", value)
    value = re.sub(r"\bmc\s+", "mc", value)
    value = re.sub(r"\bo\s+", "o", value)
    value = re.sub(r"[^a-z0-9]+", "", value)
    return value


@lru_cache(maxsize=1)
def load_us_cities() -> dict[tuple[str, str], dict]:
    """Return ``{(normalized_name, state_code): place}`` from the bundled CSV."""
    places: dict[tuple[str, str], dict] = {}
    with US_CITIES_FILE.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            state = row["state"].strip().upper()
            if state not in US_STATES:
                continue
            key = (normalize_place_name(row["name"]), state)
            place = {
                "name": row["name"],
                "state": state,
                "latitude": float(row["latitude"]),
                "longitude": float(row["longitude"]),
                "population": int(row["population"] or 0),
            }
            prev = places.get(key)
            if prev is None or place["population"] > prev["population"]:
                places[key] = place
    return places


def lookup_city(city: str, state: str) -> dict | None:
    """Look up one city/state pair (e.g. ``("Big Cabin", "OK")``)."""
    state = (state or "").strip().upper()
    if state not in US_STATES:
        return None
    cities = load_us_cities()
    key = normalize_place_name(city)
    place = cities.get((key, state))
    if place is None:
        # GeoNames calls some places "<Name> City" (e.g. New York City, NY).
        place = cities.get((key + "city", state))
    return place


def parse_city_state_query(query: str) -> tuple[str, str] | None:
    """Parse ``"City, ST"`` or ``"City, State Name"``; return (city, state)."""
    if not query or "," not in query:
        return None
    parts = [p.strip() for p in query.split(",") if p.strip()]
    while len(parts) > 2 and parts[-1].lower() in ("usa", "us", "united states"):
        parts.pop()
    if len(parts) != 2:
        return None
    city = parts[-2]
    raw_state = parts[-1]
    state = raw_state.upper()
    if state in US_STATES:
        return city, state
    state = _STATE_NAMES.get(raw_state.lower())
    if state:
        return city, state
    return None


def resolve_local(query: str) -> dict | None:
    """Resolve a ``City, ST`` query offline, if the gazetteer knows it."""
    parsed = parse_city_state_query(query)
    if not parsed:
        return None
    city, state = parsed
    place = lookup_city(city, state)
    if place is None:
        return None
    return {
        "query": query,
        "display_name": f"{place['name']}, {US_STATES[place['state']]}, United States",
        "city": place["name"],
        "state": place["state"],
        "latitude": place["latitude"],
        "longitude": place["longitude"],
        "source": "local_gazetteer",
    }
