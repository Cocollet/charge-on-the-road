"""French open data: every public charge point (IRVE) and the tariffs operators declare (QualiCharge).

Both files are published nightly under the Licence Ouverte. They share the id of the charge point.
Only CCS points of 50 kW and more are kept: the app is about stops on a long trip.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx

from ..geo import distance_m
from ..tariffs import price_in_text

log = logging.getLogger(__name__)

POINTS_URL = "https://proxy.transport.data.gouv.fr/resource/consolidation-transport-irve-statique"
TARIFFS_URL = "https://www.data.gouv.fr/api/1/datasets/r/95b787a1-3c50-4bad-a51c-fa90ccc6661c"
MIN_POWER_KW = 50
SAME_SITE_M = 300

NETWORKS = (
    "TotalEnergies", "Tesla", "Ionity", "Electra", "Fastned", "Freshmile", "Powerdot", "Engie Vianeo",
    "Izivia", "Allego", "Atlante", "Driveco", "bp pulse", "Avia Volt", "Carrefour", "Lidl", "Leclerc",
    "Shell Recharge", "Zunder", "Kallista", "Mobilize", "Bump", "Stations-e", "Chargepoint", "IECharge",
    "EVzen", "e-Vadea", "Milence", "Dream Energy", "Plenitude", "Sowatt", "Qovoltis", "Plug Inn", "R3",
    "Greenspot", "e-Totem", "Zetra", "Yusco",
)  # fmt: skip


@dataclass
class Group:
    """Charge points of one site with the same power and the same price information."""

    power_kw: float
    count: int = 0
    tariff_id: str | None = None
    text_price: float | None = None


@dataclass
class Site:
    id: str
    name: str
    network: str
    lat: float
    lng: float
    groups: list[Group] = field(default_factory=list)


@dataclass
class Tariffs:
    by_id: dict[str, dict]
    by_point: dict[str, str]  # charge point id -> tariff id


def download(client: httpx.Client, now: datetime) -> tuple[list[Site], dict[str, dict]]:
    response = client.get(TARIFFS_URL)
    response.raise_for_status()
    tariffs = parse_tariffs(response.content.decode("utf-8-sig"), now)
    if not tariffs.by_point:
        raise ValueError("the QualiCharge tariff file has no tariff in force")
    with client.stream("GET", POINTS_URL) as stream:
        stream.raise_for_status()
        sites = parse_points(_rows(stream.iter_lines()), tariffs)
    if not sites:
        raise ValueError("the IRVE file has no fast charging site")
    return sites, tariffs.by_id


def parse_tariffs(text: str, now: datetime) -> Tariffs:
    """Tariff in force for each charge point; the most recent start wins."""
    csv.field_size_limit(sys.maxsize)
    reader = csv.DictReader(io.StringIO(text))
    missing = {"raw", "start", "end", "id_pdc_itinerance"} - set(reader.fieldnames or [])
    if missing:
        raise ValueError(f"columns missing from the QualiCharge file: {sorted(missing)}")
    by_id: dict[str, dict] = {}
    best: dict[str, tuple[datetime, str]] = {}
    for number, row in enumerate(reader):
        start, end = _date(row["start"]), _date(row["end"])
        if start is None or start > now or (end is not None and end <= now):
            continue
        try:
            tariff, points = json.loads(row["raw"]), json.loads(row["id_pdc_itinerance"])
        except (TypeError, ValueError):
            continue
        if not isinstance(tariff, dict) or not isinstance(points, list):
            continue
        tariff_id = str(number)
        by_id[tariff_id] = tariff
        for point in points:
            key = str(point).strip()
            if key not in best or best[key][0] < start:
                best[key] = (start, tariff_id)
    used = {tariff_id for _, tariff_id in best.values()}
    return Tariffs({k: v for k, v in by_id.items() if k in used}, {k: v[1] for k, v in best.items()})


def parse_points(rows: Iterable[dict], tariffs: Tariffs) -> list[Site]:
    sites: dict[str, Site] = {}
    groups: dict[str, dict[tuple, Group]] = defaultdict(dict)
    for row in rows:
        point_id = (row.get("id_pdc_itinerance") or "").strip()
        power = _float(row.get("puissance_nominale")) or 0
        lat, lng = _float(row.get("consolidated_latitude")), _float(row.get("consolidated_longitude"))
        if (
            not point_id
            or power < MIN_POWER_KW
            or lat is None
            or lng is None
            or not _true(row.get("prise_type_combo_ccs"))
        ):
            continue
        if not (-90 <= lat <= 90 and -180 <= lng <= 180) or (lat == 0 and lng == 0):
            continue
        site_id = (row.get("id_station_itinerance") or "").strip() or point_id
        station = _clean(row.get("nom_station"))
        network = network_name(row.get("nom_enseigne"), row.get("nom_operateur"), station)
        sites.setdefault(site_id, Site(site_id, place_name(station, network), network, lat, lng))
        tariff_id = tariffs.by_point.get(point_id)
        text_price = None
        if tariff_id is None:
            text_price = 0.0 if _true(row.get("gratuit")) else price_in_text(row.get("tarification"))
        key = (power, tariff_id, text_price)
        groups[site_id].setdefault(key, Group(power, 0, tariff_id, text_price)).count += 1
    for site_id, site in sites.items():
        site.groups = list(groups[site_id].values())
    return merge_sites(list(sites.values()))


def merge_sites(sites: list[Site]) -> list[Site]:
    """One line per network and place: operators often declare one station per charger."""
    cells: dict[tuple, list[Site]] = defaultdict(list)
    merged: list[Site] = []
    for site in sites:
        row, column = round(site.lat / 0.01), round(site.lng / 0.01)
        near = (
            other
            for dr in (-1, 0, 1)
            for dc in (-1, 0, 1)
            for other in cells.get((site.network, row + dr, column + dc), ())
        )
        twin = next(
            (o for o in near if distance_m((o.lat, o.lng), (site.lat, site.lng)) <= SAME_SITE_M), None
        )
        if twin is None:
            cells[(site.network, row, column)].append(site)
            merged.append(site)
            continue
        for group in site.groups:
            same = next(
                (
                    g
                    for g in twin.groups
                    if (g.power_kw, g.tariff_id, g.text_price)
                    == (group.power_kw, group.tariff_id, group.text_price)
                ),
                None,
            )
            if same:
                same.count += group.count
            else:
                twin.groups.append(group)
    return merged


def network_name(brand: str | None, operator: str | None, station: str = "") -> str:
    """Operators write « Electra Lyon Est » or « IONITY GMBH »: keep the network alone. A few put the
    name of the station as the brand: the operator is then the better answer."""
    values = [v for v in (_clean(brand), _clean(operator)) if any(c.isalpha() for c in v)]
    for value in values:
        key = _key(value)
        words = {_key(w) for w in re.split(r"[\s,|/-]+", value)}
        for network in NETWORKS:
            known = _key(network)
            # A short name such as « R3 » must be a word of its own
            if known in words or (len(known) > 3 and key.startswith(known)):
                return network
    station_key = _key(station)
    for network in NETWORKS:
        if len(_key(network)) > 3 and station_key.startswith(_key(network)):
            return network
    if len(values) == 2 and _key(values[0]) == _key(station):
        values.reverse()
    return values[0].split("|")[0].strip() if values else "Réseau inconnu"


def place_name(station: str, network: str) -> str:
    """« IONITY GmbH IONITY BRUMATH » -> « Brumath »: the network is shown next to it."""
    name = station.split("/")[0] if re.search(r"/[0-9a-f-]{8,}$", station) else station
    lead = re.compile(
        rf"^(?:{re.escape(network)}|gmbh|sas|france|charging)(?![^\W_])[\s,:|–-]*", re.IGNORECASE
    )
    while (shorter := lead.sub("", name, count=1)) != name:
        name = shorter
    return re.sub(r"[^\W\d_]{4,}", lambda m: m[0].capitalize() if m[0].isupper() else m[0], name) or network


def coverage(sites: list[Site]) -> dict[str, Counter]:
    """Priced and total charge points by network, to know where prices are missing."""
    result: dict[str, Counter] = defaultdict(Counter)
    for site in sites:
        for group in site.groups:
            result[site.network]["points"] += group.count
            if group.tariff_id is not None or group.text_price is not None:
                result[site.network]["priced"] += group.count
    return dict(result)


def _rows(lines: Iterable[str]) -> Iterator[dict]:
    # iter_lines drops the line ends, which a quoted field spanning two lines needs
    return csv.DictReader(line + "\n" for line in lines)


def _date(value: str | None) -> datetime | None:
    try:
        parsed = datetime.fromisoformat((value or "").strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _clean(value: str | None) -> str:
    return " ".join((value or "").split())


def _key(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value)
    return "".join(c for c in plain.lower() if c.isalnum())


def _true(value: str | None) -> bool:
    return (value or "").strip().lower() in {"true", "1"}


def _float(value: str | None) -> float | None:
    try:
        return float((value or "").strip().replace(",", "."))
    except ValueError:
        return None
