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
def page(browser, output, request):
    headers = json.loads((SITE / "vercel.json").read_text())["headers"]
    policy = {
        entry["key"]: entry["value"]
        for rule in headers
        if rule["source"] == "/(.*)"
        for entry in rule["headers"]
    }
    errors = []
    context = browser.new_context(
        viewport={"width": 390, "height": 844},
        service_workers="block",
        java_script_enabled=getattr(request, "param", True),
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


@pytest.mark.parametrize(
    "page", [False, True], indirect=True, ids=["no-js", "missing-client"]
)
def test_demo_fallback_reaches_the_command_without_inert_controls(page):
    page.route(ORIGIN + "/demo-client.js*", lambda route: route.abort())
    for path, fallback, terminal in [
        ("/", "home-key-fallback", "home-hero-curl"),
        ("/demo-key/", "demo-key-fallback", "demo-key-terminal"),
        ("/try/", "try-key-fallback", "demo-key-terminal"),
    ]:
        page.goto(ORIGIN + path)
        controls = page.locator(".hero-v2, .demo-key-page, .try-page").locator(
            "button:visible, input:visible"
        )
        expect(controls).to_have_count(0)
        link = page.locator(f"a#{fallback}, #{fallback} a").first
        link.focus()
        page.keyboard.press("Enter")
        command = page.locator("#" + terminal)
        expect(command).to_be_in_viewport()
        expect(command).to_be_focused()
        expect(command).to_have_text("curl -fsS -X POST " + ISSUE)


def test_saved_demo_credentials_and_interrupted_calls(page):
    for path in ["/demo-key/", "/try/"]:
        page.goto(ORIGIN + path)
        main = page.locator("main")
        expect(main).to_contain_text("reuse your saved API key and wallet ID")
        expect(main).to_contain_text("creates a new request key and can debit")
        expect(main.locator('a[href="/docs/calls-and-request-keys/"]')).to_be_visible()

    recovery = page.get_by_role("link", name="recover an interrupted run")
    expect(recovery).to_be_visible()
    expect(recovery).to_have_attribute(
        "href", "https://github.com/agentmiddleware/amw-demo#recover-an-interrupted-run"
    )
    page.get_by_role("link", name="skip to the example").click()
    expect(page.locator("#run-the-example")).to_be_in_viewport()
    page.goto(ORIGIN + "/try/")
    page.get_by_role("link", name="check its outcome").click()
    expect(page.locator("#check-call")).to_be_focused()
    expect(page.locator("#check-call")).to_contain_text("GET /v1/receipts")


def test_desktop_navigation_stays_clickable_over_quickstart(page):
    page.set_viewport_size({"width": 1440, "height": 844})
    page.goto(ORIGIN + "/")
    page.evaluate("document.fonts.ready")
    page.locator(".hero-v2-code").evaluate(
        "el => window.scrollBy(0, el.getBoundingClientRect().top + 4)"
    )
    links = page.locator(".site-nav a")
    expect(links.first).to_be_in_viewport()
    for link in links.all():
        assert link.evaluate(
            """el => {
                const {x, y, width, height} = el.getBoundingClientRect();
                return el.contains(document.elementFromPoint(x + width / 2, y + height / 2));
            }"""
        ), link.inner_text()


@pytest.mark.parametrize(
    "path, button, notice, commands",
    [
        ("/", "#home-hero-python-copy", "#home-hero-copy-status", "#home-hero-python"),
        (
            "/demo-key/",
            "#copy-demo-commands",
            "#demo-commands-status",
            "#demo-command-block",
        ),
    ],
)
def test_blocked_clipboard_keeps_manual_instructions_in_view(
    page, path, button, notice, commands
):
    page.set_viewport_size({"width": 320, "height": 640})
    # Exercise the actual fallback with the published placeholders only.
    page.add_init_script(
        "Object.defineProperty(navigator, 'clipboard', {value: undefined})"
    )
    page.goto(ORIGIN + path)
    page.evaluate("document.fonts.ready")
    copy = page.locator(button)
    copy.evaluate(
        "el => { el.disabled = false; el.scrollIntoView({block: 'center'}); }"
    )
    copy.click()
    expect(page.locator(commands)).to_be_focused()
    expect(page.locator(commands)).to_be_in_viewport()
    message = page.locator(notice)
    expect(message).to_contain_text("replace the placeholders")
    expect(message).to_be_in_viewport(ratio=0.99)


def test_demo_key_instructions_reflow_at_large_text_size(page):
    page.set_viewport_size({"width": 320, "height": 548})
    page.add_init_script(
        'localStorage.setItem("amw-a11y", JSON.stringify({scale: 1.4, spacing: true}))'
    )
    page.goto(ORIGIN + "/demo-key/")
    page.evaluate("document.fonts.ready")
    root = page.locator("html")
    expect(root).to_have_css("--a11y-scale", "1.4")
    expect(root).to_have_attribute("data-a11y-spacing", "wide")
    query = page.locator("#check-call code")
    expect(query).to_be_visible()
    expect(query).to_contain_text("GET /v1/receipts?permit_id=")
    # Clipping can hide part of the query without widening the page.
    assert query.evaluate(
        """el => [...el.getClientRects()].every(
            rect => rect.left >= 0 && rect.right <= innerWidth
        )"""
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    section = page.locator(".demo-key-next")
    assert section.evaluate("el => el.scrollWidth <= el.clientWidth")
    commands = page.locator("#demo-command-block")
    assert commands.evaluate("el => el.scrollWidth > el.clientWidth")


def test_demo_copy_controls_use_the_high_contrast_palette(page):
    page.add_init_script(
        'localStorage.setItem("amw-a11y", JSON.stringify({contrast: true}))'
    )
    page.goto(ORIGIN + "/demo-key/")
    expect(page.locator("#demo-key-fallback")).to_be_hidden()
    expect(page.locator("#get-demo-key")).to_be_visible()
    # Test the actual controls in their enabled state without minting a key.
    page.locator("#demo-key-result").evaluate("el => el.hidden = false")
    page.locator("#copy-demo-commands").evaluate("el => el.disabled = false")
    for target in ["#copy-demo-key", "#copy-demo-commands"]:
        button = page.locator(target)
        page.mouse.move(0, 0)
        button.focus()
        expect(button).to_have_css("background-color", "rgb(0, 0, 0)")
        expect(button).to_have_css("color", "rgb(255, 255, 255)")
        button.hover()
        expect(button).to_have_css("background-color", "rgb(0, 0, 0)")
        expect(button).to_have_css("color", "rgb(255, 230, 128)")


@pytest.mark.parametrize(
    ("path", "button", "fallback"),
    [
        ("/", "#home-key-trigger", "#home-key-error"),
        ("/demo-key/", "#get-demo-key", "main"),
        ("/try/", "#get-try-key", "main"),
    ],
)
def test_unavailable_demo_links_to_existing_proof_without_issuing_again(
    page, path, button, fallback
):
    requests = []

    def unavailable(route):
        requests.append(route.request.method)
        route.fulfill(
            status=503, headers={"Access-Control-Allow-Origin": ORIGIN}, body=""
        )

    page.route(ISSUE, unavailable)
    page.goto(ORIGIN + path)
    page.locator(button).click()
    expect(page.locator(fallback)).to_be_visible()
    expect(
        page.get_by_role("status").filter(has_text="published sample offline")
    ).to_be_visible()
    link = page.locator(fallback).get_by_role(
        "link", name="Verify the published sample offline"
    )
    link.click()
    expect(page).to_have_url(ORIGIN + "/proof/")
    expect(page.locator("[data-proof-status]").first).to_have_text("artifacts loaded")
    assert requests == ["POST"]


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


def test_proof_without_javascript_shows_the_published_sample(browser, output):
    proof = output / "proof"
    bundle = json.loads((proof / "receipt.json").read_text(encoding="utf-8"))
    claims = json.loads(bundle["signing_input"])
    page = browser.new_page(java_script_enabled=False, offline=True)
    try:
        page.set_content((proof / "index.html").read_text(encoding="utf-8"))
        expect(page.locator("[data-proof-status]")).to_have_text("sample")
        expect(page.locator("[data-proof-message]")).to_contain_text("offline verifier")
        fields = page.locator("[data-proof-field]")
        expect(fields).to_have_count(8)
        for field in fields.all():
            name = field.get_attribute("data-proof-field")
            expect(field).to_have_text(str(claims[name]))
        expect(page.locator("a[download]")).to_have_count(4)
    finally:
        page.close()


def test_docs_skip_navigation_and_reflow(page):
    page.goto(ORIGIN + "/docs/three-minute-quickstart/")
    page.evaluate("document.fonts.ready")
    sidebar = page.locator(".docs-sidebar details")
    expect(sidebar).to_have_js_property("open", False)
    expect(page.locator("article h1")).to_be_in_viewport()
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    expect(page.locator("#docs-content")).to_be_focused()
    for name in (
        "Verify a published sample offline",
        "run a local demo",
        "check its outcome",
        "the demo key page",
    ):
        page.keyboard.press("Tab")
        expect(
            page.locator("article").get_by_role("link", name=name, exact=True)
        ).to_be_focused()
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


@pytest.mark.parametrize(
    "path, width, height, selector",
    [
        ("/demo-key/", 1024, 800, ".footer-directory"),
        ("/pilot/", 320, 640, ".pilot-links"),
    ],
)
def test_contact_email_stays_in_its_column_at_large_text_size(
    page, path, width, height, selector
):
    page.set_viewport_size({"width": width, "height": height})
    page.add_init_script(
        'localStorage.setItem("amw-a11y", JSON.stringify({scale: 1.4, spacing: true}))'
    )
    page.goto(ORIGIN + path)
    page.evaluate("document.fonts.ready")
    email = page.locator(f'{selector} a[href^="mailto:"]:not(.button)')
    expect(email).to_be_visible()
    assert email.evaluate("el => el.offsetWidth <= el.parentElement.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_settings_never_cover_focus_outside_the_panel(page):
    page.set_viewport_size({"width": 320, "height": 548})
    page.goto(ORIGIN + "/")
    toggle = page.get_by_role("button", name="Accessibility options")
    toggle.click()
    panel = page.locator("#amw-a11y-panel")
    expect(panel).to_be_visible()
    panel.locator("button").last.focus()
    for _ in range(3):
        page.keyboard.press("Tab")
        if not panel.is_visible():
            break
    expect(panel).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    page.keyboard.press("Escape")
    expect(toggle).to_be_focused()


def test_high_contrast_retry_and_evidence_badges(page):
    page.add_init_script(
        'localStorage.setItem("amw-a11y", JSON.stringify({contrast: true}))'
    )
    page.route(
        ISSUE,
        lambda route: route.fulfill(
            status=403, headers={"Access-Control-Allow-Origin": ORIGIN}, body=""
        ),
    )
    page.goto(ORIGIN + "/")
    page.locator("#home-key-trigger").click()
    for path, selector in [
        (None, "#home-key-retry"),
        ("/proof/", ".proof-col.replay .badge"),
        ("/compare/", ".proof-col.replay .badge"),
    ]:
        if path:
            page.goto(ORIGIN + path)
        label = page.locator(selector).first
        expect(label).to_be_visible()
        expect(label).to_have_css("background-color", "rgb(0, 0, 0)")
        expect(label).to_have_css("color", "rgb(255, 255, 255)")
