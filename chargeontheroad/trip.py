"""From a route to the list of chargers worth showing on it."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .geo import Point, bearing, distance_m
from .google import Google, GoogleError, Route
from .sources.france import Site
from .store import Store
from .tariffs import Price, price_at

CORRIDOR_M = 2500  # further from the route, a stop costs more than a few minutes
APPROACH_M = 5000  # the detour is measured between 5 km before and 5 km after the charger
CACHE_SECONDS = 6 * 3600
PARALLEL_REQUESTS = 20
MAX_NEW_DETOURS = 150  # per calculation, nearest first; the rest comes with the next one
AREA_NAME = re.compile(r"\baire\s+(d[eu']|des|sur|autoroute)|\bairede", re.IGNORECASE)
PARIS = ZoneInfo("Europe/Paris")


@dataclass
class Stop:
    id: str
    name: str
    network: str
    lat: float
    lng: float
    along_m: float
    seconds: float
    detour_seconds: float
    power_kw: float
    points: int
    on_service_area: bool
    price: Price | None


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


async def find_stops(
    route: Route,
    store: Store,
    google: Google,
    cache: DetourCache,
    now: datetime,
    min_power_kw: float,
    max_detour_min: float,
) -> tuple[list[Stop], int]:
    """Stops in the order they are met, and how many were left out because of their detour."""
    candidates = near_route(route, store, min_power_kw)
    detours = await _detours(route, candidates, google, cache)
    stops, hidden = [], 0
    for source, site, along_m in candidates:
        detour = detours.get(site.id)
        if detour is None:
            continue
        if detour > max_detour_min * 60:
            hidden += 1
            continue
        seconds = route.seconds_at(along_m) + detour / 2
        groups = [g for g in site.groups if g.power_kw >= min_power_kw]
        stops.append(
            Stop(
                id=site.id,
                name=site.name,
                network=site.network,
                lat=site.lat,
                lng=site.lng,
                along_m=along_m,
                seconds=seconds,
                detour_seconds=detour,
                power_kw=max(g.power_kw for g in groups),
                points=sum(g.count for g in groups),
                on_service_area=store.on_service_area(site.lat, site.lng)
                or bool(AREA_NAME.search(site.name)),
                price=site_price(store, source, site, min_power_kw, now + timedelta(seconds=seconds)),
            )
        )
    return sorted(stops, key=lambda s: s.along_m), hidden


def near_route(route: Route, store: Store, min_power_kw: float) -> list[tuple[str, Site, float]]:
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
            found.append((source, site, place.along_m))
    return sorted(found, key=lambda c: c[2])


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


async def _detours(
    route: Route, candidates: list[tuple[str, Site, float]], google: Google, cache: DetourCache
) -> dict[str, float]:
    """Extra driving time for each site. A charger on the other side of the motorway shows by itself:
    reaching it means going on to the next exit and back."""
    result: dict[str, float] = {}
    slots = asyncio.Semaphore(PARALLEL_REQUESTS)
    errors: list[GoogleError] = []

    async def measure(site: Site, along_m: float, key: tuple) -> None:
        start_m, end_m = max(0.0, along_m - APPROACH_M), min(route.line.length_m, along_m + APPROACH_M)
        start, end, stop = route.line.at(start_m), route.line.at(end_m), (site.lat, site.lng)
        async with slots:
            if errors:
                return
            try:
                via, direct = await asyncio.gather(
                    google.seconds_via(start, stop, end), _direct(google, cache, start, end, key[1:])
                )
            except GoogleError as error:
                errors.append(error)
                return
        if via is not None and direct is not None:
            result[site.id] = max(0.0, via - direct)
            cache.put(key, result[site.id])

    tasks = []
    for _, site, along_m in candidates:
        key = (site.id, *_direction(route, along_m))
        known = cache.get(key)
        if known is not None:
            result[site.id] = known
        elif len(tasks) < MAX_NEW_DETOURS:
            tasks.append(measure(site, along_m, key))
    await asyncio.gather(*tasks)
    if errors and not result:
        raise errors[0]
    return result


async def _direct(
    google: Google, cache: DetourCache, start: Point, end: Point, direction: tuple
) -> float | None:
    """The same stretch without the stop, measured the same way so that both times compare."""
    key = ("direct", round(start[0], 3), round(start[1], 3), round(end[0], 3), round(end[1], 3), *direction)
    known = cache.get(key)
    if known is not None:
        return known
    if distance_m(start, end) < 50:
        return 0.0
    seconds = await google.seconds_via(start, None, end)
    if seconds is not None:
        cache.put(key, seconds)
    return seconds


def _direction(route: Route, along_m: float) -> tuple[int]:
    """Eighth of the compass the route follows there: the way back has other detours."""
    heading = bearing(route.line.at(along_m - 500), route.line.at(along_m + 500))
    return (round(heading / 45) % 8,)
