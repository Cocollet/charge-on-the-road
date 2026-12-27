"""Battery level read from the car maker. Škoda first; other makers plug in the same way."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import httpx

log = logging.getLogger(__name__)

SKODA_URL = "https://public.api.connect.skoda-auto.cz/api/v1/vehicles/"
# 20 requests an hour per car, shared with every other app of the owner: 6 are enough here
MIN_INTERVAL_S = 590


@dataclass(frozen=True)
class Battery:
    percent: int
    measured_at: datetime | None  # when the car sent it, if the maker says so


class Vehicle(Protocol):
    name: str | None

    async def battery(self) -> Battery | None: ...


class Skoda:
    def __init__(self, client: httpx.AsyncClient, key: str, vin: str):
        self._client = client
        self._key = key
        self._vin = vin
        self.name: str | None = None
        self._last: Battery | None = None
        self._next_request = 0.0

    async def battery(self) -> Battery | None:
        """Last known level; asks Škoda at most every ten minutes, whatever the number of screens."""
        if time.monotonic() < self._next_request:
            return self._last
        self._next_request = time.monotonic() + MIN_INTERVAL_S
        try:
            response = await self._client.get(
                SKODA_URL + self._vin, params={"include": "charging"}, headers={"X-API-Key": self._key}
            )
            if response.status_code == 429:
                self._next_request = time.monotonic() + max(MIN_INTERVAL_S, _retry_after(response))
            response.raise_for_status()
            payload = response.json()
            self._last = parse_skoda(payload) or self._last
            self.name = parse_name(payload) or self.name
        except (httpx.HTTPError, ValueError) as error:
            # the URL holds the VIN: only the kind of error is logged
            status = getattr(getattr(error, "response", None), "status_code", "")
            log.warning("battery not read: %s %s", type(error).__name__, status)
        return self._last


def parse_skoda(payload: dict) -> Battery | None:
    charging = (payload.get("vehicle") or {}).get("charging") or {}
    percent = ((charging.get("status") or {}).get("battery") or {}).get("stateOfChargeInPercent")
    if not isinstance(percent, int | float) or not 0 <= percent <= 100:
        return None
    try:
        measured_at = datetime.fromisoformat(charging["carCapturedTimestamp"])
    except (KeyError, TypeError, ValueError):
        measured_at = None
    return Battery(round(percent), measured_at if measured_at and measured_at.tzinfo else None)


def parse_name(payload: dict) -> str | None:
    """Name the owner gave to the car, else its model."""
    name = (payload.get("vehicle") or {}).get("name")
    return name.strip()[:40] or None if isinstance(name, str) else None


def _retry_after(response: httpx.Response) -> float:
    try:
        return float(response.headers.get("Retry-After", ""))
    except ValueError:
        return 0.0
