"""Names for routes: « Bâle, Strasbourg » says more than « A4 ». Cities from GeoNames (CC BY 4.0)."""

from __future__ import annotations

import csv
from functools import cache
from pathlib import Path

from .geo import Point, RouteLine

NEAR_M = 9000
ENDS_M = 20000  # the cities where the trip starts and ends are no help


@cache
def cities() -> list[tuple[str, Point, int]]:
    with (Path(__file__).parent / "data" / "cities.csv").open(encoding="utf-8", newline="") as file:
        return [
            (r["name"], (float(r["lat"]), float(r["lng"])), int(r["population"]))
            for r in csv.DictReader(file)
        ]


def name_routes(lines: list[RouteLine], most: int = 2) -> list[str]:
    """For each route, the main cities it alone goes by, in order; the main ones of all if it has none."""
    along: list[dict[str, tuple[float, int]]] = []
    for line in lines:
        lats, lngs = [p[0] for p in line.points], [p[1] for p in line.points]
        met = {}
        for name, place, population in cities():
            if not (
                min(lats) - 0.1 < place[0] < max(lats) + 0.1
                and min(lngs) - 0.15 < place[1] < max(lngs) + 0.15
            ):
                continue
            spot = line.project(place)
            if spot and spot.offset_m <= NEAR_M and ENDS_M < spot.along_m < line.length_m - ENDS_M:
                met[name] = (spot.along_m, population)
        along.append(met)
    names = []
    for i, met in enumerate(along):
        shared = {name for j, other in enumerate(along) if j != i for name in other}
        own = {name: v for name, v in met.items() if name not in shared} or met
        largest = sorted(own, key=lambda name: -own[name][1])[:most]
        names.append(", ".join(sorted(largest, key=lambda name: own[name][0])))
    return names
