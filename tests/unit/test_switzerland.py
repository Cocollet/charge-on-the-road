import asyncio
from datetime import UTC, datetime, timedelta

import httpx

from chargeontheroad.sources import availability, switzerland
from chargeontheroad.sources.france import Group, Site

NOW = datetime(2027, 1, 4, tzinfo=UTC)
CCS = "IEC_62196_T2_COMBO"


def evse(uid, watts=300000, standard=CCS, **changes):
    connector = {"standard": standard, "max_electric_power": watts, "tariff_ids": ["SUB", "DAY"]}
    return {"uid": uid, "status": "AVAILABLE", "connectors": [connector], **changes}


def location(**changes):
    return {
        "country_code": "CH",
        "party_id": "GFS",
        "id": "1",
        "publish": True,
        "name": "Raststätte Exempel",
        "city": "Exempelwil",
        "country": "CHE",
        "coordinates": {"latitude": "46.9", "longitude": "7.4"},
        "evses": [
            evse("a"),
            evse("b"),
            evse("slow", 22000),
            evse("gone", status="REMOVED"),
            evse("t2", standard="X"),
        ],
        **changes,
    }


def tariff(identifier, kind, **changes):
    elements = [{"price_components": [{"type": "ENERGY", "price": 0.6}]}]
    return {"country_code": "CH", "party_id": "GFS", "id": identifier, "type": kind, "currency": "CHF"} | {
        "elements": elements,
        **changes,
    }


def test_reads_the_fast_chargers_and_their_public_tariff():
    rows = [
        tariff("SUB", "PROFILE_GREEN"),
        tariff("DAY", "AD_HOC_PAYMENT"),
        tariff("OLD", "REGULAR", end_date_time="2026-12-01T00:00:00Z"),
    ]
    tariffs = switzerland.parse_tariffs(rows, NOW)
    [site] = switzerland.parse_locations([location(), location(id="2", country="FRA")], tariffs)

    assert list(tariffs) == ["CH:GFS:DAY"]
    assert (site.network, site.name, site.town) == ("Gofast", "Raststätte Exempel, Exempelwil", "Exempelwil")
    assert site.groups == [Group(300, 2, "CH:GFS:DAY", None, ["CH:GFS:1:a", "CH:GFS:1:b"])]


def test_follows_the_pages_but_never_to_another_address():
    asked = []

    def answer(request):
        asked.append(str(request.url))
        following = "locations?offset=1" if len(asked) == 1 else "https://example.org/x"
        link = f'<{httpx.URL(switzerland.BASE_URL).join(following)}>; rel="next"'
        return httpx.Response(200, json={"data": [{"id": len(asked)}]}, headers={"Link": link})

    client = httpx.Client(transport=httpx.MockTransport(answer))
    assert [r["id"] for r in switzerland.pages(client, "locations")] == [1, 2] and len(asked) == 2


def test_reads_the_rate_of_the_franc():
    def client(text):
        return httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=text)))

    assert switzerland.euros_per_franc(client("<Cube currency='CHF' rate='0.9300'/>")) == 1.0753
    assert switzerland.euros_per_franc(client("maintenance")) is None


HEADER = "id_pdc_itinerance,etat_pdc,occupation_pdc,horodatage\n"


def test_counts_the_free_points_of_a_site():
    at = "2027-01-03T20:00:00+00:00"
    text = HEADER + f"A,en_service,libre,{at}\nB,en_service,occupe,{at}\nC,hors_service,inconnu,{at}\n"
    states = availability.parse_france(text + f"D,en_service,inconnu,{at}\nE,en_service,libre,{at}\n")
    site = Site(
        "s", "S", "N", 46, 5, [Group(300, 4, None, None, ["A", "B", "C", "D"]), Group(60, 1, points=["E"])]
    )

    found = availability.count(site, states, 150, NOW)
    assert {k: found[k] for k in ("free", "busy", "down", "unknown")} == {
        "free": 1,
        "busy": 1,
        "down": 1,
        "unknown": 1,
    }
    # An operator that stopped reporting says nothing rather than something old
    assert availability.count(site, states, 150, NOW + timedelta(days=5)) is None


def test_the_availability_is_read_once_in_five_minutes_and_a_failure_keeps_the_last_one():
    now = datetime.now(UTC).isoformat()
    answers = [HEADER + f"A,en_service,libre,{now}\n", None]

    def answer(_):
        text = answers.pop(0)
        return httpx.Response(200, text=text) if text else httpx.Response(500)

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        reader = availability.Availability(client, "test")
        site = ("france", Site("s", "S", "N", 46, 5, [Group(300, 1, points=["A"])]))
        first = await reader.of([site], 150)
        second = await reader.of([site], 150)
        assert len(answers) == 1
        reader._feeds["france"]._next = 0
        return first, second, await reader.of([site], 150)

    first, second, third = asyncio.run(run())
    assert first["s"]["free"] == 1 and first == second == third and not answers


def test_swiss_states_are_updated_with_what_changed():
    now = datetime.now(UTC).isoformat()
    row = {"country_code": "CH", "party_id": "GFS", "location_id": "1", "last_updated": now}
    pages = [
        [{**row, "evse_uid": "a", "status": "AVAILABLE"}, {**row, "evse_uid": "b", "status": "OUTOFORDER"}],
        [{**row, "evse_uid": "a", "status": "CHARGING"}],
    ]
    answer = httpx.MockTransport(lambda _: httpx.Response(200, json={"data": pages.pop(0)}))

    async def run():
        reader = availability.Availability(httpx.AsyncClient(transport=answer), "test")
        site = (
            "switzerland",
            Site("s", "S", "N", 46, 5, [Group(300, 2, points=["CH:GFS:1:a", "CH:GFS:1:b"])]),
        )
        await reader.of([site], 150)
        reader._feeds["switzerland"]._next = 0
        return (await reader.of([site], 150))["s"]

    found = asyncio.run(run())
    assert (found["free"], found["busy"], found["down"]) == (0, 1, 1)
