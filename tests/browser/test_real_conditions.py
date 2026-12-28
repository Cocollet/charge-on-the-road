"""Real chargers, services that fail, and a hand that touches anything: some things must stay true."""

import os
import random
import re
import subprocess
import sys

import pytest
from test_screens import COMPUTER, PHONE, ROOT, free_port, settle, wait_for

pytest.importorskip("playwright")

WORLDS = ["well", "no-surroundings", "no-quota", "slow"]
STEPS = 45

READ = """() => {
  const seen = (e) => Boolean(e?.checkVisibility());
  const all = (s) => [...document.querySelectorAll(s)].filter(seen).map((e) => e.innerText);
  return {
    battery: all("#battery-value")[0] ?? null,
    place: all("#stop-place")[0] ?? null, card: all("#stop-card .place")[0] ?? null,
    button: all("#stop-card .button")[0] ?? null, level: all("#stop-card .level")[0] ?? null,
    routes: all("#routes button"), chosen: all("#routes [aria-pressed=true]")[0] ?? null,
    stops: all("#plan-stops li button:not(.link)"), own: all("#plan-stops .link").length,
    filter: seen(document.querySelector("#around-open.on")), empty: all("#empty")[0] ?? null,
    wrong: /undefined|NaN|null|Infinity|\\[object/.exec(document.body.innerText)?.[0] ?? null,
  };
}"""


@pytest.fixture(scope="module", params=WORLDS)
def world(request, tmp_path_factory):
    port = free_port()
    env = os.environ | {
        "COTR_DATA_DIR": str(tmp_path_factory.mktemp("real")),
        "COTR_TEST_WORLD": request.param,
        "PYTHONPATH": f"{ROOT}{os.pathsep}{ROOT / 'tests/browser'}",
    }
    command = [sys.executable, "-m", "uvicorn", "--factory", "real_server:create", "--port", str(port)]
    server = subprocess.Popen([*command, "--log-level", "error"], cwd=ROOT, env=env)  # noqa: S603
    yield request.param, wait_for(server, port)
    server.kill()


def start(visit, world, device):
    page = visit(device, at=world[1], position={"latitude": 45.76, "longitude": 4.84})
    page.click("#search-open")
    page.fill("#destination", "lille")
    page.click("#places button >> nth=0")
    page.click("#search-go")
    page.wait_for_selector("#routes button", timeout=20000)
    settle(page)
    return page


def percent(text):
    return int(re.search(r"(\d+)\s%", text)[1])


def check(now, before, did):
    """What must be true whatever happens."""
    assert now["wrong"] is None
    for route in now["routes"]:  # a plan refused for want of battery, with the battery that is shown
        needed = re.search(r"il faut (\d+)", route)
        assert not needed or int(needed[1]) > percent(now["battery"])
    if now["stops"] and now["chosen"]:
        assert f"{len(now['stops'])}\xa0arrêt" in now["chosen"]
        if not now["own"]:  # advised: never below the level to keep
            assert min(percent(stop) for stop in now["stops"]) >= 15
    if now["place"]:
        at, total = map(int, re.search(r"orne (\d+) sur (\d+)", now["place"]).groups())
        assert 1 <= at <= total
        if before["place"] and did in ("next", "previous"):
            was, of = map(int, re.search(r"orne (\d+) sur (\d+)", before["place"]).groups())
            assert (at, total) == (was + (1 if did == "next" else -1), of)
        named = re.search(r"Arrêt (\d+)", now["place"])
        chosen_for = re.search(r"Arrêt (\d+)", before["place"] or "")
        if did in ("next", "previous", "filter", "detour") and chosen_for and named:
            assert named[1] == chosen_for[1]
        replaced = re.search(r"Remplacer l’arrêt (\d+)", now["button"] or "")
        if named and replaced:
            assert named[1] == replaced[1]


