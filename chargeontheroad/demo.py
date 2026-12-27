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

# name, network, position, detour in minutes, kW, points, price
SITES = [
    ("Aire de l’Est", "Réseau 1", (46.60, 7.21), 1, 300, 6, 0.55),
    ("Zone des Prés", "Réseau 2", (47.00, 7.41), 4, 400, 12, 0.49),
    ("Aire de la Plaine", "Réseau 3", (47.40, 7.60), 1, 350, 8, 0.61),
    ("Aire des Vignes", "Réseau 1", (47.90, 7.55), 1, 150, 4, None),
    ("Zone du Port", "Réseau 4", (48.10, 7.54), 9, 300, 4, 0.39),
    ("Aire du Château", "Réseau 2", (48.40, 7.50), 1, 400, 16, 0.59),
    ("Aire du Plateau", "Réseau 3", (49.10, 6.30), 1, 350, 8, 0.52),
    ("Parc du Lac", "Réseau 4", (47.21, 6.01), 3, 300, 6, 0.62),
    ("Aire de l’Ouest", "Réseau 1", (48.20, 6.41), 1, 300, 8, 0.58),
    ("Aire de la Rivière", "Réseau 1", (49.60, 6.10), 1, 300, 6, 0.57),
]
DETOURS = {site[2]: site[3] * 60 for site in SITES}


def fill(store: Store) -> None:
    sites = [
        Site(f"demo-{i}", name, network, *position, [Group(power, points, None, price)])
        for i, (name, network, position, _, power, points, price) in enumerate(SITES)
    ]
    store.replace_sites("demo", sites, {})


def routes() -> list[Route]:
    found = []
    for name, points, hours in (("A35", EAST, 5.6), ("A31", WEST, 5.9)):
        line, seconds = RouteLine(points), hours * 3600
        found.append(Route(line, seconds, [(0.0, 0.0), (line.length_m, seconds)], line.points[-1], name))
    return found


async def seconds_via(start: Point, stop: Point | None, end: Point, stopover: bool = False) -> float:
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
