"""What there is to do next to a charger, from OpenStreetMap (ODbL): asked when a trip is shown.

Kept in memory only: a list of the places looked up would say where the trips go."""

from __future__ import annotations

import asyncio
import logging
import time

import httpx

from ..geo import Point, distance_m
from .france import Site
from .service_areas import OVERPASS_URL

log = logging.getLogger(__name__)

RADIUS_M = 300
KEEP_S = 7 * 24 * 3600
BATCH = 40
MAX_NAMES = 6
# our kind -> OpenStreetMap key and values
KINDS = {
    "food": ("amenity", ("restaurant", "fast_food", "food_court")),
    "cafe": ("amenity", ("cafe",)),
    "bakery": ("shop", ("bakery",)),
    "toilets": ("amenity", ("toilets",)),
    "shop": ("shop", ("supermarket", "convenience", "mall", "kiosk")),
    "playground": ("leisure", ("playground",)),
    "hotel": ("tourism", ("hotel", "motel")),
}


class Amenities:
    def __init__(self, client: httpx.AsyncClient, user_agent: str):
        self._client = client
        self._headers = {"User-Agent": user_agent}
        self._known: dict[str, tuple[float, dict[str, list[str]]]] = {}
        self._lock = asyncio.Lock()  # the public server allows few requests at once

    async def around(self, sites: list[Site]) -> dict[str, dict[str, list[str]]]:
        """For each site: kinds found nearby, with the names known. A site not answered is left out."""
        async with self._lock:
            now = time.monotonic()
            self._known = {k: v for k, v in self._known.items() if v[0] > now}
            missing = [s for s in sites if s.id not in self._known]
            for i in range(0, len(missing), BATCH):
                batch = missing[i : i + BATCH]
                try:
                    response = await self._client.post(
                        OVERPASS_URL, data={"data": query(batch)}, headers=self._headers, timeout=40
                    )
                    response.raise_for_status()
                    found = parse(response.json(), batch)
                except (httpx.HTTPError, ValueError) as error:
                    log.warning("amenities not read: %s", type(error).__name__)
                    break
                self._known |= {site_id: (now + KEEP_S, kinds) for site_id, kinds in found.items()}
        return {s.id: self._known[s.id][1] for s in sites if s.id in self._known}


def query(sites: list[Site]) -> str:
    filters = [f'["{key}"~"^({"|".join(values)})$"]' for key, values in _by_key().items()]
    parts = [f"nwr(around:{RADIUS_M},{s.lat:.5f},{s.lng:.5f}){f};" for s in sites for f in filters]
    return f"[out:json][timeout:30];({''.join(parts)});out tags center;"


def parse(payload: dict, sites: list[Site]) -> dict[str, dict[str, list[str]]]:
    if payload.get("remark"):  # Overpass answers 200 with a partial list when it runs out of time
        raise ValueError("incomplete answer")
    found: dict[str, dict[str, list[str]]] = {s.id: {} for s in sites}
    for element in payload.get("elements") or []:
        tags, where = element.get("tags") or {}, element.get("center") or element
        kind = next((k for k, (key, values) in KINDS.items() if tags.get(key) in values), None)
        if kind is None or "lat" not in where or "lon" not in where:
            continue
        if tags.get("access") in ("private", "no"):
            continue
        place: Point = (where["lat"], where["lon"])
        name = str(tags.get("brand") or tags.get("name") or "").strip()[:40]
        for site in sites:
            # an outline is found by its edge, and measured here from its centre
            if distance_m(place, (site.lat, site.lng)) <= RADIUS_M + 60:
                names = found[site.id].setdefault(kind, [])
                if name and name not in names and len(names) < MAX_NAMES:
                    names.append(name)
    return found


def _by_key() -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for key, values in KINDS.values():
        result.setdefault(key, []).extend(values)
    return result
