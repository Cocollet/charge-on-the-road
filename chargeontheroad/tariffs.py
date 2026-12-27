"""Price per kWh of an OCPI tariff at a given local time, VAT included.

OCPI rule: for each dimension, the first element of the tariff whose restrictions are met applies.
What cannot be known before plugging in (power, energy, duration, battery level) is read as the worst
case: the highest price that may apply, down to the first element without such a condition.
A price shown may therefore be too high, never flattering.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

DAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")
CLOCK_KEYS = {"start_time", "end_time", "day_of_week", "start_date", "end_date"}
CURRENCIES = ("EUR", "CHF")
DEFAULT_VAT = {"EUR": 20.0, "CHF": 8.1}  # France and Switzerland; a tariff may state its own rate
MAX_PLAUSIBLE = 1.5  # per kWh: above, a typing error such as cents written as euros

_NUMBER = r"(\d+(?:[.,]\d+)?)"
_PER_KWH = r"\s*(?:ttc\s*)?(?:/|par|le)\s*kwh"
_EUROS = re.compile(_NUMBER + r"\s*(?:€|eur(?:os?)?)" + _PER_KWH, re.IGNORECASE)
_CENTS = re.compile(_NUMBER + r"\s*(?:cts?|centimes?|c€)" + _PER_KWH, re.IGNORECASE)


@dataclass(frozen=True)
class Fee:
    """What comes on top of the energy. `amount` is per hour, except for a flat fee.

    flat: once. time: while plugged in. parking: once the charge is over. busy: only when the site is
    crowded, above a battery level."""

    kind: str
    amount: float
    from_minute: int = 0
    to_minute: int | None = None
    from_percent: int | None = None


@dataclass(frozen=True)
class Price:
    per_kwh: float
    fees: tuple[Fee, ...] = ()
    currency: str = "EUR"


def price_at(tariff: dict, when: datetime) -> Price | None:
    """The price at this local time, or None when the tariff gives no usable price per kWh."""
    currency = tariff.get("currency") or "EUR"
    if currency not in CURRENCIES:
        return None
    vat = None if tariff.get("tax_included") == "YES" else DEFAULT_VAT[currency]
    active = [
        element
        for element in tariff.get("elements") or []
        if isinstance(element, dict) and _applies(element.get("restrictions") or {}, when)
    ]
    energy: list[float] = []
    for element in active:
        amount = _amount(element, "ENERGY", vat)
        if amount is None:
            continue
        energy.append(amount)
        if not _depends_on_session(element):
            break
    if not energy or max(energy) > MAX_PLAUSIBLE:
        return None
    return Price(round(max(energy), 3), _fees(active, vat), currency)


def schedule(tariff: dict, start: datetime, hours: int = 36) -> list[tuple[datetime, Price | None]]:
    """The price from this local time on: one entry each time it changes."""
    clocks = {0}
    for element in tariff.get("elements") or []:
        restrictions = (element.get("restrictions") or {}) if isinstance(element, dict) else {}
        clocks |= {_minutes(restrictions.get(k)) or 0 for k in ("start_time", "end_time")}
    midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    moments = [start] + sorted(
        moment
        for day in range(hours // 24 + 2)
        for clock in clocks
        if start < (moment := midnight + timedelta(days=day, minutes=clock)) <= start + timedelta(hours=hours)
    )
    result: list[tuple[datetime, Price | None]] = []
    for moment in moments:
        price = price_at(tariff, moment)
        if not result or result[-1][1] != price:
            result.append((moment, price))
    return result


def price_in_text(text: str | None) -> float | None:
    """Highest price per kWh written in a free text field, only when its unit is spelled out."""
    prices = [_number(v) for v in _EUROS.findall(text or "")] + [
        _number(v) / 100 for v in _CENTS.findall(text or "")
    ]
    plausible = [p for p in prices if 0 < p <= MAX_PLAUSIBLE]
    return round(max(plausible), 3) if plausible else None


def _fees(active: list[dict], vat: float | None) -> tuple[Fee, ...]:
    found: list[Fee] = []
    for element in active:
        restrictions = element.get("restrictions") or {}
        first = int((_float(restrictions.get("min_duration")) or 0) // 60)
        last = _float(restrictions.get("max_duration"))
        until = int(last // 60) if last else None
        for name, kind in (("FLAT", "flat"), ("TIME", "time"), ("PARKING_TIME", "parking")):
            amount = _amount(element, name, vat)
            if amount:
                span = (0, None) if kind == "flat" else (first, until)
                found.append(Fee(kind, round(amount, 2), *span))
        amount = _amount(element, "CONGESTION_TIME", vat)
        if amount:
            level = _float(restrictions.get("min_vehicle_soc"))
            found.append(Fee("busy", round(amount, 2), 0, None, int(level) if level else None))
    return tuple(dict.fromkeys(found))


def _applies(restrictions: dict, when: datetime) -> bool:
    if restrictions.get("reservation"):
        return False
    days = restrictions.get("day_of_week")
    if days and DAYS[when.weekday()] not in days:
        return False
    today = when.date().isoformat()
    if (restrictions.get("start_date") or today) > today or (restrictions.get("end_date") or "9999") <= today:
        return False
    start, end = _minutes(restrictions.get("start_time")), _minutes(restrictions.get("end_time"))
    if start is None and end is None or start == end:
        return True
    now = when.hour * 60 + when.minute
    start, end = start or 0, 24 * 60 if end is None else end
    return start <= now < end if start < end else now >= start or now < end


def _depends_on_session(element: dict) -> bool:
    restrictions = element.get("restrictions") or {}
    return any(value is not None for key, value in restrictions.items() if key not in CLOCK_KEYS)


def _amount(element: dict, kind: str, default_vat: float | None) -> float | None:
    """Highest amount of this kind, VAT added unless `default_vat` is None (already included)."""
    amounts = []
    for component in element.get("price_components") or []:
        if not isinstance(component, dict) or component.get("type") != kind:
            continue
        price = _float(component.get("price"))
        if price is None or price < 0:
            continue
        vat = component.get("vat")
        rate = float(vat) if isinstance(vat, int | float) and vat >= 0 else default_vat
        amounts.append(price if default_vat is None else price * (1 + rate / 100))
    return max(amounts) if amounts else None


def _float(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _minutes(clock: str | None) -> int | None:
    match = re.match(r"^(\d{1,2}):(\d{2})", clock or "")
    return int(match[1]) * 60 + int(match[2]) if match else None


def _number(value: str) -> float:
    return float(value.replace(",", "."))
