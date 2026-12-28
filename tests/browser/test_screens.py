"""The screens in a real browser, on the made-up country of the demo: no key, no network.

    uv run --group browser pytest tests/browser

Uses the Chrome of the machine; CHROME gives another path."""

import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

pytest.importorskip("playwright", reason="browser tests: uv run --group browser pytest tests/browser")
from playwright.sync_api import expect

ROOT = Path(__file__).parents[2]
FAKE_MAPS = (Path(__file__).parent / "fake_google_maps.js").read_text()
ANDROID = "Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/143.0 Mobile Safari/537.36"
PHONE = {"viewport": {"width": 390, "height": 844}, "user_agent": ANDROID, "has_touch": True}
COMPUTER = {"viewport": {"width": 1280, "height": 800}}
START = {"latitude": 46.0, "longitude": 7.0}
END = "50.1,5.4"
# Links to the navigation apps are kept, not followed
KEEP_LINKS = """document.addEventListener("click", (event) => {
  const link = event.target.closest("a[target=_blank]");
  if (link) { window.gone = link.href; event.preventDefault(); }
});"""


def free_port() -> int:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        return free.getsockname()[1]


def wait_for(server: subprocess.Popen, port: int) -> str:
    address = f"http://localhost:{port}"
    for _ in range(150):
        try:
            httpx.get(f"{address}/health")
            return address
        except httpx.HTTPError:
            time.sleep(0.1)
    server.kill()
    raise RuntimeError("the server did not start")


def serve(code: Path, data: Path):
    port = free_port()
    env = os.environ | {"COTR_DEMO": "1", "GOOGLE_MAPS_BROWSER_KEY": "demo", "COTR_DATA_DIR": str(data)}
    command = [sys.executable, "-m", "uvicorn", "--factory", "chargeontheroad.app:create_app"]
    server = subprocess.Popen(  # noqa: S603
        [*command, "--port", str(port), "--log-level", "warning"], cwd=code, env=env
    )
    return server, wait_for(server, port)


def settle(page):
    """Waits until the page stops changing by itself."""
    page.evaluate("""() => new Promise((done) => {
      let timer = setTimeout(done, 200);
      new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(done, 200); })
        .observe(document, { subtree: true, childList: true, attributes: true, characterData: true });
    })""")


def search(page):
    page.click("#search-open")
    page.fill("#destination", "exem")
    page.click("#places button >> nth=0")


def plan(page):
    search(page)
    page.click("#search-go")
    page.wait_for_selector("#routes button")
    settle(page)


def leave(page, app="google"):
    page.click("#leave")
    if page.evaluate("/Android/.test(navigator.userAgent)"):
        page.click(f"#open-{app}")
    page.wait_for_selector("#road-sheet:visible")
    settle(page)


def drive(page):
    plan(page)
    leave(page)


def link(page):
    address = urlsplit(page.evaluate("window.gone"))
    return address.hostname, {name: values[0] for name, values in parse_qs(address.query).items()}


def minutes(text):
    hours, rest = re.fullmatch(r"~?(?:(\d+)\sh\s)?(\d+)(?:\smin)?", text.strip()).groups()
    return int(hours or 0) * 60 + int(rest)


def times(page):
    return [minutes(text) for text in page.locator("#stops .when").all_inner_texts()]


def slide(page, selector, value):
    page.eval_on_selector(
        selector, "(r, v) => { r.value = v; r.dispatchEvent(new Event('input', { bubbles: true })) }", value
    )


# ---------------------------------------------------------------- choosing the trip


def test_choosing_a_place_starts_nothing(visit):
    page = visit()
    search(page)

    expect(page.locator("#search-dialog")).to_be_visible()
    expect(page.locator("#routes button")).to_have_count(0)
    page.click("#search-go")
    expect(page.locator("#routes button")).to_have_count(2)


def test_the_trip_needs_both_ends(visit):
    page = visit()
    go = page.locator("#search-go")
    page.click("#search-open")
    expect(go).to_be_disabled()
    page.fill("#destination", "exem")
    page.click("#places button >> nth=0")
    expect(go).to_be_enabled()
    page.fill("#origin", "ex")  # typed, not chosen
    expect(go).to_be_disabled()
    page.fill("#origin", "")
    expect(go).to_be_enabled()
    page.fill("#destination", "")
    expect(go).to_be_disabled()


