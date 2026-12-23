# US Fuel-Optimised Route API (Spotter Backend Django Engineer assessment)

A Django JSON API that takes a **start** and **finish** location in the USA and returns:

- the driving route,
- a map-ready GeoJSON feature collection of the route and fuel stops,
- the optimal places to fuel up (cost-effective based on the supplied OPIS fuel prices),
- the total money spent on fuel for a vehicle with a **500-mile range** and **10 mpg**.

Built with the latest stable Django: **Django 6.1.4** (Python 3.12+; tested on Python 3.14).

---

## Quick start

```bash
cd spotter-fuel-route
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python manage.py migrate
python manage.py load_stations   # optional: first API call auto-loads if empty
python manage.py runserver
```

Open **http://127.0.0.1:8000/** for a small Leaflet map UI, or call the API directly.

Run the test suite:

```bash
python manage.py test
```

---

## API

### `GET /api/route/` or `POST /api/route/`

GET query parameters (or a JSON body for POST):

| Parameter | Required | Default | Description |
| --- | --- | --- | --- |
| `start` | yes | — | US start location, e.g. `Los Angeles, CA` |
| `finish` | yes | — | US finish location, e.g. `New York, NY` |
| `mpg` | no | `10` | Vehicle efficiency |
| `max_range_miles` | no | `500` | Tank range in miles |
| `initial_fuel_miles` | no | `max_range_miles` | Fuel in the tank at the start |
| `max_detour_miles` | no | `25` | How far from the route a station may be |
| `min_stop_gallons` | no | `5` | Tiny top-ups below this are removed and the plan is re-optimised (`0` = unconstrained optimum) |

Examples:

```bash
curl "http://127.0.0.1:8000/api/route/?start=Los%20Angeles,%20CA&finish=New%20York,%20NY"
```

```bash
curl -X POST http://127.0.0.1:8000/api/route/ \
  -H "Content-Type: application/json" \
  -d '{"start": "Chicago, IL", "finish": "Houston, TX"}'
```

### Response shape

```json
{
  "start": { "query": "Los Angeles, CA", "latitude": 34.05223, "longitude": -118.24368, "geocoder": "local_gazetteer" },
  "finish": { "query": "New York, NY", "latitude": 40.71427, "longitude": -74.00597, "geocoder": "local_gazetteer" },
  "route": {
    "provider": "OSRM (router.project-osrm.org)",
    "distance_miles": 2789.11,
    "duration_minutes": 2988.0,
    "geometry_type": "LineString",
    "geometry_coordinates_count": 33953
  },
  "fuel": {
    "mpg": 10.0,
    "max_range_miles": 500.0,
    "tank_capacity_gallons": 50.0,
    "initial_fuel_miles": 500.0,
    "total_gallons_consumed": 278.91,
    "total_gallons_purchased": 228.91,
    "total_money_spent_on_fuel": 690.48,
    "fuel_remaining_at_destination_miles": 0.0,
    "number_of_fuel_stops": 11,
    "stops": [
      {
        "sequence": 1,
        "name": "Maverik #674",
        "address": "I-15, Exit 45",
        "city": "North Las Vegas",
        "state": "NV",
        "price_per_gallon": 3.28233,
        "latitude": 36.19886,
        "longitude": -115.1175,
        "route_distance_miles": 271.6,
        "distance_from_route_miles": 0.97,
        "fuel_on_arrival_miles": 228.4,
        "fuel_after_purchase_miles": 500.0,
        "gallons_purchased": 27.16,
        "cost": 89.15
      }
    ]
  },
  "map": {
    "type": "FeatureCollection",
    "features": [
      { "type": "Feature", "properties": { "kind": "route" }, "geometry": { "type": "LineString", "coordinates": [[-118.24, 34.05]] } },
      { "type": "Feature", "properties": { "kind": "start" }, "geometry": { "type": "Point", "coordinates": [-118.24, 34.05] } },
      { "type": "Feature", "properties": { "kind": "finish" }, "geometry": { "type": "Point", "coordinates": [-74.00, 40.71] } },
      { "type": "Feature", "properties": { "kind": "fuel_stop", "sequence": 1 }, "geometry": { "type": "Point", "coordinates": [-115.11, 36.19] } }
    ],
    "view_url": "https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route=..."
  },
  "meta": {
    "external_api_calls": { "geocoding_nominatim": 0, "routing_osrm": 1, "total": 1 },
    "stations_in_price_list_us": 3808,
    "stations_within_detour_of_route": 295,
    "response_time_ms": 1718
  }
}
```

`map` is a standard GeoJSON `FeatureCollection` containing the full OSRM route
`LineString`, the start/finish `Point`s and a `Point` for every recommended fuel
stop. The UI at `/` renders exactly this data with Leaflet.

Status codes:

- `200` — success
- `400` — missing/invalid parameters or a location that is not in the USA
- `405` — method not allowed
- `422` — no feasible refuelling plan (a gap with no station within range)
- `502` — upstream routing provider unavailable

### `GET /api/health/`

Returns `{"status": "ok", "django_version": "6.1.4", "stations": 7531}`.

---

## How it works

### 1. Data

- `routing/data/fuel-prices-for-be-assessment.csv` — the supplied OPIS file: 8,151 rows.
- `routing/data/us_cities.csv` — a compact US gazetteer generated from the
  free GeoNames US dump (`scripts/build_us_cities.py`). It contains every US
  populated place with population ≥ 100 plus every town mentioned in the fuel
  CSV.
- Rows outside the USA (the CSV includes Canadian provinces) are ignored:
  7,531 US rows are loaded into the `FuelStation` table.
