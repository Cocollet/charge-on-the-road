"""What there is next to each charger, and the motorway areas, from OpenStreetMap (ODbL).

One file with every place, made each week by .github/workflows/surroundings.yml: nobody else learns which
chargers, or which trips, are being looked at."""

from __future__ import annotations

import csv
import gzip
import io
import math
from collections import defaultdict
from collections.abc import Iterable, Iterator

import httpx

from .france import Site

URL = "https://github.com/Cocollet/charge-on-the-road/releases/download/data/surroundings.csv.gz"
RADIUS_M = 300
MAX_NAMES = 6
CELL = 0.01  # degrees: sites are looked up by squares of about a kilometre
MARGIN_DEGREES = 0.0012  # about 100 m: chargers may stand just outside the drawn outline of an area
NODE_DEGREES = 0.0035  # an area drawn as a single point

Box = tuple[float, float, float, float]  # south, west, north, east
Place = tuple[str, Box, str]  # kind, where, name


def download(client: httpx.Client) -> bytes:
    response = client.get(URL)
    response.raise_for_status()
    return response.content


def read(content: bytes) -> Iterator[Place]:
    with gzip.open(io.BytesIO(content), "rt", newline="") as file:
        for kind, south, west, north, east, name in csv.reader(file):
            yield kind, (float(south), float(west), float(north), float(east)), name


def around(places: Iterable[Place], sites: list[Site]) -> tuple[dict[str, dict[str, list[str]]], list[Box]]:
    """For each site: the kinds found nearby, with the names known. And the motorway areas."""
    squares: dict[tuple[int, int], list[Site]] = defaultdict(list)
    for site in sites:
        squares[_square(site.lat, site.lng)].append(site)
    found: dict[str, dict[str, list[str]]] = {s.id: {} for s in sites}
    areas: list[Box] = []
    for kind, box, name in places:
        if kind == "area":
            areas.append(_area(box))
            continue
        row, column = _square((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        for square in ((row + i, column + j) for i in (-1, 0, 1) for j in (-1, 0, 1)):
            for site in squares.get(square, ()):
                if _distance_m(site, box) <= RADIUS_M:
                    names = found[site.id].setdefault(kind, [])
                    if name and name not in names and len(names) < MAX_NAMES:
                        names.append(name)
    return found, areas


def _square(lat: float, lng: float) -> tuple[int, int]:
    return math.floor(lat / CELL), math.floor(lng / CELL)


def _distance_m(site: Site, box: Box) -> float:
    south, west, north, east = box
    up = max(south - site.lat, 0.0, site.lat - north) * 111_195
    across = max(west - site.lng, 0.0, site.lng - east) * 111_195 * math.cos(math.radians(site.lat))
    return math.hypot(up, across)


def _area(box: Box) -> Box:
    south, west, north, east = box
    m = NODE_DEGREES if south == north and west == east else MARGIN_DEGREES
    return south - m, west - m, north + m, east + m
