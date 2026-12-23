#!/usr/bin/env python3
"""Build routing/data/us_cities.csv from the GeoNames US dump.

Usage:
    python scripts/build_us_cities.py [/path/to/US.txt]

If no path is given, the script downloads
https://download.geonames.org/export/dump/US.zip into a temp directory.

The output is a small gazetteer used for two things:
  1. resolving fuel-station towns (the fuel CSV only has city/state) to coordinates
  2. resolving "City, ST" API inputs offline, so a normal request only makes
     one external call (the OSRM route request).

Included: every US populated place with population >= 100 (for local geocoding)
plus every town mentioned in the fuel-price CSV (regardless of population).
"""
from __future__ import annotations

import csv
import re
import sys
import tempfile
import unicodedata
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "routing" / "data" / "us_cities.csv"
FUEL_CSV = ROOT / "routing" / "data" / "fuel-prices-for-be-assessment.csv"
GEONAMES_URL = "https://download.geonames.org/export/dump/US.zip"

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI",
    "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN",
    "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH",
    "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA",
    "WV", "WI", "WY",
}

# Towns in the fuel-price CSV that GeoNames either stores under a different
# spelling or only as a civil township. Coordinates from Nominatim/OSM.
OVERRIDES = {
    ("Alburgh", "VT"): (44.9267163, -73.2853858),
    ("Baileyville", "ME"): (45.1549515, -67.4050134),
    ("Bronx", "NY"): (40.8466508, -73.8785937),
    ("Corinth", "ME"): (45.0037427, -69.0234445),
    ("Crescent", "PA"): (40.5478, -80.2308),
    ("Derby", "VT"): (44.9474125, -72.1339323),
    ("Dundee", "IL"): (42.1042468, -88.2577793),
    ("East Lyme", "CT"): (41.3482141, -72.2092951),
    ("Hot Springs National Park", "AR"): (34.5290712, -93.0301402),
    ("Jacumba", "CA"): (32.6302081, -116.1750008),
    ("Pueblo of Acoma", "NM"): (34.8960604, -107.5819746),
    ("S Coffeyville", "OK"): (36.9945248, -95.6202552),
    ("Sault Sainte Marie", "MI"): (46.4976734, -84.3476583),
    ("Willington", "CT"): (41.8757947, -72.2642761),
    ("Willow Beach", "AZ"): (35.8697801, -114.6600654),
}


def normalize_place_name(value: str) -> str:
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


def download_us_txt(dest: Path) -> Path:
    zip_path = dest / "US.zip"
    print(f"Downloading {GEONAMES_URL} ...")
    urllib.request.urlretrieve(GEONAMES_URL, zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        with zf.open("US.txt") as src, open(dest / "US.txt", "wb") as dst:
            dst.write(src.read())
    return dest / "US.txt"


def main() -> None:
    if len(sys.argv) > 1:
        us_txt = Path(sys.argv[1])
    else:
        tmp = tempfile.TemporaryDirectory()
        us_txt = download_us_txt(Path(tmp.name))

    needed: set[tuple[str, str]] = set()
    with FUEL_CSV.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            state = (row.get("State") or "").strip().upper()
            if state in US_STATES:
                needed.add((normalize_place_name(row["City"]), state))

    rows: dict[tuple[str, str], tuple[str, str, float, float, int]] = {}
    with us_txt.open(encoding="utf-8") as fh:
        for line in fh:
            p = line.rstrip("\n").split("\t")
            if len(p) < 15 or p[8] != "US" or p[6] != "P":
                continue
            try:
                population = int(p[14] or 0)
            except ValueError:
                population = 0
            name, state = p[1], p[10]
            if state not in US_STATES:
                continue
            key = (normalize_place_name(name), state)
            if population < 100 and key not in needed:
                continue
            prev = rows.get(key)
            if prev is None or population > prev[4]:
                rows[key] = (name, state, float(p[4]), float(p[5]), population)

    # Ensure every town used by the fuel CSV plus a few spelling variants.
    for (name, state), (lat, lon) in OVERRIDES.items():
        rows[(normalize_place_name(name), state)] = (name, state, lat, lon, 100)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["name", "state", "latitude", "longitude", "population"])
        for key in sorted(rows):
            name, state, lat, lon, pop = rows[key]
            w.writerow([name, state, f"{lat:.7f}", f"{lon:.7f}", pop])
    print(f"Wrote {len(rows)} places to {OUT} ({OUT.stat().st_size / 1024:.0f} KB)")
    missing = needed - set(rows)
    if missing:
        print(f"WARNING: {len(missing)} station towns still unmatched: {sorted(missing)}")


if __name__ == "__main__":
    main()