- The CSV has city/state but no street coordinates, so each station is placed at
  its town's coordinate. Within one town, only the cheapest station can ever be
  chosen, so the API keeps the cheapest station per town (about 3,808 stations
  when all are loaded; 3,808 distinct US towns in the CSV).

`python manage.py load_stations` imports the CSV. If the table is empty on the
first API call, it is loaded automatically.

### 2. Geocoding (free, no API key)

- `City, ST` (or `City, State Name`) queries are resolved from the bundled
  gazetteer with **zero network calls**.
- Anything else (a street address or an unknown town) falls back to
  **OpenStreetMap Nominatim** (`/search`, `countrycodes=us`, one call per
  unresolved location). Results are cached for 24 hours.
- Non-US input is rejected; locations are checked against US bounding boxes
  (contiguous US + Alaska + Hawaii + DC).

### 3. Routing (free, no API key)

- One call to the public **OSRM** demo server:
  `GET https://router.project-osrm.org/route/v1/driving/{lon},{lat};{lon},{lat}?overview=full&geometries=geojson&steps=false`
- For a normal `City, ST` request that is **exactly 1 external routing call**
  and **0 geocoding calls**. With address inputs it is 3 calls at most (2
  Nominatim + 1 OSRM).
- Route responses and geocodes are cached (24h, Django cache), so repeating a
  request returns in ~0.1s without touching either external service.

### 4. Projecting stations onto the route

- Route geometry is converted to cumulative miles using the haversine formula.
- Route vertices are bucketed into a 0.1° grid; each station checks only nearby
  cells. A coast-to-coast projection takes ~0.1 seconds.
- A station is kept when its distance from the route is ≤ `max_detour_miles`
  (default 25 miles) and is assigned the cumulative route mile of the nearest
  route point.

### 5. Optimal fuel plan

`routing/services/optimizer.py` implements the optimal greedy policy for the
"cheapest fuel on a line" problem:

1. At a station, look for the **first strictly cheaper station** within one
   full tank (500 miles).
2. If there is one, buy just enough fuel to reach it.
3. Otherwise fill the tank, because every reachable station before an empty
   tank is at least as expensive.
4. The destination is treated as a “cheaper” node so the last purchase is only
   what is needed to arrive, not a full tank.

This is exact for continuous purchases and gives the minimum total cost. The
continuous optimum can contain sub-gallon top-ups at a cluster of progressively
cheaper stations, so by default (`min_stop_gallons=5`) stations that would
receive less than 5 gallons are removed and the plan is re-optimised. This
changed the coast-to-coast example from $690.07 to $690.48 while producing 11
practical stops instead of 17. Pass `min_stop_gallons=0` to get the
unconstrained optimum.

The response reports `total_money_spent_on_fuel`, `total_gallons_purchased`,
`total_gallons_consumed` (distance / 10) and each stop's price, gallons, cost
and fuel levels.

### 6. Performance

For `Los Angeles, CA` → `New York, NY` (2,789 miles, ~34k geometry points):

| Phase | Time |
| --- | --- |
| Geocoding (local gazetteer) | < 1 ms |
| OSRM route request (uncached) | ~1.4 s |
| Station projection + optimisation | ~0.2 s |
| Total first request | ~1.7 s |
| Repeat request (cached route/geocode) | ~0.1 s |

`GZipMiddleware` is enabled so the JSON (with full route geometry) is
compressed when the client accepts gzip.

---

## Assumptions

1. The vehicle starts with a full tank (500 miles / 50 gallons) unless
   `initial_fuel_miles` is supplied. The cost of that starting fuel is **not**
   counted as money spent during the trip; pass `initial_fuel_miles=0` to price
   the whole trip. The README's “money spent” is the money spent at fuel stops
   along the route.
2. Fuel consumption is 10 miles per gallon; range is 500 miles (50-gallon tank).
3. Stations are the truck stops in the supplied OPIS CSV. The CSV only has
   city/state, so each station uses its city's coordinates.
4. A station is "along the route" when its city is within 25 miles of the
   route geometry. No monetary detour penalty is added.
5. Fuel can be bought in arbitrary quantities at each stop.
6. The map is returned as GeoJSON. The `/` page is a demo client that draws it
   with Leaflet and OpenStreetMap tiles.
7. The supplied price list is sparse in a few states (e.g. only 16 California
   stations, all in the south). If a route cannot be completed within 500-mile
   legs using the supplied stations, the API returns `422` with a clear message
   instead of inventing stations. For example `Los Angeles, CA` → `New York, NY`
   is feasible, while `San Diego, CA` → `Seattle, WA` is not.

---

## Project layout

```
spotter-fuel-route/
├── config/                       Django project settings/urls
├── routing/
│   ├── data/
│   │   ├── fuel-prices-for-be-assessment.csv
│   │   └── us_cities.csv
│   ├── management/commands/load_stations.py
│   ├── migrations/
│   ├── services/
│   │   ├── cities.py             offline US city/state lookup
│   │   ├── geocoding.py         local + Nominatim fallback
│   │   ├── routing.py           OSRM client + cache
│   │   ├── stations.py          CSV loader helpers + route projection
│   │   ├── station_loader.py    CSV -> FuelStation table
│   │   ├── optimizer.py         optimal fuel-stop algorithm
│   │   └── planner.py           orchestration + response builder
│   ├── templates/routing/index.html
│   ├── tests.py                 18 unit/API tests
│   ├── models.py
│   ├── views.py
│   └── urls.py
├── scripts/build_us_cities.py    rebuilds us_cities.csv from GeoNames
├── requirements.txt
└── manage.py
```
