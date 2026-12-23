"""Load the supplied fuel-price CSV into the FuelStation table."""
from __future__ import annotations

import csv
from pathlib import Path

from django.core.cache import cache
from django.db import transaction

from ..models import FuelStation
from .cities import US_STATES, lookup_city

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
FUEL_PRICES_FILE = DATA_DIR / "fuel-prices-for-be-assessment.csv"


def load_stations(verbose: bool = False) -> dict:
    """Replace the FuelStation table with rows from the assessment CSV.

    Rows outside the USA (the CSV also has Canadian provinces) or whose town
    is unknown to the gazetteer are skipped.
    """
    loaded = 0
    skipped_non_us = 0
    skipped_no_coords: list[str] = []

    objects: list[FuelStation] = []
    with FUEL_PRICES_FILE.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            state = (row.get("State") or "").strip().upper()
            city = (row.get("City") or "").strip()
            if state not in US_STATES:
                skipped_non_us += 1
                continue
            place = lookup_city(city, state)
            if place is None:
                skipped_no_coords.append(f"{city}, {state}")
                continue
            try:
                price = float(row["Retail Price"])
            except (TypeError, ValueError):
                continue
            objects.append(
                FuelStation(
                    opis_id=(row.get("OPIS Truckstop ID") or "").strip(),
                    name=(row.get("Truckstop Name") or "").strip()[:255],
                    address=(row.get("Address") or "").strip()[:255],
                    city=city[:120],
                    state=state,
                    rack_id=(row.get("Rack ID") or "").strip()[:32],
                    retail_price=row["Retail Price"],
                    latitude=place["latitude"],
                    longitude=place["longitude"],
                )
            )
            loaded += 1

    with transaction.atomic():
        FuelStation.objects.all().delete()
        FuelStation.objects.bulk_create(objects, batch_size=500)

    cache.delete("stations:v1:representatives")
    summary = {
        "loaded": loaded,
        "skipped_non_us": skipped_non_us,
        "skipped_unknown_city": len(skipped_no_coords),
        "unknown_cities": skipped_no_coords,
    }
    if verbose:
        print(
            f"Loaded {loaded} US station rows "
            f"(skipped {skipped_non_us} non-US rows, "
            f"{len(skipped_no_coords)} rows with unknown towns)."
        )
    return summary
