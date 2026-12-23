import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from .models import FuelStation
from .services.cities import parse_city_state_query, resolve_local
from .services.geocoding import GeocodingError, geocode_location, is_in_usa
from .services.optimizer import (
    InfeasibleRouteError,
    optimize_fuel_plan,
    optimize_with_minimum_purchase,
)
from .services.stations import (
    build_route_measure,
    haversine_miles,
    project_stations_onto_route,
)


def station(city, state, lat, lon, price, name=None):
    return {
        "name": name or f"{city} Fuel",
        "address": "I-00, Exit 1",
        "city": city,
        "state": state,
        "price_per_gallon": price,
        "latitude": lat,
        "longitude": lon,
    }


class OptimizerTests(TestCase):
    def test_short_route_needs_no_fuel(self):
        plan = optimize_fuel_plan(400.0, [])
        self.assertEqual(plan["number_of_fuel_stops"], 0)
        self.assertEqual(plan["total_money_spent_on_fuel"], 0)
        self.assertAlmostEqual(plan["fuel_remaining_at_destination_miles"], 100.0)

    def test_greedy_buys_just_enough_to_reach_cheaper_station(self):
        stations = [
            {**station("A", "TX", 0, 0, 4.00), "route_distance_miles": 100.0},
            {**station("B", "TX", 0, 0, 3.00), "route_distance_miles": 600.0},
            {**station("C", "TX", 0, 0, 5.00), "route_distance_miles": 900.0},
        ]
        plan = optimize_fuel_plan(1000.0, stations)
        self.assertEqual(plan["number_of_fuel_stops"], 2)
        # 100 miles (10 gal) at $4.00 + 400 miles (40 gal) at $3.00
        self.assertAlmostEqual(plan["total_money_spent_on_fuel"], 160.0, places=6)
        self.assertEqual([s["city"] for s in plan["stops"]], ["A", "B"])
        self.assertAlmostEqual(plan["stops"][0]["gallons_purchased"], 10.0, places=6)
        self.assertAlmostEqual(plan["stops"][1]["gallons_purchased"], 40.0, places=6)

    def test_range_capacity_is_never_exceeded(self):
        stations = [
            {**station("A", "TX", 0, 0, 3.20), "route_distance_miles": 120.0},
            {**station("B", "TX", 0, 0, 3.10), "route_distance_miles": 350.0},
            {**station("C", "TX", 0, 0, 3.40), "route_distance_miles": 800.0},
            {**station("D", "TX", 0, 0, 3.05), "route_distance_miles": 1200.0},
        ]
        plan = optimize_fuel_plan(1500.0, stations)
        self.assertLessEqual(plan["max_range_miles"], 500.0)
        for stop in plan["stops"]:
            self.assertLessEqual(stop["fuel_after_purchase_miles"], 500.0 + 1e-6)
            self.assertGreaterEqual(stop["fuel_on_arrival_miles"], 0.0)
        # Fuel conservation: initial + bought - remaining = consumed
        self.assertAlmostEqual(
            plan["initial_fuel_gallons"]
            + plan["total_gallons_purchased"]
            - plan["fuel_remaining_at_destination_miles"] / plan["mpg"],
            plan["total_gallons_consumed"],
            places=6,
        )

    def test_infeasible_gap_raises(self):
        stations = [
            {**station("Only", "TX", 0, 0, 3.0), "route_distance_miles": 300.0},
        ]
        with self.assertRaises(InfeasibleRouteError):
            optimize_fuel_plan(1200.0, stations)

    def test_micro_purchases_are_pruned_when_feasible(self):
        stations = [
            {**station("Start town", "TX", 0, 0, 4.00), "route_distance_miles": 100.0},
            {**station("Tiny A", "TX", 0, 0, 3.90), "route_distance_miles": 590.0},
            {**station("Tiny B", "TX", 0, 0, 3.80), "route_distance_miles": 595.0},
            {**station("Main", "TX", 0, 0, 3.70), "route_distance_miles": 600.0},
            {**station("Near end", "TX", 0, 0, 3.00), "route_distance_miles": 1050.0},
        ]
        exact = optimize_fuel_plan(1100.0, stations)
        self.assertIn("Tiny A", [s["city"] for s in exact["stops"]])
        self.assertIn("Tiny B", [s["city"] for s in exact["stops"]])
        self.assertLess(
            next(s for s in exact["stops"] if s["city"] == "Tiny A")["gallons_purchased"],
            1.0,
        )

        practical = optimize_with_minimum_purchase(1100.0, stations, min_stop_gallons=5.0)
        self.assertNotIn("Tiny A", [s["city"] for s in practical["stops"]])
        self.assertNotIn("Tiny B", [s["city"] for s in practical["stops"]])
        for stop in practical["stops"]:
            self.assertGreaterEqual(stop["gallons_purchased"], 5.0)
        self.assertGreaterEqual(
            practical["total_money_spent_on_fuel"], exact["total_money_spent_on_fuel"]
        )


