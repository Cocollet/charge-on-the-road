"""From a route to the list of chargers worth showing on it."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .geo import Point, bearing, distance_m
from .google import Google, GoogleError, Route
from .sources.france import Site
from .store import Store
from .tariffs import Price, price_at

CORRIDOR_M = 2500  # further from the route, a stop costs more than a few minutes
SEGMENT_M = 5000  # detours are measured between fixed points of the route, shared by neighbouring chargers
MARGIN_M = 3000  # least distance between those points and the charger
CACHE_SECONDS = 6 * 3600
PARALLEL_REQUESTS = 20
MAX_NEW_DETOURS = 150  # per calculation, nearest first; the rest keeps its estimate
SUSPECT_S = 240  # a charger along the motorway should not cost more: measured a second time
BESIDE_M = 300
AREA_NAME = re.compile(r"\baire\s+(d[eu']|des|sur|autoroute)|\bairede", re.IGNORECASE)
PARIS = ZoneInfo("Europe/Paris")
KEPT_TRIPS = 20


@dataclass(frozen=True)
class Candidate:
    source: str
    site: Site
    along_m: float
    offset_m: float
    on_service_area: bool

    @property
    def estimate_s(self) -> float:
        """Before the detour is measured: slowing down, then there and back at town speed."""
        return 60.0 if self.on_service_area else 90 + 2 * self.offset_m / 11


@dataclass
class Stop:
    id: str
    name: str
    network: str
    lat: float
    lng: float
    along_m: float
    detour_seconds: float
    measured: bool
    power_kw: float
    points: int
    on_service_area: bool
    price: Price | None


@dataclass
class Planned:
    """A trip being looked at: its routes, and the chargers along each of them."""

    routes: list[Route]
    candidates: list[list[Candidate]]
    min_power_kw: float
    now: datetime


class DetourCache:
    """In memory only, for the trip in progress."""

    def __init__(self) -> None:
        self._values: dict[tuple, tuple[float, float]] = {}

    def get(self, key: tuple) -> float | None:
        found = self._values.get(key)
        return found[1] if found and found[0] > time.monotonic() else None

    def put(self, key: tuple, seconds: float) -> None:
        now = time.monotonic()
        if len(self._values) > 5000:
            self._values = {k: v for k, v in self._values.items() if v[0] > now}
        self._values[key] = (now + CACHE_SECONDS, seconds)


class Trips:
    """The last trips, in memory only: long enough to ask for the detours of another route."""

    def __init__(self) -> None:
        self._trips: dict[str, Planned] = {}

    def add(self, planned: Planned) -> str:
        while len(self._trips) >= KEPT_TRIPS:
            del self._trips[next(iter(self._trips))]
        trip_id = uuid.uuid4().hex
        self._trips[trip_id] = planned
        return trip_id

    def get(self, trip_id: str, index: int) -> Planned | None:
        planned = self._trips.get(trip_id)
        return planned if planned and 0 <= index < len(planned.routes) else None


def prepare(routes: list[Route], store: Store, min_power_kw: float, now: datetime) -> Planned:
    return Planned(routes, [near_route(r, store, min_power_kw) for r in routes], min_power_kw, now)


def stops(planned: Planned, index: int, store: Store, cache: DetourCache) -> list[Stop]:
    """Every charger along the route, in the order they are met, whatever its detour: the phone filters."""
    route, found = planned.routes[index], []
    for c in planned.candidates[index]:
        measured = cache.get((c.site.id, *_direction(route, c.along_m)))
        detour = c.estimate_s if measured is None else measured
        groups = [g for g in c.site.groups if g.power_kw >= planned.min_power_kw]
        arrival = planned.now + timedelta(seconds=route.seconds_at(c.along_m) + detour / 2)
        found.append(
            Stop(
                id=c.site.id,
                name=c.site.name,
                network=c.site.network,
                lat=c.site.lat,
                lng=c.site.lng,
                along_m=c.along_m,
                detour_seconds=detour,
                measured=measured is not None,
                power_kw=max(g.power_kw for g in groups),
                points=sum(g.count for g in groups),
                on_service_area=c.on_service_area,
                price=site_price(store, c.source, c.site, planned.min_power_kw, arrival),
            )
        )
    return found


def near_route(route: Route, store: Store, min_power_kw: float) -> list[Candidate]:
    lats, lngs = [p[0] for p in route.line.points], [p[1] for p in route.line.points]
    margin = 0.05
    found = []
    for source, site in store.sites_in(
        min(lats) - margin, min(lngs) - margin, max(lats) + margin, max(lngs) + margin
    ):
        if not any(g.power_kw >= min_power_kw for g in site.groups):
            continue
        place = route.line.project((site.lat, site.lng))
        if place and place.offset_m <= CORRIDOR_M:
            area = store.on_service_area(site.lat, site.lng) or bool(AREA_NAME.search(site.name))
            found.append(Candidate(source, site, place.along_m, place.offset_m, area))
    return sorted(found, key=lambda c: c.along_m)


def site_price(store: Store, source: str, site: Site, min_power_kw: float, arrival: datetime) -> Price | None:
    """Price of most of the points powerful enough; the dearer one when they are as many."""
    counts: dict[Price, int] = {}
    local = arrival.astimezone(PARIS)
    for group in site.groups:
        if group.power_kw < min_power_kw:
            continue
        price = None
        if group.tariff_id is not None:
            tariff = store.tariff(source, group.tariff_id)
            price = price_at(tariff, local) if tariff else None
        elif group.text_price is not None:
            price = Price(group.text_price)
        if price is not None:
            counts[price] = counts.get(price, 0) + group.count
    return max(counts, key=lambda p: (counts[p], p.per_kwh)) if counts else None


async def measure_detours(planned: Planned, index: int, google: Google, cache: DetourCache) -> None:
    """Extra driving time for each charger, kept in the cache. One on the other side of the motorway
    shows by itself: reaching it means going on to the next exit and back."""
    route = planned.routes[index]
    slots = asyncio.Semaphore(PARALLEL_REQUESTS)
    directs: dict[tuple, asyncio.Task] = {}
    errors: list[GoogleError] = []

    async def ask(start: Point, stop: Point | None, end: Point, stopover: bool = False) -> float | None:
        async with slots:
            if errors:
                return None
            try:
                return await google.seconds_via(start, stop, end, stopover)
            except GoogleError as error:
                errors.append(error)
                return None

    async def direct(start: Point, end: Point, key: tuple) -> float | None:
        known = cache.get(key)
        if known is not None:
            return known
        seconds = await ask(start, None, end)
        if seconds is not None:
            cache.put(key, seconds)
        return seconds

    async def measure(c: Candidate, key: tuple) -> None:
        first = max(0, int((c.along_m - MARGIN_M) // SEGMENT_M))
        start = route.line.at(first * SEGMENT_M)
        end = route.line.at(min(route.line.length_m, (first + 3) * SEGMENT_M))
        if distance_m(start, end) < 50:
            return
        shared = ("direct", *(round(v, 3) for v in (*start, *end)), *key[1:])
        if shared not in directs:
            directs[shared] = asyncio.create_task(direct(start, end, shared))
        stop = (c.site.lat, c.site.lng)
        via, without = await asyncio.gather(ask(start, stop, end), directs[shared])
        if via is None or without is None:
            return
        if via - without > SUSPECT_S and (c.on_service_area or c.offset_m <= BESIDE_M):
            # Google may have placed the charger on the opposite carriageway
            again = await ask(start, stop, end, stopover=True)
            via = min(via, again) if again is not None else via
        cache.put(key, max(0.0, via - without))

    tasks = []
    for c in planned.candidates[index]:
        key = (c.site.id, *_direction(route, c.along_m))
        if cache.get(key) is None and len(tasks) < MAX_NEW_DETOURS:
            tasks.append(measure(c, key))
    await asyncio.gather(*tasks)
    if errors and len(errors) >= len(tasks):
        raise errors[0]


def _direction(route: Route, along_m: float) -> tuple[int]:
    """Eighth of the compass the route follows there: the way back has other detours."""
    heading = bearing(route.line.at(along_m - 500), route.line.at(along_m + 500))
    return (round(heading / 45) % 8,)
