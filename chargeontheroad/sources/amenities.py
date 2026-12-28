"""What there is to do next to each charger, from OpenStreetMap (ODbL)."""

from __future__ import annotations

import logging
import threading
from datetime import timedelta

import httpx

from ..geo import Point, distance_m
from ..store import Store
from .france import Site

log = logging.getLogger(__name__)

RADIUS_M = 300
KEEP = timedelta(days=45)
BATCH = 40
PAUSE_S = 20  # a public server: slowly, all the chargers take a few hours, once
LONGEST_S = 6 * 3600
IDLE_S = 3600
SERVER_URL = "https://overpass.private.coffee/api/interpreter"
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


class Surroundings:
    """Reads them for every charger known, a few at a time, in its own thread. The screens only get what is
    stored: they never wait for this server, which never learns where a trip goes."""

    def __init__(self, store: Store, user_agent: str):
        self._store = store
        self._headers = {"User-Agent": user_agent}
        self._failures = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="surroundings", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        with httpx.Client(headers=self._headers, timeout=60) as client:
            wait = PAUSE_S
            while not self._stop.wait(wait):
                try:
                    wait = self.step(client)
                except Exception:  # noqa: BLE001 - tomorrow is another day, the thread goes on
                    log.exception("amenities not read")
                    wait = IDLE_S

    def step(self, client: httpx.Client) -> float:
        """Reads the next few chargers; the seconds to wait before the following ones."""
        batch = self._store.without_amenities(BATCH, KEEP)
        if not batch:
            return IDLE_S
        try:
            response = client.post(SERVER_URL, data={"data": query(batch)})
            response.raise_for_status()
            found = parse(response.json(), batch)
        except (httpx.HTTPError, ValueError) as error:
            self._failures += 1
            wait = min(PAUSE_S * 2 ** (self._failures + 2), LONGEST_S)  # less and less often
            log.warning("amenities not read: %s, again in %d min", type(error).__name__, wait // 60)
            return wait
        self._failures = 0
        self._store.keep_amenities(found)
        return PAUSE_S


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