def test_without_position_a_departure_is_needed(visit):
    page = visit(permissions=[])
    search(page)
    expect(page.locator("#origin")).to_have_attribute("placeholder", "Choisis un lieu de départ")
    expect(page.locator("#search-go")).to_be_disabled()
    page.fill("#origin", "exem")
    page.click("#places button >> nth=1")
    expect(page.locator("#search-go")).to_be_enabled()


def test_the_current_position_is_offered_as_departure(visit):
    page = visit()
    page.click("#search-open")
    page.click("#origin")

    expect(page.locator("#places button").first).to_have_text("Ta position actuelle")


@pytest.mark.parametrize("way", ["button", "Escape"])
def test_leaving_the_search_changes_nothing(visit, way):
    page = visit()
    plan(page)
    before = page.inner_text("#routes")
    page.click("#search-open")
    page.fill("#destination", "exem")
    page.click("#places button >> nth=1")
    slide(page, "#arrive-with", 60)
    if way == "button":
        page.click("#search-close")
    else:
        page.keyboard.press("Escape")

    expect(page.locator("#trip-title")).to_have_text("Exempleville")
    assert page.inner_text("#routes") == before


def test_the_hour_of_departure_follows_the_day(visit):
    page = visit()
    page.click("#search-open")
    expect(page.locator("#departure-time")).to_be_hidden()
    page.select_option("#departure-day", index=3)
    page.select_option("#departure-time", index=21)
    page.select_option("#departure-day", index=5)

    assert page.eval_on_selector("#departure-time", "s => s.selectedOptions[0].text") == "10:30"
    page.select_option("#departure-day", "")
    expect(page.locator("#departure-time")).to_be_hidden()


def test_a_typed_battery_goes_back_to_the_car(visit):
    page = visit()
    expect(page.locator("#battery-value")).to_contain_text("82")
    page.click("#battery-edit")
    slide(page, "#battery-input", 100)
    page.click("#battery-dialog [type=submit]")
    expect(page.locator("#battery-value")).to_contain_text("100")
    page.click("#battery-edit")
    page.click("#battery-now svg")
    page.click("#battery-dialog [type=submit]")
    expect(page.locator("#battery-value")).to_contain_text("82")

    page.click("#search-open")
    slide(page, "#start-with", 40)
    expect(page.locator("#start-with-value")).to_contain_text("40")
    page.click("#start-now svg")
    expect(page.locator("#start-with-value")).to_contain_text("82")


def swipe(page, x, y, to_x, to_y):
    finger = page.context.new_cdp_session(page)
    finger.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for i in range(1, 9):
        at = {"x": x + (to_x - x) * i / 8, "y": y + (to_y - y) * i / 8}
        finger.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [at]})
        page.wait_for_timeout(16)
    finger.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    page.wait_for_timeout(100)


SLIDERS = {
    "#search-open": ("start-with", "arrive-with"),
    "#settings-open": ("at-stop", "at-end", "charge-to"),
    "#battery-edit": ("battery-input",),
}


@pytest.mark.parametrize("screen", SLIDERS)
def test_scrolling_from_a_slider_changes_nothing(visit, screen):
    page = visit(PHONE | {"viewport": {"width": 360, "height": 640}, "is_mobile": True})
    page.click(screen)
    for name in SLIDERS[screen]:
        slider = page.locator(f"#{name}")
        slider.scroll_into_view_if_needed()
        box, output = slider.bounding_box(), page.locator(f"output[for={name}]")
        before = output.inner_text()
        for x in (30, 200, 340):
            swipe(page, x, box["y"] + 22, x, box["y"] - 120)
            assert output.inner_text() == before
            slider.scroll_into_view_if_needed()
            box = slider.bounding_box()
        swipe(page, 180, box["y"] + 22, 120, box["y"] + 22)  # along it: it does move
        assert output.inner_text() != before


def test_the_battery_shown_is_the_one_of_the_plan(visit):
    page = visit()
    search(page)
    slide(page, "#start-with", 5)
    page.click("#search-go")
    page.wait_for_selector("#routes button")
    expect(page.locator("#battery-value")).to_have_text("5\xa0%")
    expect(page.locator("#battery-note")).to_have_text("au départ")
    expect(page.locator("#routes [aria-pressed=true]")).to_contain_text("il faut")
    page.click("#battery-edit")
    slide(page, "#battery-input", 90)
    page.click("#battery-dialog [type=submit]")
    expect(page.locator("#battery-value")).to_have_text("90\xa0%")
    expect(page.locator("#routes [aria-pressed=true]")).to_contain_text("arrêt")
    expect(page.locator("#leave")).to_have_text("Partir")


