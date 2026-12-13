"""Test the production build in Chromium without contacting external services."""

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

SITE = Path(__file__).resolve().parent
ORIGIN = "https://www.agentmiddleware.dev"
ISSUE = "https://api.agentmiddleware.dev/v1/demo/keys"


@pytest.fixture(scope="module")
def output(tmp_path_factory):
    target = tmp_path_factory.mktemp("browser") / "dist"
    subprocess.run(
        [sys.executable, str(SITE / "build_site.py"), "--output", str(target)],
        env={
            "PUBLIC_DISPLAY_NAME": "AMW build validation",
            "PUBLIC_CONTACT_EMAIL": "build-validation@agentmiddleware.dev",
        },
        check=True,
    )
    return target


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch(
            executable_path=os.getenv("CHROMIUM_EXECUTABLE_PATH")
        )
        yield instance
        instance.close()


@pytest.fixture
def page(browser, output):
    headers = json.loads((SITE / "vercel.json").read_text())["headers"]
    policy = {
        entry["key"]: entry["value"]
        for rule in headers
        if rule["source"] == "/(.*)"
        for entry in rule["headers"]
    }
    errors = []
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, service_workers="block"
    )

    def serve(route):
        request = route.request
        if request.url.startswith(ORIGIN + "/") and request.method == "GET":
            path = urlsplit(request.url).path.lstrip("/")
            file = output / path
            if file.is_dir():
                file /= "index.html"
            if file.is_file() and file.resolve().is_relative_to(output):
                route.fulfill(path=file, headers=policy)
                return
        errors.append(request.url)
        route.abort()

    context.route("**/*", serve)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield page
    context.close()
    assert not errors


def test_demo_retry_is_manual_and_dialog_restores_focus(page):
    requests = []

    def rate_limit(route):
        requests.append(route.request.method)
        route.fulfill(
            status=429,
            headers={
                "Access-Control-Allow-Origin": ORIGIN,
                "Access-Control-Expose-Headers": "Retry-After",
                "Retry-After": "1",
            },
            body="",
        )

    page.route(ISSUE, rate_limit)
    page.goto(ORIGIN + "/")
    trigger = page.locator("#home-key-trigger")
    trigger.click()
    panel = page.get_by_role("dialog")
    expect(panel).to_be_visible()
    retry = page.locator("#home-key-retry")
    expect(retry).to_be_disabled()
    expect(page.locator("#home-key-status")).to_contain_text("rate limited")
    expect(retry).to_be_enabled()
    assert requests == ["POST"]
    retry.focus()
    page.keyboard.press("Tab")
    expect(page.locator("#home-key-close")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(retry).to_be_focused()
    retry.click()
    expect(retry).to_be_disabled()
    assert requests == ["POST", "POST"]
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(trigger).to_be_focused()


@pytest.mark.parametrize("width", [390, 1440])
def test_proof_link_flows_with_the_text_and_wave_stays_unloaded(page, width):
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(ORIGIN + "/")
    page.evaluate("document.fonts.ready")
    proof = page.locator('#how-it-works a[href="/proof/"]')
    expect(proof).to_be_visible()
    assert proof.evaluate("el => el.getClientRects().length <= 2")
    assert not page.evaluate(
        "performance.getEntriesByType('resource').some(r => new URL(r.name).pathname === '/wave.js')"
    )
    proof.click()
    expect(page.locator("[data-proof-status]").first).to_have_text("artifacts loaded")


def test_docs_skip_navigation_and_reflow(page):
    page.goto(ORIGIN + "/docs/three-minute-quickstart/")
    page.evaluate("document.fonts.ready")
    sidebar = page.locator(".docs-sidebar details")
    expect(sidebar).to_have_js_property("open", False)
    expect(page.locator("article h1")).to_be_in_viewport()
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    expect(page.locator("#docs-content")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator("article a").first).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator("article pre").first).to_be_focused()
    sidebar.locator("summary").click()
    expect(sidebar).to_have_js_property("open", True)
    assert sidebar.locator(".docs-sidebar-home").evaluate(
        "el => el.getBoundingClientRect().height >= 24"
    )
    page.set_viewport_size({"width": 320, "height": 700})
    page.goto(ORIGIN + "/docs/pilot-operations/")
    page.evaluate("document.fonts.ready")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1280, "height": 900})
    expect(sidebar).to_have_js_property("open", True)
