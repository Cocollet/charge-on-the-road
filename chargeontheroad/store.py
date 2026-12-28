"""SQLite file: sites, tariffs, service areas and request counters. No position, no destination."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .sources.france import Group, Site
from .sources.service_areas import Box

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (
    source TEXT, id TEXT, name TEXT, network TEXT, lat REAL, lng REAL, groups TEXT,
    town TEXT DEFAULT '', PRIMARY KEY (source, id));
CREATE INDEX IF NOT EXISTS sites_position ON sites (lat, lng);
CREATE TABLE IF NOT EXISTS tariffs (source TEXT, id TEXT, tariff TEXT, PRIMARY KEY (source, id));
CREATE TABLE IF NOT EXISTS service_areas (south REAL, west REAL, north REAL, east REAL);
CREATE TABLE IF NOT EXISTS amenities (site TEXT PRIMARY KEY, kinds TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS updates (source TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS usage (month TEXT, kind TEXT, count INTEGER, PRIMARY KEY (month, kind));
"""


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._usage_lock = threading.Lock()
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            if "town" not in {row["name"] for row in db.execute("PRAGMA table_info(sites)")}:
                db.execute("ALTER TABLE sites ADD COLUMN town TEXT DEFAULT ''")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def replace_sites(self, source: str, sites: Iterable[Site], tariffs: dict[str, dict]) -> None:
        """In one transaction: a failed update leaves yesterday's data in place."""
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM sites WHERE source = ?", (source,))
            db.execute("DELETE FROM tariffs WHERE source = ?", (source,))
            db.executemany(
                "INSERT INTO sites VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    (
                        *(source, s.id, s.name, s.network, s.lat, s.lng),
                        *(json.dumps([asdict(g) for g in s.groups]), s.town),
                    )
                    for s in sites
                ),
            )
            db.executemany(
                "INSERT INTO tariffs VALUES (?, ?, ?)",
                ((source, k, json.dumps(v)) for k, v in tariffs.items()),
            )
            self._touch(db, source)

    def replace_service_areas(self, boxes: list[Box]) -> None:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM service_areas")
            db.executemany("INSERT INTO service_areas VALUES (?, ?, ?, ?)", boxes)
            self._touch(db, "service_areas")

    def sites_in(self, south: float, west: float, north: float, east: float) -> list[tuple[str, Site]]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM sites WHERE lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?",
                (south, north, west, east),
            ).fetchall()
        return [(r["source"], _site(r)) for r in rows]

    def sites(self, ids: Iterable[str]) -> list[tuple[str, Site]]:
        with closing(self._connect()) as db:
            rows = [db.execute("SELECT * FROM sites WHERE id = ?", (i,)).fetchone() for i in ids]
        return [(r["source"], _site(r)) for r in rows if r]

    def tariff(self, source: str, tariff_id: str) -> dict | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT tariff FROM tariffs WHERE source = ? AND id = ?", (source, tariff_id)
            ).fetchone()
        return json.loads(row["tariff"]) if row else None

    def amenities(self, ids: Iterable[str]) -> dict[str, dict[str, list[str]]]:
        """What there is around these sites, for those where it has been read."""
        with closing(self._connect()) as db:
            rows = [db.execute("SELECT * FROM amenities WHERE site = ?", (i,)).fetchone() for i in ids]
        return {r["site"]: json.loads(r["kinds"]) for r in rows if r}

    def keep_amenities(self, found: dict[str, dict[str, list[str]]]) -> None:
        now = datetime.now(UTC).isoformat()
        with closing(self._connect()) as db, db:
            db.executemany(
                "INSERT OR REPLACE INTO amenities VALUES (?, ?, ?)",
                ((site, json.dumps(kinds, ensure_ascii=False), now) for site, kinds in found.items()),
            )

    def without_amenities(self, count: int, keep: timedelta) -> list[Site]:
        """The next sites to read: never read first, the most powerful before the others, then the oldest."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT sites.* FROM sites LEFT JOIN amenities ON site = id WHERE at IS NULL OR at < ?"
                " GROUP BY id ORDER BY at IS NOT NULL, at,"
                " (SELECT MAX(json_extract(value, '$.power_kw')) FROM json_each(groups)) DESC, id LIMIT ?",
                ((datetime.now(UTC) - keep).isoformat(), count),
            ).fetchall()
        return [_site(r) for r in rows]

    def on_service_area(self, lat: float, lng: float) -> bool:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT 1 FROM service_areas"
                " WHERE ? BETWEEN south AND north AND ? BETWEEN west AND east LIMIT 1",
                (lat, lng),
            ).fetchone()
        return row is not None

    def updated_at(self, source: str) -> datetime | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT at FROM updates WHERE source = ?", (source,)).fetchone()
        return datetime.fromisoformat(row["at"]) if row else None

    def count_request(self, kind: str, ceiling: int) -> bool:
        """Count one paid-API request; False once this month's ceiling is reached."""
        month = datetime.now(UTC).strftime("%Y-%m")
        with self._usage_lock, closing(self._connect()) as db, db:
            row = db.execute("SELECT count FROM usage WHERE month = ? AND kind = ?", (month, kind)).fetchone()
            count = row["count"] if row else 0
            if count >= ceiling:
                return False
            db.execute("INSERT OR REPLACE INTO usage VALUES (?, ?, ?)", (month, kind, count + 1))
            return True

    def touch(self, source: str) -> None:
        with closing(self._connect()) as db, db:
            self._touch(db, source)

    @staticmethod
    def _touch(db: sqlite3.Connection, source: str) -> None:
        db.execute("INSERT OR REPLACE INTO updates VALUES (?, ?)", (source, datetime.now(UTC).isoformat()))


def _site(row: sqlite3.Row) -> Site:
    groups = [Group(**g) for g in json.loads(row["groups"])]
    return Site(row["id"], row["name"], row["network"], row["lat"], row["lng"], groups, row["town"] or "")
