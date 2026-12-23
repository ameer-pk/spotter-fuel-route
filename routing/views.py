import json

import django
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt

from .models import FuelStation
from .services.planner import (
    ASSESSMENT_MAX_RANGE_MILES,
    ASSESSMENT_MPG,
    PlanError,
    plan_route,
)


def _parse_float(params: dict, name: str, default, *, minimum=None, maximum=None):
    raw = params.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise PlanError(f"'{name}' must be a number.") from exc
    if value != value or value in (float("inf"), float("-inf")):
        raise PlanError(f"'{name}' must be a finite number.")
    if minimum is not None and value < minimum:
        raise PlanError(f"'{name}' must be at least {minimum}.")
    if maximum is not None and value > maximum:
        raise PlanError(f"'{name}' must be at most {maximum}.")
    return value


def _extract_params(request) -> dict:
    if request.method == "POST":
        content_type = (request.content_type or "").split(";")[0].strip().lower()
        if content_type == "application/json":
            try:
                body = json.loads(request.body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise PlanError("Request body must be valid JSON.") from exc
            if not isinstance(body, dict):
                raise PlanError("Request body must be a JSON object.")
            return body
        return request.POST.dict()
    return request.GET.dict()


@csrf_exempt
def route_api(request):
    """GET or POST /api/route/ -- plan a US route and optimal fuel stops."""
    if request.method not in ("GET", "POST"):
        return JsonResponse(
            {"error": "Only GET and POST are supported."}, status=405
        )

    try:
        params = _extract_params(request)
        start = str(params.get("start") or "").strip()
        finish = str(params.get("finish") or "").strip()
        if not start or not finish:
            raise PlanError(
                "Both 'start' and 'finish' are required, e.g. "
                "start=Los Angeles, CA&finish=New York, NY"
            )

        mpg = _parse_float(params, "mpg", ASSESSMENT_MPG, minimum=0.01, maximum=1000)
        max_range = _parse_float(
            params,
            "max_range_miles",
            ASSESSMENT_MAX_RANGE_MILES,
            minimum=1,
            maximum=10000,
        )
        initial_fuel_raw = params.get("initial_fuel_miles")
        initial_fuel = (
            None
            if initial_fuel_raw in (None, "")
            else _parse_float(
                params, "initial_fuel_miles", max_range, minimum=0, maximum=max_range
            )
        )
        max_detour = _parse_float(
            params, "max_detour_miles", 25.0, minimum=0, maximum=500
        )
        min_stop_gallons = _parse_float(
            params, "min_stop_gallons", 5.0, minimum=0, maximum=500
        )

        result = plan_route(
            start,
            finish,
            mpg=mpg,
            max_range_miles=max_range,
            initial_fuel_miles=initial_fuel,
            max_detour_miles=max_detour,
            min_stop_gallons=min_stop_gallons,
        )
        return JsonResponse(result)
    except PlanError as exc:
        payload = {"error": exc.message}
        if exc.details:
            payload["details"] = exc.details
        return JsonResponse(payload, status=exc.status)


def health(request):
    return JsonResponse(
        {
            "status": "ok",
            "django_version": django.get_version(),
            "stations": FuelStation.objects.count(),
        }
    )


def index(request):
    return render(request, "routing/index.html")
