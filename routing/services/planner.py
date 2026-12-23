"""Orchestrates geocoding, routing, station projection and fuel optimisation."""
from __future__ import annotations

import time

from .geocoding import GeocodingError, geocode_location
from .optimizer import InfeasibleRouteError, optimize_with_minimum_purchase
from .routing import RoutingError, fetch_route
from .stations import (
    DEFAULT_MAX_DETOUR_MILES,
    build_route_measure,
    get_station_representatives,
    project_stations_onto_route,
)

ASSESSMENT_MPG = 10.0
ASSESSMENT_MAX_RANGE_MILES = 500.0
DEFAULT_MIN_STOP_GALLONS = 5.0


class PlanError(Exception):
    def __init__(self, message: str, status: int = 400, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.details = details or {}


ASSUMPTIONS = [
    "The vehicle starts with a full tank (500 miles of range) unless initial_fuel_miles is supplied; the cost of that starting fuel is not counted as money spent during the trip.",
    "Fuel consumption is 10 miles per gallon, so the 500-mile tank holds 50 gallons.",
    "Fuel stations are the truck stops in the supplied OPIS CSV; a station's coordinate is its city's coordinate because the CSV has no street-level coordinates.",
    "A station is considered to be on the route when its city is within max_detour_miles (default 25) of the OSRM route geometry.",
    "Fuel can be purchased in any quantity at each stop, and the tank can never hold more than 500 miles of range.",
    "The continuous optimum can include tiny top-ups at a cluster of progressively cheaper stations; by default stations whose purchase would be under 5 gallons are removed and the plan is re-optimised so each displayed fuel stop is practical (set min_stop_gallons=0 for the unconstrained optimum).",
    "The map is returned as a GeoJSON FeatureCollection containing the OSRM LineString and Point features for the start, finish and each fuel stop.",
]


def _round(value, digits: int):
    if value is None:
        return None
    return round(float(value), digits)


def _station_for_response(stop: dict, index: int) -> dict:
    return {
        "sequence": stop["sequence"],
        "name": stop["name"],
        "address": stop["address"],
        "city": stop["city"],
        "state": stop["state"],
        "price_per_gallon": _round(stop["price_per_gallon"], 5),
        "latitude": _round(stop["latitude"], 6),
        "longitude": _round(stop["longitude"], 6),
        "route_distance_miles": _round(stop["route_distance_miles"], 2),
        "distance_from_route_miles": _round(stop["distance_from_route_miles"], 2),
        "fuel_on_arrival_miles": _round(stop["fuel_on_arrival_miles"], 2),
        "fuel_after_purchase_miles": _round(stop["fuel_after_purchase_miles"], 2),
        "miles_of_fuel_purchased": _round(stop["miles_of_fuel_purchased"], 2),
        "gallons_purchased": _round(stop["gallons_purchased"], 4),
        "cost": _round(stop["cost"], 2),
        "geometry_index": index,
    }


def plan_route(
    start_query: str,
    finish_query: str,
    *,
    mpg: float = ASSESSMENT_MPG,
    max_range_miles: float = ASSESSMENT_MAX_RANGE_MILES,
    initial_fuel_miles: float | None = None,
    max_detour_miles: float = DEFAULT_MAX_DETOUR_MILES,
    min_stop_gallons: float = DEFAULT_MIN_STOP_GALLONS,
) -> dict:
    started = time.perf_counter()

    if not start_query or not finish_query:
        raise PlanError("Both 'start' and 'finish' are required.")

    try:
        start = geocode_location(start_query)
        finish = geocode_location(finish_query)
    except GeocodingError as exc:
        raise PlanError(str(exc), status=400) from exc

    if (
        abs(start["latitude"] - finish["latitude"]) < 1e-6
        and abs(start["longitude"] - finish["longitude"]) < 1e-6
    ):
        raise PlanError("Start and finish resolve to the same location.")

    geocoding_calls = int(not start.get("cached", False) and start["source"] == "nominatim") + int(
        not finish.get("cached", False) and finish["source"] == "nominatim"
    )

    try:
        route = fetch_route(start, finish)
    except RoutingError as exc:
        raise PlanError(str(exc), status=502) from exc

    routing_calls = int(route.get("api_calls", 1))
    route_coordinates = route["coordinates"]
    route_points, cumulative_miles = build_route_measure(route_coordinates)
    total_distance_miles = cumulative_miles[-1]

    stations = get_station_representatives()
    candidates = project_stations_onto_route(
        route_points,
        cumulative_miles,
        stations,
        max_detour_miles=max_detour_miles,
    )

    try:
        plan = optimize_with_minimum_purchase(
            total_distance_miles,
            candidates,
            min_stop_gallons=min_stop_gallons,
            mpg=mpg,
            max_range_miles=max_range_miles,
            initial_fuel_miles=initial_fuel_miles,
        )
    except (InfeasibleRouteError, ValueError) as exc:
        raise PlanError(str(exc), status=422) from exc

    stops = [_station_for_response(stop, i) for i, stop in enumerate(plan["stops"])]

    # GeoJSON map: route line + start/finish + recommended fuel stops.
    features = [
        {
            "type": "Feature",
            "properties": {
                "kind": "route",
                "name": "Driving route",
                "provider": "OSRM",
                "distance_miles": _round(total_distance_miles, 2),
                "duration_minutes": _round(route["duration_minutes"], 1),
            },
            "geometry": {"type": "LineString", "coordinates": route_coordinates},
        },
        {
            "type": "Feature",
            "properties": {
                "kind": "start",
                "name": start["display_name"],
                "query": start_query,
            },
            "geometry": {
                "type": "Point",
                "coordinates": [_round(start["longitude"], 6), _round(start["latitude"], 6)],
            },
        },
        {
            "type": "Feature",
            "properties": {
                "kind": "finish",
                "name": finish["display_name"],
                "query": finish_query,
            },
            "geometry": {
                "type": "Point",
                "coordinates": [_round(finish["longitude"], 6), _round(finish["latitude"], 6)],
            },
        },
    ]
    for stop in stops:
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "kind": "fuel_stop",
                    "sequence": stop["sequence"],
                    "name": stop["name"],
                    "city": stop["city"],
                    "state": stop["state"],
                    "address": stop["address"],
                    "price_per_gallon": stop["price_per_gallon"],
                    "route_distance_miles": stop["route_distance_miles"],
                    "distance_from_route_miles": stop["distance_from_route_miles"],
                    "gallons_purchased": stop["gallons_purchased"],
                    "cost": stop["cost"],
                    "fuel_on_arrival_miles": stop["fuel_on_arrival_miles"],
                    "fuel_after_purchase_miles": stop["fuel_after_purchase_miles"],
                },
                "geometry": {
                    "type": "Point",
                    "coordinates": [stop["longitude"], stop["latitude"]],
                },
            }
        )

    osm_url = (
        "https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route="
        f"{start['latitude']:.6f},{start['longitude']:.6f};"
        f"{finish['latitude']:.6f},{finish['longitude']:.6f}"
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    return {
        "start": {
            "query": start_query,
            "display_name": start["display_name"],
            "latitude": _round(start["latitude"], 6),
            "longitude": _round(start["longitude"], 6),
            "geocoder": start["source"],
        },
        "finish": {
            "query": finish_query,
            "display_name": finish["display_name"],
            "latitude": _round(finish["latitude"], 6),
            "longitude": _round(finish["longitude"], 6),
            "geocoder": finish["source"],
        },
        "route": {
            "provider": "OSRM (router.project-osrm.org)",
            "distance_miles": _round(total_distance_miles, 2),
            "duration_minutes": _round(route["duration_minutes"], 1),
            "geometry_type": "LineString",
            "geometry_coordinates_count": len(route_coordinates),
        },
        "fuel": {
            "mpg": plan["mpg"],
            "max_range_miles": plan["max_range_miles"],
            "tank_capacity_gallons": _round(plan["tank_capacity_gallons"], 2),
            "initial_fuel_miles": _round(plan["initial_fuel_miles"], 2),
            "initial_fuel_gallons": _round(plan["initial_fuel_gallons"], 2),
            "total_distance_miles": _round(plan["total_distance_miles"], 2),
            "total_gallons_consumed": _round(plan["total_gallons_consumed"], 4),
            "total_gallons_purchased": _round(plan["total_gallons_purchased"], 4),
            "total_money_spent_on_fuel": _round(plan["total_money_spent_on_fuel"], 2),
            "fuel_remaining_at_destination_miles": _round(
                plan["fuel_remaining_at_destination_miles"], 2
            ),
            "number_of_fuel_stops": plan["number_of_fuel_stops"],
            "minimum_purchase_gallons_for_stop": min_stop_gallons,
            "stops": stops,
        },
        "map": {
            "type": "FeatureCollection",
            "features": features,
            "view_url": osm_url,
        },
        "assumptions": ASSUMPTIONS,
        "meta": {
            "external_api_calls": {
                "geocoding_nominatim": geocoding_calls,
                "routing_osrm": routing_calls,
                "total": geocoding_calls + routing_calls,
            },
            "cached": {
                "geocoding": bool(start.get("cached") and finish.get("cached")),
                "routing": bool(route.get("cached")),
            },
            "stations_in_price_list_us": len(stations),
            "stations_within_detour_of_route": len(candidates),
            "max_detour_miles": max_detour_miles,
            "response_time_ms": elapsed_ms,
        },
    }
