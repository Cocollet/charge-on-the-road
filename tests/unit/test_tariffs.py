from datetime import datetime

import pytest

from chargeontheroad.tariffs import Fee, Price, price_at, price_in_text, schedule

MONDAY_NOON = datetime(2027, 1, 4, 12, 0)
MONDAY_NIGHT = datetime(2027, 1, 4, 23, 30)


def element(kind="ENERGY", price=0.5, vat=20, **restrictions):
    return {"price_components": [{"type": kind, "price": price, "vat": vat}], "restrictions": restrictions}


def tariff(*elements, **extra):
    return {"currency": "EUR", "elements": list(elements), **extra}


def test_adds_vat_unless_included():
    assert price_at(tariff(element()), MONDAY_NOON) == Price(0.6)
    assert price_at(tariff(element(), tax_included="YES"), MONDAY_NOON) == Price(0.5)


def test_first_element_in_force_wins_even_past_midnight():
    night = tariff(
        element(price=0.2, start_time="22:00", end_time="06:00"), element(price=0.5), tax_included="YES"
    )

    assert price_at(night, MONDAY_NIGHT).per_kwh == 0.2
    assert price_at(night, MONDAY_NOON).per_kwh == 0.5


def test_respects_the_day_of_the_week():
    weekend = tariff(element(price=0.1, day_of_week=["SUNDAY"]), element(price=0.4), tax_included="YES")

    assert price_at(weekend, MONDAY_NOON).per_kwh == 0.4
    assert price_at(weekend, datetime(2027, 1, 3, 12)).per_kwh == 0.1


def test_unknown_session_conditions_give_the_highest_possible_price():
    by_power = tariff(
        element(price=0.7, min_power=150),
        element(price=0.3, max_power=150),
        element(price=0.5),
        tax_included="YES",
    )

    assert price_at(by_power, MONDAY_NOON).per_kwh == 0.7


def test_flags_other_fees_and_ignores_free_ones():
    paid = tariff(
        element(),
        element("PARKING_TIME", 10, min_duration=2700),
        element("CONGESTION_TIME", 30, min_vehicle_soc=80, min_congestion_threshold=85),
        tax_included="YES",
    )
    free = tariff(element(), element("PARKING_TIME", 0), tax_included="YES")

    assert price_at(paid, MONDAY_NOON).fees == (Fee("parking", 10, 45), Fee("busy", 30, from_percent=80))
    assert price_at(free, MONDAY_NOON).fees == ()


def test_the_price_changes_with_the_hour():
    night = tariff(
        element(price=0.22, start_time="00:00", end_time="04:00"),
        element(price=0.59, start_time="10:00", end_time="20:00"),
        element(price=0.31),
        tax_included="YES",
    )
    found = schedule(night, MONDAY_NOON, 24)

    assert [(m.hour, p.per_kwh) for m, p in found] == [
        (12, 0.59),
        (20, 0.31),
        (0, 0.22),
        (4, 0.31),
        (10, 0.59),
    ]


def test_swiss_prices_stay_in_francs():
    elements = [{"price_components": [{"type": "ENERGY", "price": 0.5}]}]  # Swiss VAT when none is given
    price = price_at({"currency": "CHF", "elements": elements}, MONDAY_NOON)
    assert (price.per_kwh, price.currency) == (0.54, "CHF")


@pytest.mark.parametrize(
    "unusable",
    [
        tariff(element("TIME", 5)),
        tariff(element(price=45)),
        tariff(element(reservation="RESERVATION")),
        {**tariff(element()), "currency": "PLN"},
        {},
    ],
)
def test_never_invents_a_price(unusable):
    assert price_at(unusable, MONDAY_NOON) is None


@pytest.mark.parametrize(
    ("text", "price"),
    [
        ("0,49€/kWh", 0.49),
        ("59 cts / kWh", 0.59),
        ("0.30 € par kWh la nuit, 0.45 € par kWh le jour", 0.45),
        ("0.49", None),
        ("49 €/kWh", None),
        ("Payant", None),
        (None, None),
    ],
)
def test_reads_a_price_only_with_its_unit(text, price):
    assert price_in_text(text) == price
