"""A second opinion on long detours, from OSRM on OpenStreetMap data (ODbL), the public server of FOSSGIS.

Its rules: one request a second at most, a name in the User-Agent, the source shown. One request answers
for many chargers. It gets points of the motorway and the chargers, never where the trip starts or ends."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

import httpx

from .geo import Point

log = logging.getLogger(__name__)

URL = "https://router.project-osrm.org/table/v1/driving/"
BATCH = 30  # 100 points at most in a request, three for each charger
PAUSE_S = 1.1
FAR_M = 150  # placed further than that, a point is on the wrong road
LEAST_S = 45  # less for leaving a motorway, stopping and coming back: placed on the motorway itself


@dataclass(frozen=True)
class Way:
    start: Point
    start_heading: int
    stop: Point
    end: Point
    end_heading: int


class Osrm:
    def __init__(self, client: httpx.AsyncClient, user_agent: str):
        self._client = client
        self._headers = {"User-Agent": user_agent}
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def detours(self, ways: list[Way]) -> list[float | None]:
        """Extra seconds for each stop; None when unknown."""
        found: list[float | None] = []
        for i in range(0, len(ways), BATCH):
            batch = ways[i : i + BATCH]
            async with self._lock:
                await asyncio.sleep(max(0.0, self._next - time.monotonic()))
                try:
                    response = await self._client.get(url(batch), headers=self._headers, timeout=10)
                    response.raise_for_status()
                    found += parse(response.json(), batch)
                except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as error:
                    log.warning("no second opinion: %s", type(error).__name__)
                    found += [None] * len(batch)
                self._next = time.monotonic() + PAUSE_S
        return found


def _points(ways: list[Way]) -> list[tuple[Point, int | None]]:
    """Each point once, with the direction of travel on the motorway."""
    points = [p for w in ways for p in ((w.start, w.start_heading), (w.stop, None), (w.end, w.end_heading))]
    return list(dict.fromkeys(points))


def url(ways: list[Way]) -> str:
    points = _points(ways)
    places = ";".join(f"{lng:.6f},{lat:.6f}" for (lat, lng), _ in points)
    bearings = ";".join("0,180" if heading is None else f"{heading},45" for _, heading in points)
    return f"{URL}{places}?annotations=duration&bearings={bearings}"


def parse(payload: dict, ways: list[Way]) -> list[float | None]:
    at = {point: i for i, point in enumerate(_points(ways))}
    seconds, far = payload["durations"], [place["distance"] > FAR_M for place in payload["sources"]]
    found: list[float | None] = []
    for way in ways:
        start, stop, end = (
            at[p] for p in ((way.start, way.start_heading), (way.stop, None), (way.end, way.end_heading))
        )
        there, back, direct = seconds[start][stop], seconds[stop][end], seconds[start][end]
        known = None not in (there, back, direct) and not (far[start] or far[stop] or far[end])
        extra = there + back - direct if known else 0
        found.append(extra if extra >= LEAST_S else None)
    return found