def test_the_home_is_one_touch_away(visit):
    page = visit()
    page.click("#search-open")
    page.click("[data-home=destination]")  # the first time, it asks where
    expect(page.locator("#destination")).to_have_attribute("placeholder", "Adresse de la maison")
    page.fill("#destination", "exem")
    page.click("#places button >> nth=0")
    expect(page.locator("#destination")).to_have_value("Maison")
    page.click("#search-go")
    page.wait_for_selector("#routes button")
    expect(page.locator("#trip-title")).to_have_text("Maison")

    page.reload()
    page.click("#search-open")
    page.click("[data-home=origin]")  # the other way round
    expect(page.locator("#origin")).to_have_value("Maison")
    expect(page.locator("#destination")).to_have_value("")
    page.fill("#destination", "exem")
    page.click("#places button >> nth=1")
    page.click("#search-go")
    page.wait_for_selector("#routes button")
    expect(page.locator("#trip-note")).to_contain_text("De la maison")

    page.click("#settings-open")
    expect(page.locator("#home-name")).to_contain_text("Exempleville")
    page.click("#home-forget")
    expect(page.locator("#home-name")).to_contain_text("Pas encore choisie")


def test_the_other_route_can_be_chosen_and_the_list_waits(visit):
    page = visit()
    plan(page)
    expect(page.locator("#list")).to_be_hidden()
    page.click("#routes [aria-pressed=false]")

    expect(page.locator("#routes button").nth(1)).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#list")).to_be_hidden()


def test_a_stop_taken_out_comes_back(visit):
    page = visit()
    plan(page)
    page.click("#routes [aria-expanded=false]")
    advised = page.locator("#plan-stops").inner_text()
    page.click("#plan-stops button >> nth=0")
    page.click("text=Retirer cet arrêt >> visible=true")
    expect(page.locator("#plan-stops")).to_contain_text("Revenir aux arrêts conseillés")
    page.reload()
    settle(page)
    page.click("text=Revenir aux arrêts conseillés")

    expect(page.locator("text=Revenir aux arrêts conseillés")).to_have_count(0)
    page.click("#routes [aria-expanded=false]")
    assert page.locator("#plan-stops").inner_text() == advised


def test_a_charger_is_found_by_name_without_accents(visit):
    page = visit()
    plan(page)
    page.click("#find-trip")
    page.fill("#find", "chateau")
    page.click("#stops button")

    expect(page.locator("#stop-card")).to_contain_text("Aire du Château")


def test_the_map_keeps_half_of_a_small_phone(visit):
    page = visit(PHONE | {"viewport": {"width": 360, "height": 641}})
    plan(page)
    top, sheet = (page.locator(name).bounding_box() for name in (".top", "#sheet"))

    assert sheet["y"] - (top["y"] + top["height"]) > 641 / 2


# ---------------------------------------------------------------- the navigation apps


def test_leaving_can_be_given_up(visit):
    page = visit()
    plan(page)
    page.click("#leave")
    page.mouse.click(10, 10)

    expect(page.locator("#nav-dialog")).to_be_hidden()
    expect(page.locator("#trip-sheet")).to_be_visible()


@pytest.mark.parametrize(
    ("app", "expected"),
    [
        ("waze", ("waze.com", {"ll": END, "navigate": "yes"})),
        ("google", ("www.google.com", {"api": "1", "destination": END, "travelmode": "driving"})),
    ],
)
def test_the_navigation_gets_the_destination_alone(visit, app, expected):
    page = visit()
    plan(page)
    leave(page, app)

    assert link(page) == expected
    expect(page.locator("#list")).to_be_visible()
    expect(page.locator("#resume")).to_be_hidden()


