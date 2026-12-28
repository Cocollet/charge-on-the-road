import asyncio
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from chargeontheroad import theme, vehicle, weather
from chargeontheroad.app import STATIC, create_app
from chargeontheroad.config import Settings
from chargeontheroad.sources import amenities
from chargeontheroad.sources.france import Group, Site
from chargeontheroad.sources.service_areas import parse
from chargeontheroad.store import Store

VIN = "TMBTEST0000000001"
ORIGIN = {"lat": 46.0, "lng": 5.0}


def encode(points):
    """Encoded polyline, the other way round from the application."""
    text, last = "", [0, 0]
    for point in points:
        for axis in (0, 1):
            value = round(point[axis] * 1e5)
            delta, last[axis] = value - last[axis], value
            delta = ~(delta << 1) if delta < 0 else delta << 1
            while delta >= 0x20:
                text += chr((0x20 | (delta & 0x1F)) + 63)
                delta >>= 5
            text += chr(delta + 63)
    return text


class Outside:
    """Plays Google, Škoda and the weather. The stop at longitude 5.004 is on the other carriageway."""

    def __init__(self):
        self.requests = []
        self.google_status = self.osrm_status = 200
        self.details = []

    def __call__(self, request):
        self.requests.append(request)
        host, body = request.url.host, json.loads(request.content or b"{}")
        if host == "routes.googleapis.com":
            if self.google_status != 200:
                return httpx.Response(
                    self.google_status, json={"error": {"message": "secret detail", "details": self.details}}
                )
            if body["routingPreference"] == "TRAFFIC_AWARE":
                step = {"distanceMeters": 111195, "staticDuration": "3600s"}
                route = {
                    "duration": "7600s",
                    "polyline": {"encodedPolyline": encode([(46.0, 5.0), (47.0, 5.0), (48.0, 5.0)])},
                    "legs": [{"steps": [step, step]}],
                }
                other = {**route, "duration": "9000s", "description": "A2"}
                return httpx.Response(200, json={"routes": [{**route, "description": "A1"}, other]})
            stops = body["intermediates"]
            lng = round(stops[0]["location"]["latLng"]["longitude"], 3) if stops else None
            # 5.002 is badly placed by Google, 5.004 really is on the other carriageway
            wrong_side = lng in (5.002, 5.004)
            return httpx.Response(
                200, json={"routes": [{"duration": f"{400 + 90 * len(stops) + 1500 * bool(wrong_side)}s"}]}
            )
        if host == "public.api.connect.skoda-auto.cz":
            charging = {
                "status": {"battery": {"stateOfChargeInPercent": 71}},
                "carCapturedTimestamp": "2027-01-04T10:00:00Z",
            }
            return httpx.Response(
                200, json={"vehicle": {"vin": VIN, "name": "Test car", "charging": charging}}
            )
        if host == "api.open-meteo.com":
            return httpx.Response(
                200, json={"current": {"temperature_2m": 20.0}, "hourly": {"temperature_2m": [20.0]}}
            )
        if host == "router.project-osrm.org":
            if self.osrm_status != 200:
                return httpx.Response(self.osrm_status)
            points = [tuple(map(float, p.split(","))) for p in request.url.path.split("/")[-1].split(";")]
            cost = {5.002: 45, 5.004: 700}  # on the way there, and again on the way back
            seconds = [
                [abs(a[1] - b[1]) * 4000 + cost.get(a[0], 0) + cost.get(b[0], 0) for b in points]
                for a in points
            ]
            return httpx.Response(
                200, json={"durations": seconds, "sources": [{"distance": 5}] * len(points)}
            )
        if host == "proxy.transport.data.gouv.fr":
            return httpx.Response(503)
        raise AssertionError(f"unexpected request to {host}")

    def count(self, host):
        return sum(r.url.host == host for r in self.requests)


@pytest.fixture
def outside():
    return Outside()


