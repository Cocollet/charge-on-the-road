import json
from datetime import UTC, datetime

import pytest

from chargeontheroad.sources.france import (
    Group,
    Site,
    coverage,
    drop_twins,
    merge_sites,
    network_name,
    parse_points,
    parse_tariffs,
    place_name,
    town_name,
)

NOW = datetime(2027, 1, 4, tzinfo=UTC)


def tariff_row(price, points, start="2026-12-01 00:00:00+00:00", end=""):
    raw = json.dumps(
        {"currency": "EUR", "elements": [{"price_components": [{"type": "ENERGY", "price": price}]}]}
    )
    return ",".join('"' + v.replace('"', '""') + '"' for v in (raw, start, end, json.dumps(points)))


def tariffs(*rows):
    return parse_tariffs("raw,start,end,id_pdc_itinerance\n" + "\n".join(rows), NOW)


def point(number, **changes):
    return {
        "id_pdc_itinerance": f"FRXXXE{number}",
        "id_station_itinerance": "FRXXXP1",
        "nom_station": "Aire  du Test",
        "nom_enseigne": "IONITY GMBH",
        "nom_operateur": "",
        "puissance_nominale": "350.0",
        "prise_type_combo_ccs": "true",
        "consolidated_latitude": "46.1",
        "consolidated_longitude": "5.2",
        "gratuit": "false",
        "tarification": "",
        **changes,
    }


def test_keeps_the_latest_tariff_in_force():
    found = tariffs(
        tariff_row(0.5, ["FRXXXE1"]),
        tariff_row(0.6, ["FRXXXE1"], start="2026-12-20 00:00:00+00:00"),
        tariff_row(0.7, ["FRXXXE1"], start="2027-02-01 00:00:00+00:00"),
        tariff_row(0.8, ["FRXXXE1"], start="2026-12-30 00:00:00+00:00", end="2027-01-01 00:00:00+00:00"),
    )

    kept = found.by_id[found.by_point["FRXXXE1"]]
    assert kept["elements"][0]["price_components"][0]["price"] == 0.6
    assert len(found.by_id) == 1


def test_a_changed_file_is_refused_rather_than_misread():
    with pytest.raises(ValueError, match="columns missing"):
        parse_tariffs("raw,start\n", NOW)


def test_groups_the_points_of_a_site():
    found = tariffs(tariff_row(0.5, ["FRXXXE1", "FRXXXE2"]))
    rows = [point(1), point(2), point(3, tarification="0,59 €/kWh"), point(4, puissance_nominale="22")]
    [site] = parse_points(rows, found)

    assert (site.name, site.network) == ("Aire du Test", "Ionity")
    assert [(g.count, g.tariff_id is not None, g.text_price) for g in site.groups] == [
        (2, True, None),
        (1, False, 0.59),
    ]
    assert coverage([site])["Ionity"] == {"points": 3, "priced": 3}


@pytest.mark.parametrize(
    "changes",
    [
        {"prise_type_combo_ccs": "false"},
        {"puissance_nominale": ""},
        {"consolidated_latitude": ""},
        {"consolidated_latitude": "0", "consolidated_longitude": "0"},
    ],
)
def test_leaves_out_what_cannot_be_used(changes):
    assert parse_points([point(1, **changes)], tariffs()) == []


def test_merges_neighbouring_stations_of_the_same_network_only():
    def site(identifier, network, lat):
        return Site(identifier, identifier, network, lat, 5.0, [Group(300, 2)])

    merged = merge_sites(
        [
            site("a", "Electra", 46.0),
            site("b", "Electra", 46.001),
            site("c", "Fastned", 46.0),
            site("d", "Electra", 46.1),
        ]
    )

    assert [(s.id, s.groups[0].count) for s in merged] == [("a", 4), ("c", 2), ("d", 2)]


@pytest.mark.parametrize(
    ("brand", "operator", "name"),
    [
        ("Electra Lyon - Est", "", "Electra"),
        ("Power Dot France", "", "Powerdot"),
        ("1221", "Izivia", "Izivia"),
        ("Mon réseau", "", "Mon réseau"),
        ("", "", "Réseau inconnu"),
    ],
)
def test_network_names(brand, operator, name):
    assert network_name(brand, operator) == name


def test_a_brand_that_is_the_name_of_the_station_gives_way_to_the_operator():
    assert network_name("Le Village", "Réseau Local", "Le Village") == "Réseau Local"
    assert network_name("AVIA", "Travaux SA", "AVIA VOLT - LE BOURG") == "Avia Volt"


@pytest.mark.parametrize(
    ("station", "network", "name"),
    [
        ("IONITY GmbH IONITY BRUMATH", "Ionity", "Brumath"),
        ("EVzen - Sainte-Croix, Ste Croix", "EVzen", "Sainte-Croix, Ste Croix"),
        ("RELAIS DU BOIS", "TotalEnergies", "Relais du Bois"),
        ("Electraville", "Electra", "Electraville"),
        ("Tesla", "Tesla", "Tesla"),
        ("Réseau/83989879-7b90", "Réseau", "Réseau"),
    ],
)
def test_place_names(station, network, name):
    assert place_name(station, network) == name


@pytest.mark.parametrize(
    ("station", "network", "address", "name"),
    [
        ("Fast - Le Snack - Exempleville", "Izivia", "Rue X 90100 Exempleville", "Le Snack, Exempleville"),
        (
            "SIED70 - LE BOURG - Rue du Chêne",
            "Citeos",
            "Rue du Chêne 70400 LE BOURG",
            "Rue du Chêne, Le Bourg",
        ),
        ("Le Bourg, France", "Tesla", "1 Rue X, 25300 Le Bourg", "Le Bourg"),
        ("LFR1866EVCP03", "Lidl", "2 rue Y 25300 Le Bourg", "Le Bourg"),
        (
            "Garage du Test, DC 360 kW N° 1",
            "eCarUp",
            "Rue X 90100 Exempleville",
            "Garage du Test, Exempleville",
        ),
        ("Eni Station, Rue X 88, 1920 Exempleville, Svizzera", "Plenitude", "", "Eni Station, Rue X 88"),
        ("Aire du Test", "Ionity", "A1", "Aire du Test"),
    ],
)
def test_place_names_with_the_town(station, network, address, name):
    assert place_name(station, network, town_name(address)) == name


def test_the_same_chargers_declared_twice_are_shown_once():
    def site(identifier, network, price, name="Casino Exempleville", lat=46.0):
        return Site(identifier, name, network, lat, 5.0, [Group(300, 6, None, price)])

    twins = [site("a", "Allego", 0.6), site("b", "GreenToWheel", None), site("c", "Tesla", 0.4, "Tesla")]
    assert [s.id for s in drop_twins(twins)] == ["a", "c"]
    assert [s.id for s in drop_twins([twins[1], twins[0]])] == ["a"]
    assert len(drop_twins([twins[0], site("d", "Lidl", 0.5, lat=46.01)])) == 2
