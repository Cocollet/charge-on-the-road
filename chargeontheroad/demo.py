"""A made-up trip, to try the screens without any key: COTR_DEMO=1."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .geo import RouteLine
from .google import Route
from .sources.france import Group, Site
from .tariffs import Price
from .trip import Stop

PLACES = [
    {"id": "demo-1", "name": "Exempleville", "detail": "Pays imaginaire"},
    {"id": "demo-2", "name": "Exemple-sur-Mer", "detail": "Pays imaginaire"},
]
METRES_PER_DEGREE = 111_195
LENGTH_M = 690_000

# name, network, km, detour in minutes, kW, on a service area, price
STOPS = [
    ("Aire A", "Réseau 1", 22, 1.0, 300, True, 0.55),
    ("Zone B", "Réseau 2", 58, 4.0, 400, False, 0.49),
    ("Aire C", "Réseau 3", 90, 1.0, 350, True, 0.61),
    ("Aire D", "Réseau 1", 131, 1.0, 150, True, None),
    ("Zone E", "Réseau 4", 188, 9.0, 300, False, 0.39),
    ("Aire F", "Réseau 2", 240, 1.5, 300, True, 0.59),
    ("Aire G", "Réseau 3", 331, 1.0, 350, True, 0.52),
    ("Aire H", "Réseau 1", 512, 1.0, 300, True, 0.52),
]


def route() -> Route:
    line = RouteLine([(40.0 + km * 1000 / METRES_PER_DEGREE, 0.0) for km in range(0, 691, 10)])
    seconds = 7 * 3600 + 20 * 60
    return Route(line, seconds, [(0.0, 0.0), (line.length_m, seconds)], line.points[-1])


def stops(min_power_kw: float, max_detour_min: float) -> tuple[list[Stop], int]:
    trip_route, found, hidden = route(), [], 0
    for name, network, km, detour, power, area, price in STOPS:
        if power < min_power_kw:
            continue
        if detour > max_detour_min:
            hidden += 1
            continue
        lat, lng = trip_route.line.at(km * 1000)
        site = Site(name, name, network, lat, lng, [Group(power, 8)])
        found.append(
            Stop(
                site.id,
                name,
                network,
                lat,
                lng,
                km * 1000,
                trip_route.seconds_at(km * 1000) + detour * 30,
                detour * 60,
                power,
                8,
                area,
                Price(price) if price is not None else None,
            )  # fmt: skip
        )
    return found, hidden


def trip_answer(min_power_kw: float, max_detour_min: float) -> dict:
    from .app import trip_answer as answer

    found, hidden = stops(min_power_kw, max_detour_min)
    return answer(route(), found, hidden, datetime.now(UTC), 29.0)


def battery() -> dict:
    measured = datetime.now(UTC) - timedelta(minutes=4)
    return {"connected": True, "name": "Voiture d’exemple", "percent": 82, "measuredAt": measured.isoformat()}