@pytest.fixture
def client(tmp_path, outside):
    settings = Settings(data_dir=tmp_path, google_key="test-key", skoda_key="car-key", skoda_vin=VIN)
    with TestClient(create_app(settings, httpx.MockTransport(outside))) as test_client:
        price = {
            "currency": "EUR",
            "tax_included": "YES",
            "elements": [{"price_components": [{"type": "ENERGY", "price": 0.49}]}],
        }
        Store(tmp_path / "chargers.sqlite").replace_sites(
            "france",
            [
                Site("late", "Aire de Loin", "Ionity", 47.5, 5.001, [Group(350, 6, "1")]),
                Site(
                    "early",
                    "Zone Près",
                    "Electra",
                    46.4,
                    5.002,
                    [Group(300, 4, None, 0.55), Group(50, 9, None, 0.2)],
                ),
                Site("wrong-side", "Aire d'en face", "Fastned", 46.6, 5.004, [Group(300, 4)]),
                Site("slow", "Parking", "Lidl", 46.5, 5.0, [Group(60, 2)]),
                Site("home", "Départ", "Lidl", 46.03, 5.002, [Group(60, 2)]),
                Site("far", "Ailleurs", "Tesla", 46.5, 5.3, [Group(250, 8)]),
            ],
            {"1": price},
        )
        yield test_client


def plan(client, **changes):
    return client.post("/api/trip", json={"origin": ORIGIN, "destination": {"placeId": "abc"}, **changes})


def measured(client, *ids, index=0):
    trip = plan(client).json()
    ids = ids or [s["id"] for s in trip["routes"][index]["stops"]]
    return client.post(f"/api/trip/{trip['id']}/{index}", json={"ids": ids}).json()


def test_shows_the_routes_and_their_chargers_at_once(client, outside):
    answer = plan(client).json()

    assert [(r["name"], r["seconds"]) for r in answer["routes"]] == [("A1", 7600), ("A2", 9000)]
    assert [s["id"] for s in answer["routes"][0]["stops"]] == ["early", "wrong-side", "late"]
    assert not any(s["measured"] for s in answer["routes"][0]["stops"])
    assert outside.count("routes.googleapis.com") == 1
    assert answer["destination"] == {"lat": 48.0, "lng": 5.0}
    assert answer["consumption"] == 23


def test_measures_the_detours_of_one_route(client):
    early, _, late = plan(client).json()["routes"][0]["stops"]
    assert ([p["price"] for p in early["prices"]], early["powerKw"], early["points"]) == ([0.55], 300, 4)
    assert ([p["price"] for p in late["prices"]], late["onServiceArea"], late["estimateSeconds"]) == (
        [0.49],
        True,
        60,
    )
    assert early["alongM"] == pytest.approx(44478, abs=50)

    assert measured(client) == {"detours": {"early": 90, "wrong-side": 1400, "late": 90}, "problem": None}


def test_a_long_detour_gets_a_second_opinion(client, outside):
    detours = measured(client)["detours"]
    assert (round(detours["early"]), round(detours["wrong-side"])) == (90, 1400)

    [request] = [r for r in outside.requests if r.url.host == "router.project-osrm.org"]  # one for both
    assert request.headers["user-agent"].startswith("charge-on-the-road")
    assert set(request.url.params["bearings"].split(";")) == {"0,45", "0,180"}


def test_both_ends_of_the_trip_stay_out_of_the_second_opinion(client, outside):
    trip = plan(client, minPowerKw=50).json()
    client.post(f"/api/trip/{trip['id']}/0", json={"ids": ["home", "early"]})

    asked = [str(r.url) for r in outside.requests if r.url.host == "router.project-osrm.org"]
    assert len(asked) == 1 and "46.000000" not in asked[0] and "46.030000" not in asked[0]


def test_without_second_opinion_the_first_one_stays(client, outside):
    outside.osrm_status = 503
    assert measured(client)["detours"]["early"] == 1590


def test_a_forgotten_trip_is_asked_again(client):
    assert client.post("/api/trip/unknown/0", json={"ids": []}).status_code == 404
    assert client.post(f"/api/trip/{plan(client).json()['id']}/7", json={"ids": []}).status_code == 404


