"""A made-up country, to try the screens without any key: COTR_DEMO=1."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .geo import Point, RouteLine
from .google import Route
from .sources.france import Group, Site
from .store import Store

PLACES = [
    {"id": "demo-1", "name": "Exempleville", "detail": "Pays imaginaire"},
    {"id": "demo-2", "name": "Exemple-sur-Mer", "detail": "Pays imaginaire"},
]
# Two roads between the same places
EAST = [
    (46.0, 7.0),
    (46.6, 7.2),
    (47.4, 7.6),
    (48.4, 7.5),
    (48.8, 7.3),
    (49.1, 6.3),
    (49.6, 6.1),
    (50.1, 5.4),
]
WEST = [(46.0, 7.0), (46.6, 6.5), (47.2, 6.0), (48.2, 6.4), (49.1, 6.2), (49.6, 6.1), (50.1, 5.4)]

# name, network, position, detour in minutes, kW, points, price or tariff
SITES = [
    ("Aire de l’Est, Exemple-les-Bains", "Réseau 1", (46.60, 7.21), 1, 300, 6, "francs"),
    ("Zone des Prés", "Réseau 2", (47.00, 7.41), 4, 400, 12, "night"),
    ("Hôtel de la Plaine, Exemple-sur-Rivière-le-Haut", "Réseau 3", (47.40, 7.60), 1, 350, 8, 0.61),
    ("Aire des Vignes", "Réseau 1", (47.90, 7.55), 1, 150, 4, None),
    ("Zone du Port", "Réseau 4", (48.10, 7.54), 9, 300, 4, 0.39),
    ("Aire du Château", "Réseau 2", (48.40, 7.50), 1, 400, 16, 0.59),
    ("Aire du Plateau", "Réseau 3", (49.10, 6.30), 1, 350, 8, 0.52),
    ("Parc du Lac", "Réseau 4", (47.21, 6.01), 3, 300, 6, 0.62),
    ("Aire de l’Ouest", "Réseau 1", (48.20, 6.41), 1, 300, 8, 0.58),
    ("Aire de la Rivière", "Réseau 1", (49.60, 6.10), 1, 300, 6, 0.57),
]
DAY = [
    {
        "price_components": [{"type": "ENERGY", "price": 0.49}],
        "restrictions": {"start_time": "07:00", "end_time": "22:00"},
    },
    {"price_components": [{"type": "ENERGY", "price": 0.29}]},
    {
        "price_components": [{"type": "CONGESTION_TIME", "price": 30}],
        "restrictions": {"min_vehicle_soc": 80, "min_congestion_threshold": 85},
    },
]
FRANCS = [
    {"price_components": [{"type": "ENERGY", "price": 0.59}]},
    {"price_components": [{"type": "TIME", "price": 6}], "restrictions": {"min_duration": 2700}},
]
TARIFFS = {
    "night": {"currency": "EUR", "tax_included": "YES", "elements": DAY},
    "francs": {"currency": "CHF", "tax_included": "YES", "elements": FRANCS},
}
DETOURS = {site[2]: site[3] * 60 for site in SITES}


def fill(store: Store) -> None:
    sites = [
        Site(
            f"demo-{i}",
            name,
            network,
            *position,
            [Group(power, points, price, None) if price in TARIFFS else Group(power, points, None, price)],
        )
        for i, (name, network, position, _, power, points, price) in enumerate(SITES)
    ]
    store.replace_sites("demo", sites, TARIFFS)


def routes() -> list[Route]:
    found = []
    for name, points, hours in (("A35", EAST, 5.6), ("A31", WEST, 5.9)):
        line, seconds = RouteLine(points), hours * 3600
        found.append(Route(line, seconds, [(0.0, 0.0), (line.length_m, seconds)], line.points[-1], name))
    return found


async def seconds_via(start: Point, stop: Point | None, end: Point, headings: object = None) -> float:
    return 600.0 + (DETOURS.get(stop, 0) if stop else 0)


def amenities(sites: list[Site]) -> dict[str, dict[str, list[str]]]:
    full = {
        "food": ["Le Relais", "Burger d’exemple"],
        "cafe": ["Café du Coin"],
        "toilets": [],
        "playground": [],
    }
    some = {"shop": ["Marché d’exemple"], "toilets": []}
    return {s.id: full if s.name.startswith("Aire") else some for s in sites}


def battery() -> dict:
    measured = datetime.now(UTC) - timedelta(minutes=4)
    return {"connected": True, "name": "Voiture d’exemple", "percent": 82, "measuredAt": measured.isoformat()}


def status(sites: list[tuple[str, Site]]) -> dict[str, dict]:
    now, found = datetime.now(UTC) - timedelta(minutes=2), {}
    for _, site in sites:
        number, points = int(site.id.split("-")[1]), sum(g.count for g in site.groups)
        free = {1: 5, 2: 0, 5: 7}.get(number, points // 2)
        down = points if number == 6 else 0
        if number != 4:
            counts = {"free": 0 if down else free, "busy": 0 if down else points - free, "down": down}
            found[site.id] = {**counts, "unknown": 0, "at": now.isoformat()}
    return found
