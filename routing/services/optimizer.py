"""Cost-optimal refuelling plan along a fixed route.

The problem is the classic "cheapest gas on a line" problem:

* the tank holds ``max_range_miles`` of driving (500 miles here),
* fuel is bought in any amount at stations beside the route,
* the destination is the end of the route.

The optimal greedy policy at each station is:

1. look for the first strictly cheaper station within one tank of driving;
2. if one exists, buy just enough to reach it;
3. otherwise fill the tank, because every station you can reach before an
   empty tank costs at least as much.

The starting tank is treated as full (500 miles) and its cost is not counted
as money spent during the trip; callers can override ``initial_fuel_miles``.
"""
from __future__ import annotations

EPSILON = 1e-6


def optimize_fuel_plan(
    total_distance_miles: float,
    stations: list[dict],
    *,
    mpg: float = 10.0,
    max_range_miles: float = 500.0,
    initial_fuel_miles: float | None = None,
) -> dict:
    """Return the cheapest refuelling plan.

    ``stations`` must have ``route_distance_miles`` and ``price_per_gallon``
    (plus whatever descriptive fields should be echoed in the plan).
    """
    if total_distance_miles < 0:
        raise ValueError("total_distance_miles must be non-negative")
    if mpg <= 0:
        raise ValueError("mpg must be positive")
    if max_range_miles <= 0:
        raise ValueError("max_range_miles must be positive")

    if initial_fuel_miles is None:
        initial_fuel_miles = max_range_miles
    initial_fuel_miles = max(0.0, min(float(initial_fuel_miles), max_range_miles))

    # Keep only stations that are on the route and before the destination.
    ordered = sorted(
        (
            dict(s)
            for s in stations
            if -EPSILON <= float(s["route_distance_miles"]) < total_distance_miles - EPSILON
            and float(s["price_per_gallon"]) > 0
        ),
        key=lambda s: (float(s["route_distance_miles"]), float(s["price_per_gallon"])),
    )

    # Collapse stations that sit at essentially the same route mile: only the
    # cheapest one can ever matter.
    deduped: list[dict] = []
    for station in ordered:
        pos = float(station["route_distance_miles"])
        if deduped and abs(pos - float(deduped[-1]["route_distance_miles"])) < 0.05:
            if float(station["price_per_gallon"]) < float(deduped[-1]["price_per_gallon"]):
                deduped[-1] = station
        else:
            deduped.append(station)

    destination = {"is_destination": True, "route_distance_miles": total_distance_miles}
    nodes = deduped + [destination]

    fuel = initial_fuel_miles  # measured in miles of remaining range
    current_pos = 0.0
    purchases: list[dict] = []

    for index, node in enumerate(nodes):
        pos = float(node["route_distance_miles"])
        leg = pos - current_pos
        if leg > fuel + 1e-4:
            raise InfeasibleRouteError(
                "No fuel station can be reached within the vehicle's range "
                f"around mile {current_pos:.1f} of the route."
            )
        fuel = max(0.0, fuel - leg)
        current_pos = pos

        if node.get("is_destination"):
            break

        price = float(node["price_per_gallon"])

        # Find the first strictly cheaper reachable node (destination counts).
        target_pos = None
        for next_node in nodes[index + 1 :]:
            next_pos = float(next_node["route_distance_miles"])
            if next_pos - pos > max_range_miles + EPSILON:
                break
            if next_node.get("is_destination") or float(next_node["price_per_gallon"]) < price - 1e-9:
                target_pos = next_pos
                break

        desired_fuel = (
            target_pos - pos if target_pos is not None else max_range_miles
        )
        desired_fuel = min(desired_fuel, max_range_miles)
        buy_miles = max(0.0, desired_fuel - fuel)
        buy_miles = min(buy_miles, max_range_miles - fuel)

        if buy_miles > EPSILON:
            gallons = buy_miles / mpg
            cost = gallons * price
            fuel_on_arrival = fuel
            fuel += buy_miles
            purchase = dict(node)
            purchase.update(
                {
                    "fuel_on_arrival_miles": fuel_on_arrival,
                    "fuel_after_purchase_miles": fuel,
                    "gallons_purchased": gallons,
                    "cost": cost,
                    "miles_of_fuel_purchased": buy_miles,
                }
            )
            purchases.append(purchase)

    total_gallons = sum(p["gallons_purchased"] for p in purchases)
    total_cost = sum(p["cost"] for p in purchases)
    fuel_on_arrival_at_destination = fuel

    for sequence, purchase in enumerate(purchases, start=1):
        purchase["sequence"] = sequence

    return {
        "mpg": mpg,
        "max_range_miles": max_range_miles,
        "tank_capacity_gallons": max_range_miles / mpg,
        "initial_fuel_miles": initial_fuel_miles,
        "initial_fuel_gallons": initial_fuel_miles / mpg,
        "total_distance_miles": total_distance_miles,
        "total_gallons_consumed": total_distance_miles / mpg,
        "total_gallons_purchased": total_gallons,
        "total_money_spent_on_fuel": total_cost,
        "fuel_remaining_at_destination_miles": fuel_on_arrival_at_destination,
        "number_of_fuel_stops": len(purchases),
        "stops": purchases,
    }


def optimize_with_minimum_purchase(
    total_distance_miles: float,
    stations: list[dict],
    *,
    min_stop_gallons: float = 5.0,
    max_iterations: int = 25,
    **kwargs,
) -> dict:
    """Optimise, then drop stations that would only get a tiny top-up.

    The continuous optimum can include sub-gallon purchases at a cluster of
    progressively cheaper stations.  A 0.4-gallon "fuel stop" is not useful
    in practice, so while the plan contains a purchase below
    ``min_stop_gallons`` we try removing those stations and re-optimising.
    The unconstrained optimum is always the lower bound; setting
    ``min_stop_gallons=0`` returns it unchanged.
    """
    stations = list(stations)
    plan = optimize_fuel_plan(total_distance_miles, stations, **kwargs)
    if min_stop_gallons <= 0:
        return plan

    def station_key(s: dict) -> tuple[str, str]:
        return (str(s.get("city", "")).lower(), str(s.get("state", "")))

    for _ in range(max_iterations):
        small = [s for s in plan["stops"] if s["gallons_purchased"] < min_stop_gallons]
        if not small:
            break

        # Try removing all tiny-purchase stations at once.
        small_keys = {station_key(s) for s in small}
        trial = [s for s in stations if station_key(s) not in small_keys]
        try:
            new_plan = optimize_fuel_plan(total_distance_miles, trial, **kwargs)
        except InfeasibleRouteError:
            # Otherwise remove the smallest purchases one at a time.
            removed = False
            for station in sorted(small, key=lambda s: s["gallons_purchased"]):
                trial = [s for s in stations if station_key(s) != station_key(station)]
                try:
                    new_plan = optimize_fuel_plan(total_distance_miles, trial, **kwargs)
                except InfeasibleRouteError:
                    continue
                stations = trial
                plan = new_plan
                removed = True
                break
            if not removed:
                break
            continue

        stations = trial
        plan = new_plan

    return plan


class InfeasibleRouteError(Exception):
    """Raised when gaps between stations exceed the vehicle's range."""