def test_the_navigation_gets_the_stops_on_demand(visit):
    page = visit()
    plan(page)
    page.click("#leave")
    page.click("text=Avec les arrêts du trajet")
    leave_with = page.locator("#open-waze")
    expect(leave_with).to_have_text("Waze, jusqu’à l’arrêt 1")
    page.click("#open-google")
    _, query = link(page)
    stops = query["waypoints"].split("|")
    assert query["destination"] == END and len(stops) >= 1

    page.click("#finish")
    page.click("#leave")
    expect(page.locator("#with-stops")).to_be_checked()  # kept for the next trip
    page.click("#open-waze")
    assert link(page)[1]["ll"] == stops[0]
    expect(page.locator("#resume")).to_be_visible()


def test_a_computer_opens_google_maps_at_once(visit):
    page = visit(COMPUTER)
    plan(page)
    leave(page)

    assert link(page)[1]["destination"] == END


def test_there_and_back_to_the_trip(visit):
    page = visit()
    drive(page)
    page.click("#stops button.head >> nth=0")
    page.click("text=Y aller")
    page.click("#open-google")
    assert link(page)[1]["destination"] != END and link(page)[1]["dir_action"] == "navigate"
    page.click("#resume")
    page.click("#open-google")

    assert link(page)[1]["destination"] == END
    expect(page.locator("#resume")).to_be_hidden()


# ---------------------------------------------------------------- on the road


def test_a_charger_opens_and_closes_where_it_is(visit):
    page = visit()
    drive(page)
    head = page.locator("#stops button.head").first
    head.click()
    expect(page.locator("#stops .open .detail")).to_be_in_viewport(ratio=1)
    head.click()
    expect(page.locator("#stops .detail")).to_have_count(0)


def test_only_useful_chargers_when_it_has_to_be(visit):
    page = visit()
    drive(page)

    expect(page.locator("#stops .extra")).to_have_count(0)
    levels = [int(re.sub(r"\D", "", text)) for text in page.locator("#stops .level").all_inner_texts()]
    assert levels and max(levels) <= 50


def test_stopping_in_a_while_shows_only_that_time(visit):
    page = visit()
    drive(page)
    page.select_option("#stop-in", "90")
    near = times(page)
    assert near and all(abs(time - 90) <= 16 for time in near)
    page.click("[data-sort=price]")
    assert sorted(times(page)) == near
    page.click("[data-sort=time]")

    page.click("#further")
    after = times(page)
    assert after == sorted(after) and len(after) > len(near) and min(after) == min(near)
    page.click("#earlier")
    assert len(times(page)) > len(after) and min(times(page)) < min(near)
    while page.locator("#further").is_visible():
        page.click("#further")
    while page.locator("#earlier").is_visible():
        page.click("#earlier")
    page.select_option("#stop-in", "")
    expect(page.locator("#further")).to_be_hidden()


def test_no_charger_at_that_time_leads_to_the_closest_ones(visit):
    page = visit()
    drive(page)
    wanted = None
    for choice in ("15", "30", "45", "60", "90", "120", "150", "180"):
        page.select_option("#stop-in", choice)
        if page.locator("#empty").is_visible():
            wanted = int(choice)
            break
    assert wanted, "the demo has no gap any more"

    expect(page.locator("#empty")).to_contain_text("Les plus proches")
    assert 1 <= len(times(page)) <= 2


def test_the_delay_shrinks_and_keeps_its_word(visit):
    page = visit()
    drive(page)
    page.clock.install()
    page.select_option("#stop-in", "45")
    page.clock.run_for(10 * 60 * 1000)

    expect(page.locator("#stop-in option:checked")).to_have_text(re.compile(r"Arrêt dans 3[45]\smin"))


def test_a_battery_after_a_charge_says_which(visit):
    page = visit()
    drive(page)
    page.select_option("#stop-in", "180")
    while page.locator("#further").is_visible():
        page.click("#further")

    assert times(page) == sorted(times(page))
    for row in page.locator("#stops li").all():
        if row.locator(".level.after").count():
            expect(row).to_contain_text("si recharge à l’arrêt")
    assert page.locator("#stops .charged").count()


