"""The application with real French chargers between two cities, and a made-up outside world that can be slow,
refuse or say nothing. COTR_TEST_WORLD: well, no-surroundings, no-quota or slow."""

import asyncio
import hashlib
import json
import os
from pathlib import Path

import httpx

from chargeontheroad.app import create_app
from chargeontheroad.config import Settings
from chargeontheroad.sources.france import Group, Site
from chargeontheroad.store import Store

DATA = json.loads((Path(__file__).parent / "real_chargers.json").read_text())
KINDS = ["food", "cafe", "toilets", "shop"]


def number(text: str, below: int) -> int:
    """Always the same for the same text."""
    return int(hashlib.sha256(text.encode()).hexdigest()[:8], 16) % below


def encode(points) -> str:
    text, last = "", [0, 0]
    for point in points:
        for axis in (0, 1):
            value = round(point[axis] * 1e5)
            delta, last[axis] = value - last[axis], value
            delta = ~(delta << 1) if delta < 0 else delta << 1
            while delta >= 0x20:
                text += chr((0x20 | (delta & 0x1F)) + 63)
                delta >>= 5
            text += chr(delta + 63)
    return text


class World:
    def __init__(self, state: str):
        self.state, self.detours = state, 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if self.state == "slow":
            await asyncio.sleep(0.2 + number(str(request.content), 1500) / 1000)
        if host == "routes.googleapis.com":
            return self.google(json.loads(request.content))
        if host == "places.googleapis.com":
            names = [("lille", "Lille"), ("lyon", "Lyon")]
            found = [{"placeId": i, "structuredFormat": {"mainText": {"text": n}}} for i, n in names]
            return httpx.Response(200, json={"suggestions": [{"placePrediction": p} for p in found]})
        if host == "public.api.connect.skoda-auto.cz":
            battery = {"status": {"battery": {"stateOfChargeInPercent": 100}}}
            return httpx.Response(200, json={"vehicle": {"name": "Voiture", "charging": battery}})
        if host == "api.open-meteo.com":
            return httpx.Response(200, json={"current": {"temperature_2m": 9.0}})
        raise httpx.ConnectError("refused", request=request)

    def google(self, body: dict) -> httpx.Response:
        if body["routingPreference"] == "TRAFFIC_AWARE":
            routes = [
                {
                    "duration": f"{23000 + 900 * i}s",
                    "description": f"A{i}",
                    "polyline": {"encodedPolyline": encode(points)},
                    "legs": [{"steps": [{"distanceMeters": 1000, "staticDuration": "36s"}]}],
                }
                for i, points in enumerate(DATA["routes"])
            ]
            return httpx.Response(200, json={"routes": routes})
        self.detours += 1
        if self.state == "no-quota" and self.detours > 12:
            reason = {"error": {"details": [{"reason": "RATE_LIMIT_EXCEEDED"}]}}
            return httpx.Response(429, json=reason)
        extra = sum(40 + number(str(stop), 560) for stop in body["intermediates"])
        return httpx.Response(200, json={"routes": [{"duration": f"{500 + extra}s"}]})


def create():
    data = Path(os.environ["COTR_DATA_DIR"])
    sites = [
        Site(i, name, network, lat, lng, [Group(**g) for g in groups], town)
        for i, name, network, lat, lng, groups, town in DATA["sites"]
    ]
    store, state = Store(data / "chargers.sqlite"), os.environ["COTR_TEST_WORLD"]
    store.replace_sites("france", sites, DATA["tariffs"])
    if state != "no-surroundings":
        found = {s.id: {k: [] for k in KINDS if number(s.id + k, 3) == 0} for s in sites}
        store.replace_surroundings(found, [])
    settings = Settings(data_dir=data, google_key="k", maps_key="demo", skoda_key="k", skoda_vin="V")
    return create_app(settings, httpx.MockTransport(World(state)))
