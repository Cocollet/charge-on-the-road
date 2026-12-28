"""Nightly refresh of the open data, inside the service: nothing to schedule on the machine."""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta

import httpx

from . import theme
from .config import Settings
from .sources import france, surroundings, switzerland
from .store import Store

log = logging.getLogger(__name__)

RETRY = timedelta(hours=1)
READING = 5  # raise it when the files are read differently: the data is then read again at the next start
AGENT = "charge-on-the-road (+https://github.com/Cocollet/charge-on-the-road)"


class Updater:
    def __init__(self, settings: Settings, store: Store):
        self._settings = settings
        self._store = store
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="updates", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def run_once(self) -> bool:
        """Refresh what is too old. True when everything is up to date."""
        now = datetime.now(UTC)
        jobs = [
            ("france", timedelta(hours=20), self._france),
            ("switzerland", timedelta(hours=20), self._switzerland),
            ("surroundings", timedelta(hours=20), self._surroundings),  # last: for the sites just read
        ]
        done = True
        for name, max_age, job in jobs:
            updated, reading = self._store.updated_at(name), f"{name}, reading {READING}"
            if updated and now - updated < max_age and self._store.updated_at(reading):
                continue
            if self._try(name, job):
                self._store.touch(reading)
            else:
                done = False
        if self._settings.theme_url:
            done = self._try("theme", self._theme) and done
        return done

    def _loop(self) -> None:
        while not self._stop.is_set():
            wait = _until_next_night() if self.run_once() else RETRY
            self._stop.wait(wait.total_seconds())

    def _try(self, name: str, job) -> bool:
        try:
            with httpx.Client(
                timeout=httpx.Timeout(300, connect=20), follow_redirects=True, headers={"User-Agent": AGENT}
            ) as client:
                job(client)
        except (httpx.HTTPError, ValueError) as error:
            log.error(
                "update failed, keeping the previous data: %s (%s: %s)", name, type(error).__name__, error
            )
            return False
        except Exception:  # noqa: BLE001 - one source failing must not stop the others
            log.exception("update failed, keeping the previous data: %s", name)
            return False
        log.info("updated: %s", name)
        return True

    def _france(self, client: httpx.Client) -> None:
        sites, tariffs = france.download(client, datetime.now(UTC))
        self._store.replace_sites("france", sites, tariffs)
        totals = france.coverage(sites)
        points, priced = (sum(c[k] for c in totals.values()) for k in ("points", "priced"))
        log.info("france: %d sites, %d of %d points with a price", len(sites), priced, points)
        missing = sorted(totals.items(), key=lambda item: item[1]["priced"] - item[1]["points"])[:5]
        log.info(
            "france, most points without a price: %s", {n: c["points"] - c["priced"] for n, c in missing}
        )

    def _switzerland(self, client: httpx.Client) -> None:
        sites, tariffs = switzerland.download(client, datetime.now(UTC))
        self._store.replace_sites("switzerland", sites, tariffs)
        groups = [g for s in sites for g in s.groups]
        priced = sum(g.count for g in groups if g.tariff_id)
        points = sum(g.count for g in groups)
        rate = tariffs.get(switzerland.RATE_ID)
        log.info("switzerland: %d sites, %d of %d points with a tariff", len(sites), priced, points)
        log.info("switzerland, points per network: %s, rate: %s", switzerland.coverage(sites), rate)

    def _surroundings(self, client: httpx.Client) -> None:
        places = surroundings.read(surroundings.download(client))
        found, areas = surroundings.around(places, self._store.all_sites())
        if not areas:
            raise ValueError("no motorway area in the file")
        self._store.replace_surroundings(found, areas)
        log.info(
            "surroundings: %d chargers of %d, %d areas",
            sum(map(bool, found.values())),
            len(found),
            len(areas),
        )

    def _theme(self, client: httpx.Client) -> None:
        theme.download(client, self._settings.theme_url, self._settings.data_dir / "theme")


def _until_next_night() -> timedelta:
    """The files are published around 03:00 UTC."""
    now = datetime.now(UTC)
    target = now.replace(hour=4, minute=30, second=0, microsecond=0)
    return (target if target > now else target + timedelta(days=1)) - now