class StationProjectionTests(TestCase):
    def test_stations_are_projected_and_far_stations_dropped(self):
        # Straight line east along latitude 40, roughly 529 miles.
        coordinates = [[-100.0 + i * 0.01, 40.0] for i in range(1001)]
        points, cumulative = build_route_measure(coordinates)
        stations = [
            station("OnRoute", "KS", 40.0, -95.0, 3.10),
            station("Nearby", "KS", 40.20, -95.0, 3.20),
            station("Far", "KS", 42.0, -95.0, 1.00),
        ]
        projected = project_stations_onto_route(points, cumulative, stations, max_detour_miles=25.0)
        by_city = {s["city"]: s for s in projected}
        self.assertIn("OnRoute", by_city)
        self.assertIn("Nearby", by_city)
        self.assertNotIn("Far", by_city)
        # Halfway along the line.
        self.assertAlmostEqual(by_city["OnRoute"]["route_distance_miles"], cumulative[-1] / 2, delta=1.0)
        self.assertLess(
            by_city["OnRoute"]["distance_from_route_miles"],
            by_city["Nearby"]["distance_from_route_miles"],
        )
        self.assertTrue(
            haversine_miles(40.0, -95.0, 40.0, -95.0) == 0.0
        )


class GeocodingTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_local_gazetteer_resolves_common_city_queries(self):
        la = geocode_location("Los Angeles, CA")
        self.assertEqual(la["source"], "local_gazetteer")
        self.assertAlmostEqual(la["latitude"], 34.05223, places=4)
        self.assertAlmostEqual(la["longitude"], -118.24368, places=4)

        ny = geocode_location("New York, NY")
        self.assertEqual(ny["source"], "local_gazetteer")
        self.assertTrue(ny["display_name"].startswith("New York"))

    def test_parse_city_state_query(self):
        self.assertEqual(parse_city_state_query("Chicago, IL"), ("Chicago", "IL"))
        self.assertEqual(parse_city_state_query("Chicago, Illinois"), ("Chicago", "IL"))
        self.assertEqual(parse_city_state_query("Chicago, IL, USA"), ("Chicago", "IL"))
        self.assertIsNone(parse_city_state_query("123 Main St, Springfield, IL"))
        self.assertIsNone(parse_city_state_query("Toronto, ON"))
        self.assertIsNone(resolve_local("Not A Real Place, TX"))

    def test_us_bounding_boxes(self):
        self.assertTrue(is_in_usa(34.05, -118.24))
        self.assertTrue(is_in_usa(64.2, -149.9))  # Alaska
        self.assertTrue(is_in_usa(21.3, -157.8))  # Hawaii
        self.assertFalse(is_in_usa(51.51, -0.12))  # London
        self.assertFalse(is_in_usa(19.43, -99.13))  # Mexico City

    def test_obvious_non_us_query_is_rejected_without_network(self):
        with self.assertRaises(GeocodingError):
            geocode_location("Toronto, ON")


def straight_route():
    # ~700 miles east along latitude 40 (13.25 degrees longitude).
    coords = []
    for i in range(701):
        lon = -100.0 + i * (13.25 / 700)
        coords.append([lon, 40.0])
    return {
        "coordinates": coords,
        "distance_miles": 700.0,
        "duration_minutes": 650.0,
        "cached": False,
        "api_calls": 1,
        "elapsed_ms": 5,
    }


