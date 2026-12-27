"""Price per kWh of an OCPI tariff at a given local time, VAT included.

OCPI rule: for each dimension, the first element of the tariff whose restrictions are met applies.
What cannot be known before plugging in (power, energy, duration, battery level) is read as the worst
case: the highest price that may apply, down to the first element without such a condition.
A price shown may therefore be too high, never flattering.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

DAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")
CLOCK_KEYS = {"start_time", "end_time", "day_of_week", "start_date", "end_date"}
DEFAULT_VAT = 20.0  # France; a tariff may state its own rate
MAX_PLAUSIBLE = 1.5  # EUR/kWh: above, a typing error such as cents written as euros

_NUMBER = r"(\d+(?:[.,]\d+)?)"
_PER_KWH = r"\s*(?:ttc\s*)?(?:/|par|le)\s*kwh"
_EUROS = re.compile(_NUMBER + r"\s*(?:€|eur(?:os?)?)" + _PER_KWH, re.IGNORECASE)
_CENTS = re.compile(_NUMBER + r"\s*(?:cts?|centimes?|c€)" + _PER_KWH, re.IGNORECASE)


@dataclass(frozen=True)
class Price:
    per_kwh: float
    extra_fees: bool = False  # a session, time or parking fee may be added


def price_at(tariff: dict, when: datetime) -> Price | None:
    """The price at this local time, or None when the tariff gives no usable price per kWh."""
    if tariff.get("currency") not in (None, "EUR"):
        return None
    included = tariff.get("tax_included") == "YES"
    active = [
        element
        for element in tariff.get("elements") or []
        if isinstance(element, dict) and _applies(element.get("restrictions") or {}, when)
    ]
    energy: list[float] = []
    for element in active:
        amount = _amount(element, "ENERGY", included)
        if amount is None:
            continue
        energy.append(amount)
        if not _depends_on_session(element):
            break
    if not energy or max(energy) > MAX_PLAUSIBLE:
        return None
    fees = any(
        (_amount(e, kind, included) or 0) > 0 for e in active for kind in ("FLAT", "TIME", "PARKING_TIME")
    )
    return Price(round(max(energy), 3), fees)


def price_in_text(text: str | None) -> float | None:
    """Highest price per kWh written in a free text field, only when its unit is spelled out."""
    prices = [_number(v) for v in _EUROS.findall(text or "")] + [
        _number(v) / 100 for v in _CENTS.findall(text or "")
    ]
    plausible = [p for p in prices if 0 < p <= MAX_PLAUSIBLE]
    return round(max(plausible), 3) if plausible else None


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


def _amount(element: dict, kind: str, included: bool) -> float | None:
    amounts = []
    for component in element.get("price_components") or []:
        if not isinstance(component, dict) or component.get("type") != kind:
            continue
        try:
            price = float(component.get("price"))
        except (TypeError, ValueError):
            continue
        vat = component.get("vat")
        rate = float(vat) if isinstance(vat, int | float) and vat >= 0 else DEFAULT_VAT
        if price >= 0:
            amounts.append(price if included else price * (1 + rate / 100))
    return max(amounts) if amounts else None


def _minutes(clock: str | None) -> int | None:
    match = re.match(r"^(\d{1,2}):(\d{2})", clock or "")
    return int(match[1]) * 60 + int(match[2]) if match else None


def _number(value: str) -> float:
    return float(value.replace(",", "."))
