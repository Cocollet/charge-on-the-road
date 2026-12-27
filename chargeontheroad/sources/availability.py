"""Which charge points are free right now. In memory only, asked at most every five minutes, and only
while someone looks at a trip."""

from __future__ import annotations

import asyncio
import csv
import logging
import time
from datetime import UTC, datetime, timedelta

import httpx

from .france import Site
from .switzerland import BASE_URL, MAX_PAGES, point_key

log = logging.getLogger(__name__)

FRANCE_URL = "https://proxy.transport.data.gouv.fr/resource/consolidation-nationale-irve-dynamique"
FRESH_S = 300
RETRY_S = 60
TOO_OLD_S = 1800  # better no answer than one from half an hour ago
SILENT = timedelta(days=3)  # nothing moved at a site for so long: its operator no longer reports

SWISS_STATES = {
    "AVAILABLE": "free", "CHARGING": "busy", "BLOCKED": "busy", "RESERVED": "busy",
    "OUTOFORDER": "down", "INOPERATIVE": "down",
}  # fmt: skip

States = dict[str, tuple[str, float]]  # point -> free, busy or down, and when that last changed


class Availability:
    def __init__(self, client: httpx.AsyncClient, agent: str):
        self._client = client
        self._headers = {"User-Agent": agent}
        self._feeds = {"france": Feed(self._france), "switzerland": Feed(self._switzerland)}

    async def of(self, sites: list[tuple[str, Site]], min_power_kw: float) -> dict[str, dict]:
        feeds = {source for source, _ in sites} & set(self._feeds)
        await asyncio.gather(*(self._feeds[source].refresh() for source in feeds))
        answers = {}
        for source, site in sites:
            feed = self._feeds.get(source)
            if feed and feed.usable:
                found = count(site, feed.states, min_power_kw, feed.read_at)
                if found:
                    answers[site.id] = found
        return answers

    async def _france(self, _: States) -> States:
        response = await self._client.get(
            FRANCE_URL, headers=self._headers, timeout=60, follow_redirects=True
        )
        response.raise_for_status()
        # A second of work on 100,000 lines: the other requests go on meanwhile
        return await asyncio.to_thread(parse_france, response.text)

    async def _switzerland(self, before: States) -> States:
        """Everything the first time, then only what changed, with some overlap."""
        since = timedelta(minutes=30) if before else timedelta(days=7)
        states = dict(before)
        url = f"{BASE_URL}status?date_from={(datetime.now(UTC) - since):%Y-%m-%dT%H:%M:%SZ}&limit=5000"
        for _ in range(MAX_PAGES):
            response = await self._client.get(url, headers=self._headers, timeout=60)
            response.raise_for_status()
            for row in response.json().get("data") or []:
                key = point_key(row, row.get("location_id"), row.get("evse_uid"))
                state = SWISS_STATES.get(row.get("status"))
                if state:
                    states[key] = (state, _epoch(row.get("last_updated")))
                else:
                    states.pop(key, None)
            url = response.links.get("next", {}).get("url", "")
            if not url.startswith(BASE_URL):
                break
        return states


class Feed:
    def __init__(self, read):
        self._read = read
        self._lock = asyncio.Lock()
        self._next = 0.0
        self.states: States = {}
        self.read_at: datetime | None = None

    @property
    def usable(self) -> bool:
        return self.read_at is not None and (datetime.now(UTC) - self.read_at).total_seconds() < TOO_OLD_S

    async def refresh(self) -> None:
        async with self._lock:
            if time.monotonic() < self._next:
                return
            try:
                # After a long pause, a list of changes would miss some
                self.states = await self._read(self.states if self.usable else {})
            except (httpx.HTTPError, ValueError, csv.Error) as error:
                log.warning("availability not read: %s (%s)", self._read.__name__, type(error).__name__)
                self._next = time.monotonic() + RETRY_S
                return
            first = self.read_at is None
            self.read_at, self._next = datetime.now(UTC), time.monotonic() + FRESH_S
            if first:
                log.info("availability: %d points (%s)", len(self.states), self._read.__name__)


def parse_france(text: str) -> States:
    states: States = {}
    for row in csv.DictReader(text.splitlines()):
        if row.get("etat_pdc") == "hors_service":
            state = "down"
        elif row.get("occupation_pdc") == "libre":
            state = "free"
        elif row.get("occupation_pdc") in ("occupe", "reserve"):
            state = "busy"
        else:
            continue
        states[(row.get("id_pdc_itinerance") or "").strip()] = (state, _epoch(row.get("horodatage")))
    if not states:
        raise ValueError("no charge point in the availability file")
    return states


def count(site: Site, states: States, min_power_kw: float, read_at: datetime) -> dict | None:
    points = [p for g in site.groups if g.power_kw >= min_power_kw for p in g.points]
    known = [states[p] for p in points if p in states]
    if not known or max(at for _, at in known) < (read_at - SILENT).timestamp():
        return None
    totals = {state: sum(s == state for s, _ in known) for state in ("free", "busy", "down")}
    return {**totals, "unknown": len(points) - len(known), "at": read_at.isoformat()}


def _epoch(value: str | None) -> float:
    try:
        moment = datetime.fromisoformat(value or "")
    except ValueError:
        return 0.0
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()