def test_the_trip_can_start_from_a_place(client, outside):
    answer = plan(client, origin={"placeId": "start"}, heading=90)

    body = json.loads(next(r for r in outside.requests if r.url.host == "routes.googleapis.com").content)
    assert answer.status_code == 200
    assert body["origin"] == {"placeId": "start"}
    assert plan(client, origin={}).json() == {"error": "Départ manquant."}


def test_the_least_power_changes_the_list(client):
    assert "slow" in [s["id"] for s in plan(client, minPowerKw=50).json()["routes"][0]["stops"]]


def test_measures_only_what_is_asked_for(client, outside):
    assert list(measured(client, "late")["detours"]) == ["late"]
    assert outside.count("routes.googleapis.com") == 3  # the trip, with the stop, without it


def test_once_the_quota_is_reached_google_is_left_alone(client, outside):
    trip = plan(client).json()
    outside.google_status, outside.details = 429, [{"reason": "RATE_LIMIT_EXCEEDED"}]
    asked = f"/api/trip/{trip['id']}/0"
    first = client.post(asked, json={"ids": ["early", "late"]}).json()
    count = outside.count("routes.googleapis.com")
    again = client.post(asked, json={"ids": ["early", "late"]}).json()

    assert first == again == {"detours": {}, "problem": "Quota Google atteint pour aujourd’hui."}
    assert outside.count("routes.googleapis.com") == count


def test_a_later_departure_changes_traffic_weather_and_prices(client, outside):
    departure = datetime.now(UTC) + timedelta(days=1)
    answer = plan(client, departure=departure.isoformat()).json()
    asked = {r.url.host: r for r in outside.requests}

    assert (
        json.loads(asked["routes.googleapis.com"].content)["departureTime"][:16]
        == f"{departure:%Y-%m-%dT%H:%M}"
    )
    assert asked["api.open-meteo.com"].url.params["start_hour"] == f"{departure:%Y-%m-%dT%H}:00"
    assert answer["routes"][0]["stops"][0]["prices"][0]["from"] == round(departure.timestamp())
    assert plan(client, departure=(departure - timedelta(days=2)).isoformat()).json()["departure"] is None
    assert plan(client, departure=(departure + timedelta(days=90)).isoformat()).status_code == 422


def test_detours_are_measured_once_per_trip(client, outside):
    measured(client)
    first = outside.count("routes.googleapis.com")
    again = plan(client).json()

    assert all(s["measured"] for s in again["routes"][0]["stops"])
    measured(client)
    assert outside.count("routes.googleapis.com") == first + 2


def test_stops_asking_google_at_the_monthly_ceiling(tmp_path, outside):
    settings = Settings(data_dir=tmp_path, google_key="test-key", max_traffic_routes=1)
    with TestClient(create_app(settings, httpx.MockTransport(outside))) as client:
        assert plan(client).status_code == 200
        refused = plan(client)

    assert refused.status_code == 503
    assert "Plafond" in refused.json()["error"]


def test_google_errors_never_show_their_detail(client, outside):
    outside.google_status = 403
    answer = plan(client)

    assert answer.status_code == 503
    assert "secret" not in answer.text and "test-key" not in answer.text


def test_a_refused_key_says_what_to_fix(client, outside, caplog):
    outside.google_status, outside.details = 403, [{"reason": "API_KEY_SERVICE_BLOCKED"}, {"links": []}]
    answer = plan(client)

    assert "n’autorise pas cette API" in answer.json()["error"]
    assert "API_KEY_SERVICE_BLOCKED" in caplog.text and "secret" not in caplog.text


def test_the_car_is_asked_once_whatever_the_number_of_screens(client, outside):
    for _ in range(5):
        level = client.get("/api/battery").json()

    assert level == {
        "connected": True,
        "name": "Test car",
        "percent": 71,
        "measuredAt": "2027-01-04T10:00:00+00:00",
    }
    assert outside.count("public.api.connect.skoda-auto.cz") == 1


