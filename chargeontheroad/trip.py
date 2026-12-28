"""From a route to the list of chargers worth showing on it."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from .cities import name_routes
from .geo import Point, bearing, distance_m
from .google import Google, GoogleError, Route
from .osrm import Osrm, Way
from .sources.france import Group, Site
from .sources.switzerland import RATE_ID
from .store import Store
from .tariffs import Price, schedule

CORRIDOR_M = 2500  # further from the route, a stop costs more than a few minutes
SEGMENT_M = 5000  # detours are measured between fixed points of the route, shared by neighbouring chargers
MARGIN_M = 3000  # least distance between those points and the charger
CACHE_SECONDS = 6 * 3600
PARALLEL_REQUESTS = 20
MAX_NEW_DETOURS = 60  # per request
SUSPECT_S = 240  # more than that is asked a second time
AREA_NAME = re.compile(r"\baire\s+(d[eu']|des|sur|autoroute)|\bairede", re.IGNORECASE)
PARIS = ZoneInfo("Europe/Paris")
KEPT_TRIPS = 20
EUROS_PER_FRANC = 1.07  # when the rate of the day is not known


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
    estimate_seconds: float
    measured: bool
    power_kw: float
    points: int
    on_service_area: bool
    prices: list[tuple[datetime, Price | None]]  # from the departure on, one line per change
    town: str = ""
    euros: float = 1.0  # what one unit of the currency of the price is worth


@dataclass
class Planned:
    """A trip being looked at: its routes, and the chargers along each of them."""

    routes: list[Route]
    candidates: list[list[Candidate]]
    min_power_kw: float
    start: datetime
    names: list[str]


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


def prepare(routes: list[Route], store: Store, min_power_kw: float, start: datetime) -> Planned:
    found = [near_route(r, store, min_power_kw) for r in routes]
    return Planned(routes, found, min_power_kw, start, name_routes([r.line for r in routes]))


def stops(planned: Planned, index: int, store: Store, cache: DetourCache) -> list[Stop]:
    """Every charger along the route, in the order they are met, whatever its detour: the phone filters."""
    route, found = planned.routes[index], []
    book = PriceBook(store, planned)
    for c in planned.candidates[index]:
        measured = cache.get((c.site.id, *_direction(route, c.along_m)))
        detour = c.estimate_s if measured is None else measured
        groups = [g for g in c.site.groups if g.power_kw >= planned.min_power_kw]
        found.append(
            Stop(
                id=c.site.id,
                name=c.site.name,
                network=c.site.network,
                lat=c.site.lat,
                lng=c.site.lng,
                along_m=c.along_m,
                detour_seconds=detour,
                estimate_seconds=c.estimate_s,
                measured=measured is not None,
                power_kw=max(g.power_kw for g in groups),
                points=sum(g.count for g in groups),
                on_service_area=c.on_service_area,
                prices=book.of(c.source, c.site),
                town=c.site.town,
                euros=book.franc if c.source == "switzerland" else 1.0,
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


class PriceBook:
    """Prices of the sites of one trip: many share the same tariff, read once."""

    def __init__(self, store: Store, planned: Planned):
        self._store = store
        self._start = planned.start.astimezone(PARIS)
        self._hours = 24 + int(max(r.seconds for r in planned.routes) // 3600)
        self._min_power_kw = planned.min_power_kw
        self._schedules: dict[tuple, list[tuple[datetime, Price | None]]] = {}
        self.franc = (store.tariff("switzerland", RATE_ID) or {}).get("rate") or EUROS_PER_FRANC

    def of(self, source: str, site: Site) -> list[tuple[datetime, Price | None]]:
        """At any time, the price of most of the points powerful enough; the dearer one if as many."""
        groups = [g for g in site.groups if g.power_kw >= self._min_power_kw]
        lines = [(self._schedule(source, g), g.count) for g in groups]
        result: list[tuple[datetime, Price | None]] = []
        for moment in sorted({m for line, _ in lines for m, _ in line}):
            counts: dict[Price, int] = {}
            for line, points in lines:
                price = next((p for m, p in reversed(line) if m <= moment), None)
                if price is not None:
                    counts[price] = counts.get(price, 0) + points
            best = max(counts, key=lambda p: (counts[p], p.per_kwh)) if counts else None
            if not result or result[-1][1] != best:
                result.append((moment, best))
        return result

    def _schedule(self, source: str, group: Group) -> list[tuple[datetime, Price | None]]:
        if group.tariff_id is None:
            price = Price(group.text_price) if group.text_price is not None else None
            return [(self._start, price)]
        key = (source, group.tariff_id)
        if key not in self._schedules:
            tariff = self._store.tariff(source, group.tariff_id)
            found = schedule(tariff, self._start, self._hours) if tariff else [(self._start, None)]
            self._schedules[key] = found
        return self._schedules[key]


async def measure_detours(
    planned: Planned, index: int, ids: list[str], google: Google, cache: DetourCache, osrm: Osrm | None = None
) -> str | None:
    """Extra driving time for these chargers, kept in the cache; the reason if Google stopped answering.
    One on the other side of the motorway shows by itself: reaching it means going on to the next exit
    and back. A long one is asked a second time elsewhere: Google may lose minutes on the inner roads of a
    motorway area."""
    route = planned.routes[index]
    slots = asyncio.Semaphore(PARALLEL_REQUESTS)
    directs: dict[tuple, asyncio.Task] = {}
    errors: list[GoogleError] = []
    long: list[tuple[tuple, float, Way]] = []

    async def ask(start: Point, stop: Point | None, end: Point) -> float | None:
        async with slots:
            if errors:
                return None
            try:
                return await google.seconds_via(start, stop, end)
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
        ends_m = first * SEGMENT_M, min(route.line.length_m, (first + 3) * SEGMENT_M)
        start, end = (route.line.at(m) for m in ends_m)
        if distance_m(start, end) < 50:
            return
        shared = ("direct", *(round(v, 3) for v in (*start, *end)), *key[1:])
        if shared not in directs:
            directs[shared] = asyncio.create_task(direct(start, end, shared))
        stop = (c.site.lat, c.site.lng)
        via, without = await asyncio.gather(ask(start, stop, end), directs[shared])
        if via is None or without is None:
            return
        detour = max(0.0, via - without)
        cache.put(key, detour)
        if (
            detour > SUSPECT_S and ends_m[0] > 0 and ends_m[1] < route.line.length_m
        ):  # never the ends of the trip
            headings = [_heading(route, m, 100) for m in ends_m]
            long.append((key, detour, Way(start, headings[0], stop, end, headings[1])))

    tasks = []
    wanted = set(ids)
    for c in planned.candidates[index]:
        key = (c.site.id, *_direction(route, c.along_m))
        if c.site.id in wanted and cache.get(key) is None and len(tasks) < MAX_NEW_DETOURS:
            tasks.append(measure(c, key))
    await asyncio.gather(*tasks)
    if osrm and long:
        for (key, detour, _), other in zip(long, await osrm.detours([way for *_, way in long]), strict=True):
            if other is not None:
                cache.put(key, min(detour, other))
    return str(errors[0]) if errors else None


def _direction(route: Route, along_m: float) -> tuple[int]:
    """Eighth of the compass the route follows there: the way back has other detours."""
    return (round(_heading(route, along_m) / 45) % 8,)


def _heading(route: Route, along_m: float, reach_m: float = 500) -> int:
    return round(bearing(route.line.at(along_m - reach_m), route.line.at(along_m + reach_m))) % 360