def test_only_the_chargers_with_what_is_looked_for(visit):
    page = visit()
    drive(page)
    page.select_option("#stop-in", "180")
    while page.locator("#earlier").is_visible():
        page.click("#earlier")
    every = page.locator("#stops li").count()
    page.click("#around-open")
    page.click("text=Jeux pour enfants")
    page.click("#around-dialog [type=submit]")
    settle(page)

    names = page.locator("#stops .place").all_inner_texts()
    assert 0 < len(names) < every and all(name.startswith("Aire") for name in names)
    page.click("#around-open")
    page.click("text=Magasin")
    expect(page.locator("#stops li")).to_have_count(0)  # both at once: nowhere
    expect(page.locator("#empty")).to_contain_text("commodités")
    page.click("text=Magasin")
    page.click("text=Jeux pour enfants")
    expect(page.locator("#stops li")).to_have_count(every)


def test_a_charger_without_answer_stays_and_says_so(visit):
    page = visit()
    asked = []

    def answer(route):
        ids = route.request.post_data_json["ids"]
        asked.append(ids)
        known = sorted(ids)[::2] if len(ids) > 1 else []
        route.fulfill(json={"amenities": {site: {"toilets": []} for site in known}})

    page.route("**/api/amenities", answer)
    plan(page)
    page.click("#around-open")
    page.click("#around-choices >> text=Jeux pour enfants")
    page.click("#around-dialog [type=submit]")
    leave(page)
    page.select_option("#stop-in", "180")
    while page.locator("#earlier").is_visible():
        page.click("#earlier")
    settle(page)
    rows = page.locator("#stops li").all()
    assert rows
    for row in rows:  # none is known to have what is looked for
        expect(row).to_contain_text("commodités inconnues")
    before = len(asked)
    for row in rows[:3]:
        row.locator("button.head").click()
        settle(page)
    assert len(asked) == before  # not asked again at once


def test_a_meal_or_a_coffee_is_enough(visit):
    page = visit()
    page.route(
        "**/api/amenities",
        lambda route: route.fulfill(
            json={
                "amenities": {
                    site: [{"food": []}, {"bakery": [], "toilets": []}, {"toilets": []}, {}][i % 4]
                    for i, site in enumerate(sorted(route.request.post_data_json["ids"]))
                }
            }
        ),
    )
    drive(page)
    page.select_option("#stop-in", "180")
    while page.locator("#earlier").is_visible():
        page.click("#earlier")
    page.click("#around-open")
    for choice in ("Restauration", "Café ou boulangerie"):
        page.click(f"#around-choices >> text={choice}")
    expect(page.locator("#around-text")).to_have_text("Restauration, café ou boulangerie")
    icons = [
        {*row.locator("use").evaluate_all("(all) => all.map((use) => use.getAttribute('href'))")}
        for row in page.locator("#stops li").all()
    ]
    assert len(icons) > 1 and all(shown & {"#icon-food", "#icon-cafe"} for shown in icons)
    page.click("#around-choices >> text=Toilettes")
    expect(page.locator("#around-text")).to_have_text("Restauration, café ou boulangerie + toilettes")
    for row in page.locator("#stops li").all():
        expect(row.locator("use[href='#icon-toilets']")).to_have_count(1)


def test_what_is_around_arrives_late_and_leaves_the_open_list_alone(visit):
    page, held = visit(COMPUTER), []
    page.route("**/api/amenities", held.append)
    plan(page)
    page.click("#around-open")
    page.click("#around-choices >> text=Hôtel")  # nowhere in the demo
    page.click("#around-dialog [type=submit]")
    page.locator(".pin.planned").first.click()
    settle(page)
    before = page.inner_text("#stop-place")
    assert held and not before.endswith("sur 1")  # not known yet: nothing is hidden
    for route in held:
        route.continue_()
    settle(page)
    assert page.inner_text("#stop-place") == before
    page.click("#stop-close")
    page.locator(".pin.planned").first.click()
    expect(page.locator("#stop-place")).to_have_text("Arrêt 1 · borne 1 sur 1")