ACTIONS = {
    "pin": ".pin.planned:visible",
    "other-pin": ".pin.quiet:visible",
    "next": "#stop-next:enabled:visible",
    "previous": "#stop-previous:enabled:visible",
    "replace": "#stop-card .button:has-text('Remplacer'):visible",
    "take-out": "#stop-card .button:has-text('Retirer'):visible",
    "advice": "#plan-stops .link:visible",
    "close": "#stop-close:visible",
    "route": "#routes [aria-pressed=false]:visible",
    "stop": "#plan-stops button:not(.link):visible",
    "filter": "#around-open:visible",
    "detour": "#max-detour:visible",
}
# the same for the page itself, which does not know :visible and :has-text
PLAIN = {name: re.sub(r":visible|:has-text\('\w+'\)", "", where) for name, where in ACTIONS.items()}


@pytest.mark.parametrize("device", [PHONE, COMPUTER], ids=["phone", "computer"])
@pytest.mark.parametrize("seed", range(4))
def test_nothing_absurd_whatever_is_touched(visit, world, device, seed):
    page, chance, done = start(visit, world, device), random.Random(seed), []  # noqa: S311
    now = page.evaluate(READ)
    check(now, now, "start")
    for _ in range(STEPS):
        possible = [name for name, where in ACTIONS.items() if page.locator(where).count()]
        weights = [5 if name in ("next", "pin", "stop") else 1 for name in possible]
        [did] = chance.choices(possible, weights)
        target = page.locator(ACTIONS[did])
        before = page.evaluate(READ)
        done.append(did)
        if did == "filter":
            target.click()
            page.locator("#around-choices label").nth(chance.randrange(4)).click()
            page.click("#around-dialog [type=submit]")
        elif did == "detour":
            target.select_option(index=chance.randrange(4))
        else:
            page.evaluate(  # at once: an answer may take the target away in between
                "([where, n]) => { const all = [...document.querySelectorAll(where)]"
                ".filter((e) => e.checkVisibility()); all[n % all.length]?.click(); }",
                [PLAIN[did], chance.randrange(100)],
            )
        if chance.random() < 0.7:
            settle(page)
        now = page.evaluate(READ)
        try:
            check(now, before, did)
        except AssertionError as error:
            raise AssertionError(f"{world[0]}, after {done[-12:]}:\n{before}\n{now}") from error


def answered(page, pending):
    """Waits for every answer of the server, then for the page."""
    while pending:
        page.wait_for_timeout(50)
    settle(page)


def choices(page):
    """All the chargers offered for the stop opened, in order: what each line says."""
    while page.locator("#stop-previous").is_enabled():
        page.click("#stop-previous")
    found = [page.inner_text("#stop-card .head")]
    while page.locator("#stop-next").is_enabled():
        page.click("#stop-next")
        found.append(page.inner_text("#stop-card .head"))
    return found


def test_the_choices_for_a_stop(visit, world):
    page, pending = start(visit, world, COMPUTER), set()
    page.on("request", pending.add)
    page.on("requestfinished", pending.discard)
    page.on("requestfailed", pending.discard)
    page.locator(".pin.planned").first.click()
    settle(page)
    every, before = choices(page), 0
    while len(every) != before:  # the exact detours, read on the way, leave some out: until all are known
        before = len(every)
        answered(page, pending)
        page.click("#stop-close")
        page.locator(".pin.planned").first.click()
        settle(page)
        every = choices(page)
    levels = [percent(line) for line in every]
    assert len(every) > 10
    assert (
        levels == sorted(levels, reverse=True)
        or max(  # further on, less battery; a detour costs a little
            after - before for before, after in zip(levels, levels[1:], strict=False)
        )
        <= 2
    )
    for line in every:
        longer = re.search(r"détour ~?\+(\d+)", line)
        assert not longer or int(longer[1]) <= 12

    page.click("#around-open")
    for label in ("Restauration", "Café ou boulangerie"):
        page.click(f"#around-choices >> text={label}")
    page.click("#around-dialog [type=submit]")
    answered(page, pending)
    assert page.inner_text("#stop-place").startswith("Arrêt 1 · ")  # still choosing the same stop
    kept = choices(page)
    if world[0] == "no-surroundings":  # nothing known: nothing hidden, and it is said
        assert len(kept) == len(every)
        assert sum("commodités inconnues" in line for line in kept) >= len(kept) - 1
    else:
        assert 1 < len(kept) < len(every)