class RouteAPITests(TestCase):
    def setUp(self):
        cache.clear()
        FuelStation.objects.create(
            opis_id="1",
            name="First Station",
            address="I-00, Exit 1",
            city="Firsttown",
            state="KS",
            retail_price="2.00000000",
            latitude=40.0,
            longitude=-98.1,
        )
        FuelStation.objects.create(
            opis_id="2",
            name="Second Station",
            address="I-00, Exit 2",
            city="Secondtown",
            state="KS",
            retail_price="2.50000000",
            latitude=40.0,
            longitude=-92.44,
        )
        self.start = {
            "query": "Start, KS",
            "display_name": "Start, Kansas, United States",
            "latitude": 40.0,
            "longitude": -100.0,
            "source": "local_gazetteer",
            "cached": False,
        }
        self.finish = {
            "query": "Finish, KS",
            "display_name": "Finish, Kansas, United States",
            "latitude": 40.0,
            "longitude": -86.75,
            "source": "local_gazetteer",
            "cached": False,
        }

    def _get(self, params=None):
        params = params or {"start": "Start, KS", "finish": "Finish, KS"}
        with patch("routing.services.planner.geocode_location", side_effect=[self.start, self.finish]), patch(
            "routing.services.planner.fetch_route", return_value=straight_route()
        ):
            return self.client.get("/api/route/", params)

    def test_route_plans_two_fuel_stops(self):
        response = self._get()
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["meta"]["external_api_calls"]["routing_osrm"], 1)
        self.assertEqual(data["meta"]["external_api_calls"]["total"], 1)
        self.assertEqual(data["route"]["geometry_type"], "LineString")
        self.assertEqual(data["map"]["type"], "FeatureCollection")
        kinds = [f["properties"]["kind"] for f in data["map"]["features"]]
        self.assertEqual(kinds[:3], ["route", "start", "finish"])
        stops = data["fuel"]["stops"]
        self.assertEqual(len(stops), 2)
        self.assertEqual([s["city"] for s in stops], ["Firsttown", "Secondtown"])
        self.assertAlmostEqual(stops[0]["gallons_purchased"], 10.0, delta=0.2)
        self.assertAlmostEqual(stops[1]["gallons_purchased"], 10.0, delta=0.2)
        self.assertAlmostEqual(data["fuel"]["total_money_spent_on_fuel"], 45.0, delta=1.0)
        self.assertLessEqual(data["fuel"]["number_of_fuel_stops"], 2)

    def test_missing_parameters_returns_400(self):
        response = self._get({"start": "Start, KS"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("start", response.json()["error"])
        self.assertIn("finish", response.json()["error"])

    def test_same_start_and_finish_returns_400(self):
        with patch("routing.services.planner.geocode_location", return_value=self.start):
            response = self.client.get(
                "/api/route/", {"start": "Start, KS", "finish": "Start, KS"}
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("same location", response.json()["error"])

    def test_post_json_is_supported(self):
        with patch("routing.services.planner.geocode_location", side_effect=[self.start, self.finish]), patch(
            "routing.services.planner.fetch_route", return_value=straight_route()
        ):
            response = self.client.post(
                "/api/route/",
                data=json.dumps({"start": "Start, KS", "finish": "Finish, KS"}),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["fuel"]["number_of_fuel_stops"], 2)

    def test_invalid_json_returns_400(self):
        response = self.client.post(
            "/api/route/", data="{not json", content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)

    def test_method_not_allowed(self):
        response = self.client.put("/api/route/")
        self.assertEqual(response.status_code, 405)

    def test_geocoding_error_returns_400(self):
        with patch(
            "routing.services.planner.geocode_location",
            side_effect=GeocodingError("Could not find location 'Nowhere, XX' within the United States."),
        ):
            response = self.client.get(
                "/api/route/", {"start": "Nowhere, XX", "finish": "Finish, KS"}
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Could not find", response.json()["error"])

    def test_health_and_index(self):
        self.assertEqual(self.client.get("/api/health/").status_code, 200)
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "US Fuel-Optimised Route Planner")