@pytest.mark.parametrize("device", [PHONE, COMPUTER], ids=["phone", "computer"])
def test_the_map_goes_from_one_charger_to_the_next(visit, device):
    page = visit(device)
    plan(page)
    page.locator(".pin.planned").first.click()
    expect(page.locator(".pin.picked")).to_have_count(1)
    for way in ("next", "previous"):  # there and back: the exact detours, read on the way, may leave some out
        while page.locator(f"#stop-{way}").is_enabled():
            page.click(f"#stop-{way}")
            settle(page)
    count = int(page.inner_text("#stop-place").split()[-1])
    seen = []
    for number in range(1, count + 1):
        expect(page.locator("#stop-place")).to_contain_text(f"orne {number} sur {count}")
        expect(page.locator(".pin.picked i")).to_be_visible()
        pin, sheet = page.evaluate(
            """() => [".pin.picked i", "#sheet"].map((name) => {
              const { top, bottom } = document.querySelector(name).getBoundingClientRect();
              return { top, bottom };
            })"""
        )
        assert pin["top"] > 0 and (device is COMPUTER or pin["bottom"] <= sheet["top"])
        seen.append(page.locator(".pin.picked").get_attribute("aria-label"))
        if number < count:
            page.click("#stop-next")
    expect(page.locator("#stop-next")).to_be_disabled()
    assert count > 1 and len(set(seen)) == count
    assert page.locator(".map.near").count()  # close to it, not the whole trip
    page.click("#stop-close")
    expect(page.locator(".pin.picked")).to_have_count(0)
    expect(page.locator(".map.near")).to_have_count(0)


def read_choices(page, number):
    """What the arrows go through from one stop of the plan: names and buttons."""
    page.locator(".pin.planned", has_text=re.compile(f"^{number} ·")).click()
    for way in ("next", "previous"):
        while page.locator(f"#stop-{way}").is_enabled():
            page.click(f"#stop-{way}")
            settle(page)
    found = {}
    while True:
        assert page.inner_text("#stop-place").startswith(f"Arrêt {number} · borne")
        found[page.inner_text("#stop-card .place")] = page.inner_text("#stop-card .button")
        if page.locator("#stop-next").is_disabled():
            return found
        page.click("#stop-next")
        settle(page)


def test_the_arrows_stay_on_the_same_stop(visit):
    page = visit(COMPUTER)
    plan(page)
    advised = page.locator("#plan-stops .name").all_inner_texts()
    for number in (1, 2):
        others = {k: v for k, v in read_choices(page, number).items() if v != "Retirer cet arrêt"}
        assert others and set(others.values()) == {f"Remplacer l’arrêt {number} par celui-ci"}
        assert not any(name.split(",")[0] in stop for name in others for stop in advised)
        while "Remplacer" not in page.inner_text("#stop-card .button"):
            page.click("#stop-previous")
        name = page.inner_text("#stop-card .place").split(",")[0]
        page.click("#stop-card .button")
        stops = page.locator("#plan-stops .name").all_inner_texts()
        assert name in stops[number - 1]
        assert stops[: number - 1] + stops[number:] == advised[: number - 1] + advised[number:]
        page.click("text=Revenir aux arrêts conseillés")
        settle(page)


@pytest.mark.parametrize("number", [1, 2])
def test_the_exact_detours_never_shorten_the_choices(visit, tmp_path, number):
    server, address = serve(ROOT, tmp_path)  # its own: a detour is measured once for all
    page = visit(COMPUTER, at=address)
    held = []
    page.route(re.compile(r"/api/trip/\w+/\d"), held.append)
    plan(page)
    page.locator(".pin.planned", has_text=re.compile(f"^{number} ·")).click()
    total = page.inner_text("#stop-place").split()[-1]
    assert held
    page.route(re.compile(r"/api/trip/\w+/\d"), lambda route: route.continue_())
    for route in held:
        route.continue_()  # one of them turns out to be nine minutes away
    settle(page)
    places = {page.inner_text("#stop-place")}
    for way in ("previous", "next"):
        while page.locator(f"#stop-{way}").is_enabled():
            page.click(f"#stop-{way}")
            settle(page)
            places.add(page.inner_text("#stop-place"))
    page.close()
    server.kill()
    assert {place.split()[-1] for place in places} == {total}
    assert len(places) == int(total)


def test_a_finger_goes_from_one_charger_to_the_next(visit):
    page = visit()
    plan(page)
    page.locator(".pin.planned").first.click()
    settle(page)
    box = page.locator("#stop-sheet").bounding_box()
    before = page.inner_text("#stop-place")
    finger = page.context.new_cdp_session(page)

    def swipe(start, end):
        y = box["y"] + 100
        finger.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": start, "y": y}]})
        for x in ((start + end) / 2, end):
            finger.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y}]})
        finger.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    swipe(300, 100)
    expect(page.locator("#stop-place")).not_to_have_text(before)
    settle(page)
    assert page.locator("#stop-sheet").bounding_box() == box  # the same size whatever the text
    swipe(100, 300)
    expect(page.locator("#stop-place")).to_have_text(before)