def test_works_without_a_car(tmp_path, outside):
    with TestClient(create_app(Settings(data_dir=tmp_path), httpx.MockTransport(outside))) as client:
        assert client.get("/api/battery").json() == {
            "connected": False,
            "name": None,
            "percent": None,
            "measuredAt": None,
        }


@pytest.mark.parametrize("payload", [{}, {"vehicle": None}, {"vehicle": {"charging": {"status": {}}}}])
def test_an_answer_without_battery_is_not_an_error(payload):
    assert vehicle.parse_skoda(payload) is None


def test_the_position_sent_to_the_weather_is_rounded(outside):
    http = httpx.AsyncClient(transport=httpx.MockTransport(outside))
    assert asyncio.run(weather.temperature(http, 46.123456, 5.123456)) == 20
    [request] = outside.requests

    assert (request.url.params["latitude"], request.url.params["longitude"]) == ("46.1", "5.1")


@pytest.mark.parametrize(
    ("celsius", "percent"), [(-10, 29), (5, 29), (12.5, 26), (20, 23), (35, 23), (None, 29)]
)
def test_cold_weather_costs_more(celsius, percent):
    assert weather.consumption(celsius) == percent


def test_nothing_about_the_trip_is_written_to_disk(client, tmp_path):
    plan(client, origin={"lat": 46.123456, "lng": 5.123456}, destination={"placeId": "very-private-place"})

    for file in tmp_path.rglob("*"):
        if file.is_file():
            content = file.read_bytes()
            assert b"very-private-place" not in content and b"46.123456" not in content


def test_the_page_is_self_contained(client):
    page = client.get("/")

    assert page.status_code == 200
    assert "{{" not in page.text
    # Nothing loaded from elsewhere: only a link to the source of the Swiss data
    assert [part.split('"')[0] for part in page.text.split('"http')[1:]] == [
        "s://opendata.swiss/fr/dataset/ladestationen-fuer-elektroautos"
    ]
    assert "default-src 'none'" in page.headers["Content-Security-Policy"]
    assert 'data-theme="light"' not in page.text
    client.cookies.set("cc-theme", "light")
    assert 'data-theme="light"' in client.get("/").text


def test_the_map_opens_the_page_to_google_only(tmp_path, outside):
    settings = Settings(data_dir=tmp_path, maps_key="browser-key")
    with TestClient(create_app(settings, httpx.MockTransport(outside))) as client:
        page = client.get("/")

    policy = page.headers["Content-Security-Policy"]
    nonce = page.text.split('nonce="')[1].split('"')[0]
    assert f"'nonce-{nonce}'" in policy and "NONCE" not in policy
    assert page.headers["Referrer-Policy"] == "origin"  # what the key is restricted to
    assert 'content="browser-key"' in page.text


def test_says_how_many_points_are_free(client, outside):
    assert client.post("/api/status", json={"ids": ["early", "unknown"]}).json() == {"status": {}}


def test_every_choice_of_the_page_is_wired():
    page, script = ((STATIC / name).read_text() for name in ("index.html", "app.js"))
    choices = re.findall(r'class="(?:segmented|sort)[^"]*" id="([\w-]+)"', page)

    assert {"views", "sorts", "themes"} <= set(choices)
    assert [name for name in choices if f'pressed("{name}"' not in script] == []


def test_what_is_around_does_not_need_a_trip(client):
    assert client.post("/api/amenities", json={"ids": ["unknown"]}).json() == {"amenities": {}}


def test_what_is_around_comes_from_what_was_read(client, tmp_path, outside):
    Store(tmp_path / "chargers.sqlite").keep_amenities({"early": {"food": ["Le Snack"]}})
    answer = client.post("/api/amenities", json={"ids": ["early", "late"]}).json()

    assert answer == {"amenities": {"early": {"food": ["Le Snack"]}}}
    assert outside.requests == []  # nobody learns what is being looked at


