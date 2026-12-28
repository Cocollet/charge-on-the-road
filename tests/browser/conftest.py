import os
import shutil

import pytest

pytest.importorskip("playwright", reason="browser tests: uv run --group browser pytest tests/browser")
from playwright.sync_api import sync_playwright
from test_screens import FAKE_MAPS, KEEP_LINKS, PHONE, ROOT, START, serve


@pytest.fixture(scope="session")
def address(tmp_path_factory):
    server, address = serve(ROOT, tmp_path_factory.mktemp("data"))
    yield address
    server.kill()


@pytest.fixture(scope="session")
def chrome():
    path = os.environ.get("CHROME") or shutil.which("google-chrome")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=path)
        yield browser
        browser.close()


@pytest.fixture
def visit(chrome, address):
    """Opens the application; at the end, no page may have met an error."""
    contexts, errors = [], []

    def open_page(device=PHONE, theme="dark", at=address, position=START, **options):
        options = {"service_workers": "block", "permissions": ["geolocation"]} | device | options
        context = chrome.new_context(
            locale="fr-CH",
            timezone_id="Europe/Zurich",
            geolocation=position,
            **options,
        )
        contexts.append(context)
        context.set_default_timeout(8000)
        context.add_cookies([{"name": "cc-theme", "value": theme, "url": at}])
        context.add_init_script(KEEP_LINKS)
        context.route(
            "https://maps.googleapis.com/**",
            lambda route: route.fulfill(body=FAKE_MAPS, content_type="text/javascript"),
        )
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: message.type == "error" and errors.append(message.text))
        page.goto(at)
        return page

    yield open_page
    for context in contexts:
        context.close()
    assert errors == []