@pytest.mark.parametrize("device", [PHONE, COMPUTER], ids=["phone", "computer"])
def test_the_whole_trip_does_not_move_between_routes(visit, device):
    page = visit(device)
    plan(page)
    ends = "(all) => all.map((end) => Object.values(end.getBoundingClientRect().toJSON()))"
    first = page.eval_on_selector_all(".pin.end i", ends)
    for _ in range(2):
        page.click("#routes [aria-pressed=false]")
        settle(page)
        assert page.eval_on_selector_all(".pin.end i", ends) == first
    page.locator(".pin.planned").first.click()
    page.click("#stop-next")
    expect(page.locator(".map.near")).to_have_count(1)
    page.click("#stop-close")
    settle(page)
    assert page.eval_on_selector_all(".pin.end i", ends) == first


def test_what_is_around_does_not_wait_for_a_precise_position(visit):
    page = visit()
    drive(page)
    page.context.set_geolocation(START | {"accuracy": 3000})
    page.reload()

    expect(page.locator("#stops .icons").first).to_be_visible()
    expect(page.locator("#stops .info").first).to_contain_text("libre")


def test_another_road_is_worked_out_again(visit):
    page = visit()
    drive(page)
    page.clock.install()
    page.clock.run_for(30000)
    with page.expect_request("**/api/trip"):
        for step in range(8):
            page.context.set_geolocation({"latitude": 46.3 + step / 100, "longitude": 6.75 - step / 100})
            page.wait_for_timeout(100)
            page.clock.run_for(5000)


def test_the_end_leads_back_to_the_trips(visit):
    page = visit()
    drive(page)
    page.click("#finish")

    expect(page.locator("#routes button")).to_have_count(2)
    expect(page.locator("#list")).to_be_hidden()


# ---------------------------------------------------------------- the page itself


def test_the_theme_is_kept(visit):
    page = visit(theme="light", service_workers="allow")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    page.click("#settings-open")
    page.click("[data-theme-choice=dark]")
    page.reload()

    expect(page.locator("html")).not_to_have_attribute("data-theme", "light")


def test_the_panels_have_one_width(visit):
    page = visit(COMPUTER)
    widths = {}
    page.click("#settings-open")
    widths["#settings"] = page.locator("#settings").bounding_box()["width"]
    page.click("#settings-close")
    plan(page)
    page.click("#search-open")
    widths["#search-dialog"] = page.locator("#search-dialog").bounding_box()["width"]
    page.click("#search-close")
    page.click("#plan-stops button >> nth=0")
    for name in (".top", "#stop-sheet"):
        widths[name] = page.locator(name).bounding_box()["width"]

    assert widths == dict.fromkeys(widths, 420)


def test_a_new_version_needs_one_reload_only(visit, tmp_path):
    code = tmp_path / "code"
    shutil.copytree(ROOT / "chargeontheroad", code / "chargeontheroad")
    server, address = serve(code, tmp_path)
    try:
        page = visit(at=address, service_workers="allow")
        page.wait_for_function("navigator.serviceWorker.controller")
        plan(page)
        script = code / "chargeontheroad/static/app.js"
        script.write_text(script.read_text() + "\ndocument.body.dataset.version = 'new';\n")

        leave(page)  # on the road: the new version waits
        page.reload()
        page.wait_for_function(
            "caches.keys().then((names) => names.filter((n) => n.startsWith('shell-')).length === 1)"
        )
        page.wait_for_timeout(1500)
        assert page.evaluate("document.body.dataset.version") is None
        expect(page.locator("#road-sheet")).to_be_visible()
        page.click("#finish")
        page.wait_for_selector("body[data-version=new]")
        expect(page.locator("#routes button")).to_have_count(2)

        script.write_text(script.read_text().replace("'new'", "'newer'"))
        page.reload()
        page.wait_for_selector("body[data-version=newer]")
        page.close()  # before its server
    finally:
        server.kill()


# ---------------------------------------------------------------- everything answers