def test_every_file_kept_offline_exists(client):
    script = client.get("/sw.js").text
    shell = script.split("const SHELL = [")[1].split("]")[0]
    paths = [p.strip().strip('"') for p in shell.replace("\n", "").split(",") if p.strip()]

    assert "__VERSION__" not in script and len(paths) > 8
    assert {p: client.get(p).status_code for p in paths} == dict.fromkeys(paths, 200)


def test_theme_files_stay_in_their_folder(client, tmp_path):
    (tmp_path / "theme").mkdir()
    (tmp_path / "theme" / "tokens.css").write_text(":root{}")

    assert client.get("/theme/tokens.css").status_code == 200
    assert client.get("/theme/%2e%2e/chargers.sqlite").status_code == 404


def theme_client(files, digests=None):
    names = {n: hashlib.sha256(c).hexdigest() for n, c in files.items()} | (digests or {})

    def answer(request):
        name = request.url.path.removeprefix("/brand/")
        return (
            httpx.Response(200, json={"files": names})
            if name == "manifest.json"
            else httpx.Response(200, content=files.get(name, b"x"))
        )

    return httpx.Client(transport=httpx.MockTransport(answer))


def test_installs_a_theme(tmp_path):
    theme.download(
        theme_client({"tokens.css": b"a", "mascots/hello.svg": b"b"}),
        "https://example.org/brand",
        tmp_path / "theme",
    )

    assert (tmp_path / "theme" / "mascots" / "hello.svg").read_bytes() == b"b"


@pytest.mark.parametrize("bad", [{"tokens.css": "0" * 64}, {"../evil.css": "0" * 64}, {"evil.js": "0" * 64}])
def test_a_bad_theme_leaves_the_previous_one(tmp_path, bad):
    (tmp_path / "theme").mkdir()
    (tmp_path / "theme" / "tokens.css").write_text("before")
    with pytest.raises(ValueError, match="theme"):
        theme.download(
            theme_client({"tokens.css": b"new"}, bad), "https://example.org/brand", tmp_path / "theme"
        )

    assert (tmp_path / "theme" / "tokens.css").read_text() == "before"


def test_what_there_is_around_a_charger():
    here = Site("a", "A", "N", 46.0, 5.0, [])
    elements = [
        {"type": "node", "lat": 46.001, "lon": 5.0, "tags": {"amenity": "fast_food", "brand": "Le Snack"}},
        {"type": "way", "center": {"lat": 46.0, "lon": 5.001}, "tags": {"amenity": "toilets"}},
        {"type": "node", "lat": 46.0, "lon": 5.0, "tags": {"amenity": "toilets", "access": "private"}},
        {"type": "node", "lat": 46.02, "lon": 5.0, "tags": {"tourism": "hotel", "name": "Too far"}},
    ]
    assert amenities.parse({"elements": elements}, [here]) == {"a": {"food": ["Le Snack"], "toilets": []}}
    assert "around:300,46.00000,5.00000" in amenities.query([here])
    with pytest.raises(ValueError, match="incomplete"):
        amenities.parse({"remark": "runtime error: timed out", "elements": []}, [here])


def test_service_areas(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    bounds = {"minlat": 46.0, "minlon": 5.0, "maxlat": 46.01, "maxlon": 5.01}
    store.replace_service_areas(
        parse({"elements": [{"type": "way", "bounds": bounds}, {"type": "node", "lat": 47.0, "lon": 5.0}]})
    )

    assert store.on_service_area(46.005, 5.005) and store.on_service_area(47.001, 5.001)
    assert not store.on_service_area(46.5, 5.0)


def test_a_failed_update_keeps_the_previous_data(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.replace_sites("france", [Site("a", "A", "N", 46.0, 5.0, [Group(300, 1)])], {})

    def broken():
        yield Site("b", "B", "N", 46.0, 5.0, [])
        raise OSError("cut")

    with pytest.raises(OSError, match="cut"):
        store.replace_sites("france", broken(), {})
    assert [site.id for _, site in store.sites_in(45, 4, 47, 6)] == ["a"]
    assert datetime.now(UTC) - store.updated_at("france") < timedelta(minutes=1)
