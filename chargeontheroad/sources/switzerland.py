"""Swiss chargers: recharge-my-car.ch, Swiss Federal Office of Energy (non-commercial use, source named).

Same OCPI tariffs as the French ones, in francs. Not every operator is connected to it yet.
Format: https://github.com/SFOE/ichtankestrom_Documentation
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import datetime

import httpx

from .france import MIN_POWER_KW, Group, Site, merge_sites, network_name, place_name

BASE_URL = "https://api.emobility-prod.prometheon.bfe.admin.ch/ocpi/"
RATES_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
RATE_ID = "euros-per-franc"  # kept next to the tariffs
MAX_PAGES = 60
PUBLIC_TARIFFS = {None, "", "AD_HOC_PAYMENT", "REGULAR"}  # the others need a subscription
CLOSED = {"REMOVED", "PLANNED"}
OPERATORS = {
    "EWZ": "EWZ", "IWB": "IWB", "360": "Energie 360", "GFS": "Gofast", "SUI": "Swisscharge",
    "AVI": "Avia Volt", "EVT": "Evtec", "MIG": "Migrol", "PAR": "Partino", "SHE": "Shell Recharge",
    "911": "Porsche", "PLN": "Plenitude", "LDL": "Lidl", "IOY": "Ionity", "FAS": "Fastned",
    "ELC": "Electra", "CPI": "Chargepoint", "POW": "PowerUp", "EVL": "Evlink", "AGR": "Agrola",
    "ECU": "eCarUp", "MOV": "Move", "TCS": "TCS",
}  # fmt: skip


def download(client: httpx.Client, now: datetime) -> tuple[list[Site], dict[str, dict]]:
    tariffs = parse_tariffs(pages(client, "tariffs?limit=1000"), now)
    sites = parse_locations(pages(client, "locations?limit=1000"), tariffs)
    if not sites:
        raise ValueError("the Swiss file has no fast charging site")
    rate = euros_per_franc(client)
    return sites, {**tariffs, **({RATE_ID: {"rate": rate}} if rate else {})}


def pages(client: httpx.Client, path: str) -> Iterator[dict]:
    url = BASE_URL + path
    for _ in range(MAX_PAGES):
        response = client.get(url)
        response.raise_for_status()
        rows = response.json().get("data") or []
        yield from (r for r in rows if isinstance(r, dict))
        following = response.links.get("next", {}).get("url", "")
        if not following.startswith(BASE_URL):
            return
        url = following


def parse_tariffs(rows: Iterable[dict], now: datetime) -> dict[str, dict]:
    moment = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        _key(r, r.get("id")): r
        for r in rows
        if r.get("type") in PUBLIC_TARIFFS
        and r.get("elements")
        and (r.get("start_date_time") or "") <= moment < (r.get("end_date_time") or "9999")
    }


def parse_locations(rows: Iterable[dict], tariffs: dict[str, dict]) -> list[Site]:
    sites = []
    for row in rows:
        place = row.get("coordinates") or {}
        lat, lng = _number(place.get("latitude")), _number(place.get("longitude"))
        # Chargers abroad are left to the source of their own country
        if row.get("publish") is False or not lat or not lng or row.get("country") not in ("CHE", "LIE"):
            continue
        groups: dict[tuple, Group] = {}
        for evse in row.get("evses") or []:
            if evse.get("status") in CLOSED:
                continue
            fast = [c for c in evse.get("connectors") or [] if c.get("standard") == "IEC_62196_T2_COMBO"]
            if not fast:
                continue
            best = max(fast, key=_power_kw)
            power = _power_kw(best)
            if power < MIN_POWER_KW:
                continue
            wanted = [_key(row, t) for t in best.get("tariff_ids") or []]
            known = [t for t in wanted if t in tariffs]
            known.sort(key=lambda t: tariffs[t].get("type") != "AD_HOC_PAYMENT")
            tariff_id = known[0] if known else None
            group = groups.setdefault((power, tariff_id), Group(power, 0, tariff_id))
            group.count += 1
            group.points.append(point_key(row, row.get("id"), evse.get("uid")))
        if not groups:
            continue
        operator = (row.get("operator") or {}).get("name")
        party = str(row.get("party_id") or "")
        name = str(row.get("name") or row.get("address") or "")
        network = OPERATORS.get(party) or network_name(operator, party, name)
        town = re.sub(r"^\d{4}\s+", "", str(row.get("city") or "")).strip()
        name = re.sub(r"^joya\s+", "", " ".join(name.split()), flags=re.IGNORECASE)  # an app, not a place
        label = place_name(name, network, town)
        sites.append(Site(_key(row, row.get("id")), label, network, lat, lng, list(groups.values()), town))
    return merge_sites(sites)


def euros_per_franc(client: httpx.Client) -> float | None:
    """Rate of the European Central Bank; without it, a plausible one is used."""
    try:
        response = client.get(RATES_URL)
        response.raise_for_status()
        found = re.search(r"currency=['\"]CHF['\"]\s+rate=['\"]([\d.]+)", response.text)
        rate = 1 / float(found[1]) if found else None
    except (httpx.HTTPError, ValueError, ZeroDivisionError):
        return None
    return round(rate, 4) if rate and 0.5 < rate < 2 else None


def coverage(sites: list[Site]) -> dict[str, int]:
    totals: Counter = Counter()
    for site in sites:
        totals[site.network] += sum(g.count for g in site.groups)
    return dict(totals.most_common())


def point_key(row: dict, location_id: object, uid: object) -> str:
    return f"{_key(row, location_id)}:{uid}"


def _key(row: dict, identifier: object) -> str:
    return f"{row.get('country_code')}:{row.get('party_id')}:{identifier}"


def _power_kw(connector: dict) -> float:
    watts = _number(connector.get("max_electric_power"))
    if not watts:
        watts = (_number(connector.get("max_voltage")) or 0) * (_number(connector.get("max_amperage")) or 0)
    return round(watts / 1000)


def _number(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