CONTROLS = "button, a[href], select, input, summary"
FIND = """(selector) => {
  const top = [...document.querySelectorAll("dialog[open]")].at(-1) ?? document;
  const met = new Set();
  return [...top.querySelectorAll(selector)].map((element) => {
    const named = document.getElementById(element.getAttribute("aria-labelledby"))?.textContent;
    const field = [...(element.labels ?? [])].map((label) => label.textContent.trim()).join(" ");
    const label = element.getAttribute("aria-label") || named || field
      || (element.matches("select, input") ? "" : element.innerText.trim());
    const usable = element.checkVisibility({ visibilityProperty: true }) && !element.disabled
      // the choice already made has nothing left to do
      && !element.matches(".reached")
      && !(element.getAttribute("aria-pressed") === "true" && !element.hasAttribute("aria-expanded"));
    // of the lines of a list, one is enough; the marks of the map have their own test
    const line = element.closest("li, .routes") && !element.closest(".detail");
    const lines = line ? element.closest("[id]").id + element.className + element.ariaPressed : "";
    const again = element.closest(".map") || (usable && lines && met.size === met.add(lines).size);
    return { usable: usable && !again, label, what: element.outerHTML.slice(0, 160) };
  });
}"""
SEEN = """() => JSON.stringify([
  document.documentElement.outerHTML, window.gone, // the focus does not count: a dead button takes it too
  [...document.querySelectorAll("input, select")].map((field) => [field.value, field.checked]),
  [...document.querySelectorAll("dialog, details")].map((element) => element.open),
])"""
USE = """(element) => {
  const say = (name) => element.dispatchEvent(new Event(name, { bubbles: true }));
  if (element.matches("select")) element.selectedIndex = element.selectedIndex ? 0 : 1;
  else element.value = Number(element.value) > 60 ? 50 : 100;
  say("input"); say("change");
}"""


def changed(page, before):
    for _ in range(10):
        if page.evaluate(SEEN) != before:
            return True
        page.wait_for_timeout(50)
    return False


def at_time(page):
    drive(page)
    page.select_option("#stop-in", "90")


def road_map(page):
    drive(page)
    if page.locator("#views").is_visible():
        page.click("[data-view=map]")


def opened(name, screen=plan):
    def go(page):
        screen(page)
        page.click(name)

    return go


SCREENS = {
    "start": lambda page: None,
    "plan": plan,
    "search": opened("#search-open"),
    "departure": lambda page: (page.click("#search-open"), page.select_option("#departure-day", index=2)),
    "settings": opened("#settings-open"),
    "battery": opened("#battery-edit"),
    "commodities": opened("#around-open"),
    "leaving": opened("#leave"),
    "charger-on-the-map": opened(".pin.planned"),
    "road": drive,
    "road-at-a-time": at_time,
    "road-map": road_map,
    "charger-in-the-list": opened("#stops button.head", drive),
    "find": opened("#find-open", drive),
}


@pytest.mark.parametrize(
    ("device", "theme"), [(PHONE, "dark"), (COMPUTER, "light")], ids=["phone-dark", "computer-light"]
)
@pytest.mark.parametrize("screen", SCREENS)
def test_every_control_has_a_name_and_does_something(visit, screen, device, theme):
    if device is COMPUTER and screen == "leaving":
        pytest.skip("no choice of app on a computer")
    page = visit(device, theme)
    SCREENS[screen](page)
    settle(page)
    controls = page.evaluate(FIND, CONTROLS)
    usable = [index for index, control in enumerate(controls) if control["usable"]]
    assert usable
    assert [controls[index]["what"] for index in usable if not controls[index]["label"]] == []

    dead = []
    for turn, index in enumerate(usable):
        if turn:  # each control is tried on a fresh screen
            page.context.close()
            page = visit(device, theme)
            SCREENS[screen](page)
        settle(page)
        before = page.evaluate(SEEN)
        inside = "dialog[open]" if page.locator("dialog[open]").count() else "body"
        control = page.locator(inside).last.locator(CONTROLS).nth(index)
        kind = control.evaluate(
            "(e) => e.matches('select, [type=range]') ? 'set' : e.matches('[type=search]') ? 'type' : 'press'"
        )
        if kind == "set":
            control.evaluate(USE)
        elif kind == "type":
            control.fill("exem")
        elif "marker" in (control.get_attribute("class") or ""):
            control.locator("svg").click()
        else:
            control.click()
        if not changed(page, before):
            dead.append(controls[index]["what"])
    assert dead == []
