"""Test the production build in a local browser without contacting external services."""

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from check_site_links import check_site_links
from playwright.sync_api import expect, sync_playwright

SITE = Path(__file__).resolve().parent
ORIGIN = "https://www.agentmiddleware.dev"
ISSUE = "https://api.agentmiddleware.dev/v1/demo/keys"
# The homepage's approved Botpress embed: the only external scripts any page
# may load. The smoke test serves local stubs for them, like every other
# asset, so a run never contacts Botpress.
BOTPRESS_SCRIPTS = {
        "https://cdn.botpress.cloud/webchat/v3.7/inject.js",
        "https://files.bpcontent.cloud/2025/08/20/22/20250820224742-U4AVK59V.js",
}


@pytest.fixture(scope="module")
def output(tmp_path_factory):
    target = tmp_path_factory.mktemp("browser") / "dist"
    subprocess.run(
        [sys.executable, str(SITE / "build_site.py"), "--output", str(target)],
        env={
            # Use pytest's build root so the output guard resolves the same path on macOS.
            "TMPDIR": str(target.parent),
            "PUBLIC_DISPLAY_NAME": "AMW build validation",
            "PUBLIC_CONTACT_EMAIL": "build-validation@agentmiddleware.dev",
        },
        check=True,
    )
    return target


def test_site_references(output):
    errors = check_site_links(output)
    assert not errors, "\n".join(errors)


def assert_only_static_requests(requests):
    # Browsers can finish loading the icon or a font after an interaction starts.
    assets = {ORIGIN + "/favicon.svg"}
    assets.update(
        ORIGIN + "/fonts/" + font.name for font in (SITE / "fonts").glob("*.woff2")
    )
    for request in requests:
        assert request.method == "GET"
        assert request.url in assets


def press_tab(page, *, reverse=False):
    # Option-Tab includes links and buttons in macOS WebKit's focus order.
    mac_webkit = (
        sys.platform == "darwin" and page.context.browser.browser_type.name == "webkit"
    )
    key = "Alt+Tab" if mac_webkit else "Tab"
    page.keyboard.press(("Shift+" if reverse else "") + key)


@pytest.fixture(scope="module")
def browser():
    engine = os.getenv("AMW_SITE_BROWSER", "chromium")
    if engine not in {"chromium", "firefox", "webkit"}:
        pytest.fail("AMW_SITE_BROWSER must be chromium, firefox or webkit")
    with sync_playwright() as playwright:
        options = {}
        if engine == "chromium" and os.getenv("CHROMIUM_EXECUTABLE_PATH"):
            options["executable_path"] = os.environ["CHROMIUM_EXECUTABLE_PATH"]
        instance = getattr(playwright, engine).launch(**options)
        yield instance
        instance.close()


@pytest.fixture
def page(browser, output, request):
    headers = json.loads((SITE / "vercel.json").read_text())["headers"]
    rules = {
        rule["source"]: {entry["key"]: entry["value"] for entry in rule["headers"]}
        for rule in headers
    }
    # The homepage document is served under its own rule; every other path
    # takes the global rule. Fail loudly if a rule disappears, so the smoke
    # pages can never silently lose their security headers again.
    policies = {"/": rules["/"], "global": rules["/(.+)"]}
    assert all(policies.values())
    errors = []
    context = browser.new_context(
        viewport={"width": 390, "height": 844},
        service_workers="block",
        java_script_enabled=getattr(request, "param", True),
    )

    def serve(route):
        request = route.request
        if request.url in BOTPRESS_SCRIPTS:
            frame = request.frame
            if frame is not None and urlsplit(frame.url).path in ("", "/"):
                route.fulfill(
                    status=200, content_type="application/javascript", body=""
                )
                return
        if request.url.startswith(ORIGIN + "/") and request.method == "GET":
            path = urlsplit(request.url).path.lstrip("/")
            file = output / path
            if file.is_dir():
                file /= "index.html"
            if file.is_file() and file.resolve().is_relative_to(output):
                policy = policies["/"] if path == "" else policies["global"]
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


def test_ledger_statement_is_keyboard_accessible(page):
    page.goto(ORIGIN + "/")
    statement = page.get_by_role("region", name="The form of a gateway statement")
    expect(statement).to_have_attribute("tabindex", "0")
    statement.focus()
    expect(statement).to_be_focused()
    expect(statement.get_by_role("columnheader")).to_have_count(3)
    expect(statement).to_have_css("overflow-x", "auto")
    assert statement.evaluate("el => el.scrollWidth > el.clientWidth")
    expect(page.locator(".ledger-marker")).to_have_text(["§1", "§2", "§3"])
    expect(page.locator("#limits")).to_contain_text("delivery_uncertain")
    expect(page.locator(".ledger-colophon")).to_be_visible()


def test_ledger_compare_uses_the_high_contrast_palette(page):
    page.add_init_script(
        'localStorage.setItem("amw-a11y", JSON.stringify({contrast: true}))'
    )
    page.goto(ORIGIN + "/compare/")
    expect(page.locator(".ledger-marker")).to_have_text(["§1", "§2", "§3", "§4"])
    expect(page.locator(".ledger-colophon")).to_be_visible()
    retry = page.locator('.compare-actions a[href="/#retry-demo"]')
    expect(retry).to_have_css("color", "rgb(0, 0, 0)")
    expect(retry).to_have_css("background-color", "rgb(255, 210, 77)")
    retry.hover()
    expect(retry).to_have_css("background-color", "rgb(255, 230, 128)")
    row = page.locator("#compare-matrix tbody tr").nth(1)
    expect(row.get_by_role("rowheader")).to_have_css(
        "background-color", "rgb(11, 11, 18)"
    )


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


@pytest.mark.parametrize("width", [320, 1440])
@pytest.mark.parametrize("path, prefix", [("/demo-key/", "demo"), ("/try/", "try")])
def test_demo_credentials_start_masked_and_support_keyboard_copy(
    page, width, path, prefix
):
    page.set_viewport_size({"width": width, "height": 780})
    page.add_init_script(
        """localStorage.setItem("amw-a11y", JSON.stringify({scale: 1.4, spacing: true}));
        Object.defineProperty(navigator, "clipboard", {
          value: {writeText: async value => { window.copied = value; }}
        });"""
    )
    requests = []

    def issue(route):
        requests.append(route.request.method)
        route.fulfill(
            status=201,
            headers={"Access-Control-Allow-Origin": ORIGIN},
            json={
                "api_key": "test-key",
                "wallet_id": "test-wallet",
                "budget_credits": 1,
            },
        )

    page.route(ISSUE, issue)
    if prefix == "try":
        page.route(
            "**/functions/v1/amw-test-signup",
            lambda route: route.fulfill(
                status=201, headers={"Access-Control-Allow-Origin": ORIGIN}, json={}
            ),
        )
    page.goto(ORIGIN + path)
    page.locator(f"#get-{prefix}-key").click()
    expect(page.locator(f"#{prefix}-key-result")).to_be_visible()
    page.evaluate("document.fonts.ready")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for label, name, value in [
        ("API key", "API key", "test-key"),
        ("Wallet ID", "wallet ID", "test-wallet"),
    ]:
        field = page.get_by_label(label, exact=True)
        expect(field).to_have_attribute("type", "password")
        reveal = page.get_by_role("button", name="Reveal " + name)
        reveal.press("Enter")
        expect(field).to_have_attribute("type", "text")
        expect(field).to_have_value(value)
        page.get_by_role("button", name="Hide " + name).press("Space")
        expect(field).to_have_attribute("type", "password")
        page.get_by_role("button", name="Copy " + name).click()
        expect(field).to_have_attribute("type", "password")
        assert page.evaluate("window.copied") == value
        expect(page.locator("main")).not_to_contain_text(value)
    assert requests == ["POST"]


@pytest.mark.parametrize("width", [320, 1440])
def test_optional_pilot_links_follow_demo_progress(page, width):
    page.set_viewport_size({"width": width, "height": 820})
    signups = []
    cors = {"Access-Control-Allow-Origin": ORIGIN}
    page.route(
        ISSUE,
        lambda route: route.fulfill(
            status=201, headers=cors,
            json={"api_key": "test-key", "wallet_id": "test-wallet", "budget_credits": 1},
        ),
    )

    def signup(route):
        signups.append(route.request.post_data_json)
        route.fulfill(status=201, headers=cors, json={})

    page.route("**/functions/v1/amw-test-signup", signup)
    label = "Bring one tool to the Preview"
    page.goto(ORIGIN + "/try/")
    panel = page.locator("#try-key-result")
    expect(panel.get_by_role("link", name=label, include_hidden=True)).to_be_hidden()
    expect(page.get_by_label("Email (optional)")).to_have_value("")
    with page.expect_response("**/functions/v1/amw-test-signup"):
        page.get_by_role("button", name="Get a free test key").click()
    assert len(signups) == 1 and signups[0]["wallet_id"] == "test-wallet"
    assert "email" not in signups[0]
    primary = panel.get_by_role("link", name="Continue with the quickstart")
    secondary = panel.get_by_role("link", name=label)
    expect(primary).to_be_visible()
    expect(secondary).to_have_attribute("href", "/pilot/#brief")
    assert primary.bounding_box()["y"] < secondary.bounding_box()["y"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    secondary.click()
    expect(page).to_have_url(ORIGIN + "/pilot/#brief")
    expect(page.locator("#brief-title")).to_be_visible()

    page.goto(ORIGIN + "/docs/three-minute-quickstart/")
    docs_cta = page.locator("main").get_by_role("link", name=label)
    success = page.get_by_role("heading", name="What success looks like")
    assert success.bounding_box()["y"] < docs_cta.bounding_box()["y"]
    expect(docs_cta).to_have_attribute("href", "/pilot/#brief")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    docs_cta.click()
    expect(page).to_have_url(ORIGIN + "/pilot/#brief")
    expect(page.locator("#brief-title")).to_be_visible()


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
    for target in [
        "#reveal-demo-key",
        "#reveal-demo-wallet",
        "#copy-demo-key",
        "#copy-demo-wallet",
        "#copy-demo-commands",
    ]:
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
    expect(page.locator("[data-proof-status]").first).to_have_text("ready to verify")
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
    press_tab(page)
    expect(page.locator("#home-key-close")).to_be_focused()
    press_tab(page, reverse=True)
    expect(retry).to_be_focused()
    retry.click()
    expect(retry).to_be_disabled()
    assert requests == ["POST", "POST"]
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(trigger).to_be_focused()


@pytest.fixture
def retry_trace():
    proof = SITE / "proof"
    trace = json.loads((proof / "retry-trace.json").read_text(encoding="utf-8"))
    bundle = json.loads((proof / "replay/receipt.json").read_text(encoding="utf-8"))
    claims = json.loads(bundle["signing_input"])
    assert (
        trace["original"]["receipt_id"]
        == trace["retry"]["receipt_id"]
        == claims["receipt_id"]
    )
    for field in ("tool", "credits_charged", "created_at"):
        assert trace[field] == claims[field]
    return trace


@pytest.mark.parametrize("page", [False], indirect=True)
def test_payout_without_javascript_links_to_the_matching_receipt(page, retry_trace):
    page.goto(ORIGIN + "/#retry-demo")
    for link in ("#lab-proof", "#home-proof"):
        expect(page.locator(link)).to_have_attribute(
            "href", "/proof/replay/receipt.json"
        )
    expect(page.locator("#lab-action")).to_be_hidden()
    expect(page.locator("#lab-log")).to_have_attribute(
        "href", "/proof/retry-trace.json"
    )
    expect(page.locator("#lab-fresh")).to_be_hidden()


@pytest.mark.parametrize("width", [390, 1440])
def test_recorded_retry_recovers_one_receipt_and_checks_its_signature(
    page, retry_trace, width
):
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(ORIGIN + "/")
    action = page.locator("#lab-action")
    proof = page.locator("#lab-proof")
    receipt = retry_trace["original"]["receipt_id"]
    expect(action).to_contain_text("$" + retry_trace["amount_usd"])
    expect(page.locator("#lab-mode")).to_contain_text("Recorded")
    expect(page.locator("#lab-fresh")).to_be_hidden()
    for stage in ("original", "retry", "conflict"):
        action.click()
        expect(page.locator("#lab-console")).to_have_attribute("data-step", stage)
        expect(page.locator(".lab-counters")).to_be_visible()
        assert retry_trace[stage]["dispatches"] == retry_trace[stage]["debits"] == 1
        expect(page.locator("#lab-sends")).to_have_text("1")
        expect(page.locator("#lab-debits")).to_have_text("1")
        expect(page.locator("#lab-first")).to_have_text(receipt)
        if stage == "original":
            expect(page.locator("#lab-second")).to_have_text("Awaiting retry")
            expect(proof).to_be_hidden()
            expect(action).to_contain_text("Retry")
        else:
            expect(page.locator("#lab-second")).to_have_text(receipt)
            expect(proof).to_be_visible()
        if stage == "retry":
            expect(action).to_contain_text("$" + retry_trace["changed_amount_usd"])
    expect(page.locator("#lab-story")).to_contain_text(retry_trace["conflict"]["error"])

    proof.click()
    expect(page).to_have_url(ORIGIN + "/proof/?sample=replay#inspector")
    page.emulate_media(reduced_motion="reduce")
    status = page.locator("#proof-status")
    charge = page.locator('[data-proof-field="credits_charged"]')
    tamper = page.locator("#proof-tamper")
    expect(status).to_have_text("ready to verify")
    expect(page.locator('[data-proof-field="receipt_id"]')).to_have_text(receipt)
    expect(page.locator('[data-proof-field="tool"]')).to_have_text(retry_trace["tool"])
    expect(charge).to_have_text(retry_trace["credits_charged"])
    page.locator("#proof-verify").click()
    expect(status).to_have_text("signature valid")
    tamper.click()
    expect(status).to_have_text("signature invalid")
    expect(status).to_have_css("transition-property", "none")
    expect(status).to_have_css("color", "rgb(176, 40, 26)")
    expect(charge).not_to_have_text(retry_trace["credits_charged"])
    tamper.click()
    expect(status).to_have_text("signature valid")
    expect(status).to_have_css("color", "rgb(22, 101, 52)")
    expect(charge).to_have_text(retry_trace["credits_charged"])


def test_hero_starts_recording_and_reset_returns_focus(page, retry_trace):
    page.goto(ORIGIN + "/")
    page.locator("#see-retry").click()
    expect(page.locator("#lab-console")).to_have_attribute("data-step", "original")
    page.locator('[data-part="agent"]').click()
    expect(page.locator("#lab-part")).to_contain_text(retry_trace["request_key"])
    page.locator("#lab-reset").click()
    expect(page.locator("#lab-console")).to_have_attribute("data-step", "ready")
    expect(page.locator("#lab-part")).to_be_hidden()
    expect(page.locator(".lab-counters")).to_be_hidden()
    expect(page.locator("#lab-action")).to_be_focused()


@pytest.mark.parametrize("timeout", [True, False], ids=["stalled", "reader-moved"])
def test_delayed_recording_preserves_the_readers_choice(page, retry_trace, timeout):
    page.emulate_media(reduced_motion="reduce")
    page.clock.install()
    pending = []
    log = ORIGIN + "/proof/retry-trace.json"
    page.route(log, lambda route: pending.append(route))
    with page.expect_request(log):
        page.goto(ORIGIN + "/")
    console = page.locator("#lab-console")
    expect(console).to_have_attribute("aria-busy", "true")
    expect(page.locator("#lab-event")).to_contain_text("Loading")
    expect(page.locator("#lab-proof")).to_be_hidden()
    expect(page.locator("#lab-log")).to_be_hidden()
    page.locator("#see-retry").press("Enter")
    expect(page.locator("#retry-demo")).to_be_focused()
    if timeout:
        page.clock.fast_forward(11000)
        expect(console).to_have_attribute("data-step", "unavailable")
        expect(page.locator("#lab-proof")).to_be_focused()
        expect(page.locator("#lab-proof")).to_be_in_viewport()
        expect(page.locator("#lab-proof")).to_have_attribute(
            "href", "/proof/?sample=replay#inspector"
        )
        expect(page.locator("#lab-action")).to_be_hidden()
    else:
        page.locator("#home-proof").focus()
        pending[0].fulfill(json=retry_trace)
        expect(console).to_have_attribute("data-step", "original")
        expect(page.locator("#home-proof")).to_be_focused()
    assert console.get_attribute("aria-busy") is None
    assert len(pending) == 1


def test_stalled_local_run_is_never_resubmitted(page, output):
    # Route all preview traffic to the build fixture, including the fake runner.
    local = "http://127.0.0.1:8744"
    pending = []

    def preview(route):
        request = route.request
        if request.url == local + "/_local/health":
            return route.fulfill(json={"sandbox": True})
        if request.url == local + "/_local/retry":
            pending.append(route)
            return
        assert request.method == "GET"
        file = output / urlsplit(request.url).path.lstrip("/")
        assert file.resolve().is_relative_to(output)
        route.fulfill(path=file / "index.html" if file.is_dir() else file)

    page.route(local + "/**", preview)
    page.clock.install()
    page.goto(local + "/")
    page.locator("#lab-action").click()
    page.locator("#lab-action").click()
    first = page.locator("#lab-first").text_content()
    fresh = page.locator("#lab-fresh")
    with page.expect_request(local + "/_local/retry"):
        fresh.press("Enter")
    expect(fresh).to_have_attribute("aria-disabled", "true")
    fresh.press("Enter")
    expect(page.locator("#lab-action")).to_be_disabled()
    page.clock.fast_forward(41000)
    expect(page.locator("#lab-notice")).to_contain_text("Fresh run unavailable")
    expect(page.locator("#lab-action")).to_be_enabled()
    expect(fresh).to_be_enabled()
    expect(page.locator("#lab-console")).to_have_attribute("data-step", "retry")
    expect(page.locator("#lab-first")).to_have_text(first)
    page.clock.fast_forward(41000)
    assert [route.request.method for route in pending] == ["POST"]


@pytest.mark.parametrize("width,height,enlarged", [(375, 667, False), (320, 568, True)])
def test_retry_guidance_keeps_the_decision_and_matching_proof_in_view(
    page, retry_trace, width, height, enlarged
):
    page.set_viewport_size({"width": width, "height": height})
    if enlarged:
        page.emulate_media(reduced_motion="reduce")
        page.add_init_script(
            'localStorage.setItem("amw-a11y", JSON.stringify({scale: 1.4}))'
        )
    page.goto(ORIGIN + "/")
    page.evaluate("document.fonts.ready")
    if enlarged:
        expect(page.locator("html")).to_have_css("--a11y-scale", "1.4")

    console = page.locator("#lab-console")
    mode = page.locator("#lab-mode")
    action = page.locator("#lab-action")
    guide = page.locator("#lab-uncertain")
    proof = page.locator("#lab-proof")
    receipt = retry_trace["original"]["receipt_id"]

    def expect_decision(stage, primary):
        expect(console).to_have_attribute("data-step", stage)
        expect(primary).to_be_focused()
        for element in (
            mode,
            page.locator("#lab-event"),
            page.locator("#lab-story"),
            primary,
        ):
            expect(element).to_be_in_viewport(ratio=1)

    # Keyboard navigation avoids an incidental scroll from clicking an offscreen control.
    expect(action).to_be_visible()
    page.locator("#see-retry").press("Enter")
    expect_decision("original", action)
    expect(mode).to_contain_text("Recorded")
    primary_color = action.evaluate("node => getComputedStyle(node).color")
    expect(guide).to_be_in_viewport(ratio=1)
    press_tab(page)
    expect(guide).to_be_focused()
    page.keyboard.press("Enter")
    expect_decision("uncertain", action)
    expect(mode).to_contain_text("Guidance")
    expect(page.locator("#lab-story")).to_contain_text("provider")
    expect(page.locator("#lab-story")).to_contain_text("new key")
    expect(page.locator(".lab-counters")).to_be_hidden()
    expect(proof).to_be_hidden()
    expect(page.locator("#lab-log")).to_be_hidden()
    expect(guide).to_be_hidden()
    expect(console.locator("[data-part]:disabled")).to_have_count(3)

    page.keyboard.press("Enter")
    expect_decision("original", action)
    expect(mode).to_contain_text("Recorded")
    expect(console.locator("[data-part]:enabled")).to_have_count(3)
    expect(page.locator("#lab-log")).to_be_visible()
    expect(page.locator("#lab-first")).to_have_text(receipt)
    expect(page.locator("#lab-second")).to_have_text("Awaiting retry")
    page.keyboard.press("Enter")
    expect_decision("retry", proof)
    expect(proof).to_have_css("color", primary_color)
    expect(page.locator("#lab-second")).to_have_text(receipt)
    inspector = ORIGIN + "/proof/?sample=replay#inspector"
    expect(page.locator("#home-proof")).to_have_js_property("href", inspector)
    page.keyboard.press("Enter")
    expect(page).to_have_url(inspector)
    expect(page.locator('[data-proof-field="receipt_id"]')).to_have_text(receipt)
    page.evaluate("document.fonts.ready")
    verify = page.locator("#proof-verify")
    verify.press("Enter")
    expect(page.locator("#proof-status")).to_have_text("signature valid")
    expect(verify).to_be_focused()
    expect(verify).to_be_in_viewport(ratio=1)
    expect(page.locator(".inspection-verdict")).to_be_in_viewport(ratio=1)


def test_mismatched_trace_keeps_only_the_published_proof_available(page, retry_trace):
    # Both recorded IDs agree with each other but refer to a different receipt.
    other = json.loads((SITE / "proof/receipt.json").read_text(encoding="utf-8"))
    for stage in ("original", "retry"):
        retry_trace[stage]["receipt_id"] = other["receipt_id"]
    page.route(
        ORIGIN + "/proof/retry-trace.json",
        lambda route: route.fulfill(json=retry_trace),
    )
    page.goto(ORIGIN + "/")
    expect(page.locator("#lab-notice")).to_contain_text("could not be loaded")
    page.locator("#see-retry").press("Enter")
    expect(page.locator("#lab-proof")).to_be_focused()
    expect(page.locator("#lab-proof")).to_be_in_viewport(ratio=1)
    expect(page.locator("#lab-log")).to_be_hidden()
    expect(page.locator("#lab-action")).to_be_hidden()
    expect(page.locator(".lab-counters")).to_be_hidden()
    page.locator("#lab-proof").click()
    expect(page.locator("#proof-status")).to_have_text("ready to verify")
    expect(page.locator('[data-proof-field="tool"]')).to_have_text(retry_trace["tool"])
    expect(page.locator("#trace-note")).to_contain_text("does not match")
    expect(page.locator("#trace-record")).to_be_hidden()
    expect(page.locator("#results-link")).to_be_hidden()
    page.locator("#proof-verify").click()
    expect(page.locator("#proof-status")).to_have_text("signature valid")


@pytest.mark.parametrize("width", [320, 878, 1366])
def test_retry_results_distinguish_observations_from_signed_fields(
    page, retry_trace, width
):
    page.set_viewport_size({"width": width, "height": 768})
    page.goto(ORIGIN + "/proof/?sample=replay#inspector")
    expect(page.locator("#results-link")).to_be_visible()
    expect(page.locator("#proof-status")).to_have_text("ready to verify")
    page.locator("#results-link").press("Enter")
    expect(page.locator("#retry-results")).to_be_focused()
    expect(page.locator("#trace-totals")).to_be_in_viewport()
    expect(page.locator("#trace-totals")).to_have_text("1 tool call. 1 AMW debit.")
    expect(page.locator("#trace-summary")).to_contain_text("unsigned test log")
    expect(page.locator("#trace-key")).to_have_text(retry_trace["request_key"])
    for step in ("original", "retry"):
        expect(page.locator("#trace-" + step)).to_have_text(
            retry_trace[step]["receipt_id"]
        )
    expect(page.locator("#trace-conflict")).to_have_text(
        retry_trace["conflict"]["error"]
    )
    expect(page.locator("#trace-change")).to_have_text(
        "$" + retry_trace["changed_amount_usd"]
    )
    page.locator("#trace-record summary").press("Enter")
    raw = page.locator("#trace-json")
    expect(raw).to_be_visible()
    assert json.loads(raw.text_content()) == retry_trace
    page.locator("#proof-tamper").click()
    expect(page.locator("#proof-status")).to_have_text("signature invalid")
    expect(page.locator("#previous-charge")).to_have_attribute("aria-hidden", "true")
    assert json.loads(raw.text_content()) == retry_trace
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.evaluate("sessionStorage.getItem('amw:latest-local-payout')") is None
    page.locator("#echo-sample").click()
    expect(page.locator("#proof-status")).to_have_text("ready to verify")
    expect(page.locator("#sample-label")).to_have_text("Historical echo")
    expect(page.locator("#trace-record")).to_be_hidden()
    expect(page.locator("#results-link")).to_be_hidden()
    expect(page.locator(".trace-links")).to_be_hidden()


@pytest.mark.parametrize(
    "target,width",
    [("retry-results", 390), ("retry-results", 1440), ("artifact-title", 390)],
)
def test_direct_proof_links_stay_in_place_as_results_arrive(
    page, retry_trace, target, width
):
    page.set_viewport_size({"width": width, "height": 844})
    page.emulate_media(reduced_motion="reduce")
    pending = []
    log = ORIGIN + "/proof/retry-trace.json"
    page.route(log, lambda route: pending.append(route))
    with page.expect_request(log):
        page.goto(ORIGIN + "/proof/?sample=replay#" + target)
    page.evaluate("document.fonts.ready")
    fragment = page.locator("#" + target)
    expect(fragment).to_be_focused()
    pending[0].fulfill(json=retry_trace)
    expect(page.locator("#trace-totals")).to_be_visible()
    expect(fragment).to_be_focused()
    if target == "retry-results":
        expect(page.locator("#trace-totals")).to_be_in_viewport(ratio=1)
        assert fragment.evaluate("""node => Math.abs(node.getBoundingClientRect().top -
            parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop)) < 2""")
        page.get_by_role("link", name="Reproduce locally").press("Enter")
        expect(page.locator("#reproduce-the-payout-locally")).to_be_in_viewport()
    else:
        expect(fragment).to_be_in_viewport(ratio=1)


def test_late_log_does_not_pull_a_reader_back_to_results(page, retry_trace):
    page.emulate_media(reduced_motion="reduce")
    pending = []
    log = ORIGIN + "/proof/retry-trace.json"
    page.route(log, lambda route: pending.append(route))
    with page.expect_request(log):
        page.goto(ORIGIN + "/proof/?sample=replay#retry-results")
    page.evaluate("document.fonts.ready")
    expect(page.locator("#retry-results")).to_be_focused()
    page.locator("#artifact-title").evaluate("el => el.scrollIntoView()")
    pending[0].fulfill(json=retry_trace)
    expect(page.locator("#trace-totals")).to_be_visible()
    expect(page.locator("#artifact-title")).to_be_in_viewport(ratio=1)
    expect(page.locator("#trace-totals")).not_to_be_in_viewport()


@pytest.mark.parametrize("timeout", [False, True], ids=["slow-keys", "timeout"])
def test_payout_downloads_wait_for_both_files(page, output, timeout):
    page.emulate_media(reduced_motion="reduce")
    page.clock.install()
    pending = []
    keys = ORIGIN + "/proof/replay/trust-keys.json"
    page.route(keys, lambda route: pending.append(route))
    with page.expect_request(keys):
        page.goto(ORIGIN + "/proof/?sample=replay#artifact-title")
    expect(page.locator("#offline-loading")).to_be_visible()
    expect(page.locator(".receipt-paper")).to_be_hidden()
    expect(page.locator(".artifact-downloads")).to_be_hidden()
    expect(page.locator(".offline-steps")).to_be_hidden()
    expect(page.locator("#your-receipt")).to_be_visible()
    receipt = page.locator(".artifact-downloads a").first
    if timeout:
        page.clock.fast_forward(11000)
        expect(page.locator("#offline-warning")).to_be_visible()
        expect(page.locator("#offline-sample")).to_have_text("Historical echo")
        expect(receipt).to_have_attribute("href", "/proof/receipt.json")
        expect(page.locator("#trace-record")).to_be_hidden()
    else:
        pending[0].fulfill(path=output / "proof/replay/trust-keys.json")
        expect(page.locator("#offline-sample")).to_have_text("Recorded payout")
        expect(receipt).to_have_attribute("href", "/proof/replay/receipt.json")
        expect(page.locator("#offline-warning")).to_be_hidden()
    expect(page.locator("#offline-loading")).to_be_hidden()
    receipt_id = page.locator('[data-proof-field="receipt_id"]')
    expect(receipt_id).to_have_css("transition-property", "none")
    expect(receipt_id).to_have_text(page.locator("#offline-id").text_content())
    expect(receipt).to_be_visible()
    expect(page.locator(".offline-steps")).to_be_visible()


@pytest.mark.parametrize("width", [390, 1440])
def test_proof_link_flows_with_the_text_and_wave_stays_unloaded(page, width):
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(ORIGIN + "/")
    page.evaluate("document.fonts.ready")
    proof = page.locator("#how-it-works #home-proof")
    expect(proof).to_have_attribute("href", "/proof/?sample=replay#inspector")
    expect(proof).to_be_visible()
    assert proof.evaluate("el => el.getClientRects().length <= 2")
    assert not page.evaluate(
        "performance.getEntriesByType('resource').some(r => new URL(r.name).pathname === '/wave.js')"
    )
    proof.click()
    expect(page.locator("[data-proof-status]").first).to_have_text("ready to verify")
    expect(page.locator("#sample-label")).to_have_text("Recorded payout")


@pytest.mark.parametrize("width", [320, 878, 1280])
def test_offline_commands_follow_the_selected_payout(page, width, retry_trace):
    page.set_viewport_size({"width": width, "height": 820})
    page.add_init_script("""
        window.copies = [];
        Object.defineProperty(navigator, "clipboard", {
            value: {writeText: async value => window.copies.push(value)}
        });
    """)
    page.goto(ORIGIN + "/proof/?sample=replay#artifact-title")
    expect(page.locator("#offline-sample")).to_have_text("Recorded payout")
    expect(page.locator("#offline-static")).to_be_hidden()
    expect(page.locator("#offline-id")).to_have_text(retry_trace["retry"]["receipt_id"])
    expect(page.locator("#replay-sample")).to_have_attribute("aria-current", "page")
    expect(page.locator("#offline-warning")).to_be_hidden()
    expect(page.locator("#local-sample")).to_be_hidden()
    offline = page.locator(".proof-offline")
    expect(offline).not_to_contain_text("api.thisisatest.tech")
    expect(page.locator(".hosted-check")).to_contain_text(
        "--expect-issuer https://api.thisisatest.tech"
    )
    expect(page.locator("#proof-check-command")).to_contain_text(
        "--expect-issuer http://sandbox"
    )
    expect(page.locator("#proof-download-command")).to_be_hidden()
    page.locator("#download-options summary").press("Enter")
    expect(page.locator("#proof-download-command")).to_be_visible()
    commands = page.locator("#proof-download-command").text_content()
    downloads = offline.locator("a[download]").evaluate_all(
        "links => links.map(a => a.href)"
    )
    assert len(downloads) == 4
    assert downloads[0] == ORIGIN + "/proof/replay/receipt.json"
    assert downloads[1] == ORIGIN + "/proof/replay/trust-keys.json"
    assert commands.splitlines() == ["curl -fsSLO " + url for url in downloads]
    assert page.evaluate("window.copies") == []
    page.locator("#copy-downloads").click()
    page.locator("#copy-check").click()
    assert page.evaluate("window.copies") == [
        commands,
        page.locator("#proof-check-command").text_content(),
    ]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for block in page.locator(".proof-offline pre, .hosted-check pre").all():
        assert block.evaluate("el => el.scrollWidth <= el.clientWidth")


def test_expired_payout_does_not_offer_echo_commands_as_payout(page):
    page.route(
        ORIGIN + "/proof/replay/receipt.json", lambda route: route.fulfill(status=404)
    )
    page.goto(ORIGIN + "/proof/?sample=replay#artifact-title")
    expect(page.locator("#offline-warning")).to_be_visible()
    expect(page.locator("#offline-sample")).to_have_text("Historical echo")
    expect(page.locator("#offline-id")).to_have_text(
        page.locator('[data-proof-field="receipt_id"]').text_content()
    )
    expect(page.locator("#copy-check")).to_be_hidden()
    expect(page.locator("#proof-check-command")).to_contain_text(
        "--expect-issuer https://api.thisisatest.tech"
    )


def test_proof_without_javascript_shows_the_published_sample(browser, output):
    proof = output / "proof"
    bundle = json.loads((proof / "receipt.json").read_text(encoding="utf-8"))
    claims = json.loads(bundle["signing_input"])
    page = browser.new_page(java_script_enabled=False, offline=True)
    try:
        page.set_content((proof / "index.html").read_text(encoding="utf-8"))
        expect(page.locator("[data-proof-status]")).to_have_text("sample")
        expect(page.locator("[data-proof-message]")).to_contain_text("offline verifier")
        expect(page.locator("#offline-static")).to_be_visible()
        expect(page.locator("#offline-static")).to_contain_text(
            "only the historical echo"
        )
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
    press_tab(page)
    page.keyboard.press("Enter")
    expect(page.locator("#docs-content")).to_be_focused()
    for name in (
        "Verify a published sample offline",
        "run a local demo",
        "check its outcome",
        "the demo key page",
    ):
        press_tab(page)
        expect(
            page.locator("article").get_by_role("link", name=name, exact=True)
        ).to_be_focused()
    press_tab(page)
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
        ("/pilot/", 320, 640, ".pilot-contact"),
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
        press_tab(page)
        if not panel.is_visible():
            break
    expect(panel).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    page.keyboard.press("Escape")
    expect(toggle).to_be_focused()


def _rendered_body_text(page):
    # inner_text reflects the rendered page: it skips hidden elements and
    # applies CSS text transforms, unlike the raw HTML or text extraction.
    return " ".join(page.inner_text("body").split()).casefold()


def test_homepage_renders_the_ledger_masthead_headline_and_table(page):
    # Regression guard for the Dec 2026 Ledger rollout: extraction tools
    # strip <header> content and reported this hero missing while it was
    # live. Only a rendered DOM check can prove the hero is served.
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(ORIGIN + "/")
    page.evaluate("document.fonts.ready")
    text = _rendered_body_text(page)
    assert "statement of guaranteed outcomes" in text
    assert "let agents retry safely." in text
    table = " ".join(page.locator(".ledger-table").inner_text().split()).casefold()
    entries = ["permit issued", "debit", "dispatch", "receipt issued"]
    positions = [table.index(entry) for entry in entries]
    assert positions == sorted(positions)


def test_compare_renders_the_ledger_annex_colophon(page):
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(ORIGIN + "/compare/")
    page.evaluate("document.fonts.ready")
    assert "annex to the statement of guaranteed outcomes" in _rendered_body_text(page)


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


@pytest.mark.parametrize(
    ("os_motion", "stored", "top", "base"),
    [
        ("no-preference", False, "0px -10px", "0px 8px"),
        ("no-preference", True, "none", "none"),
        ("reduce", False, "none", "none"),
    ],
)
def test_gateway_motion_on_hover(page, os_motion, stored, top, base):
    page.set_viewport_size({"width": 1440, "height": 900})
    page.emulate_media(reduced_motion=os_motion)
    if stored:
        page.add_init_script(
            'localStorage.setItem("amw-a11y", JSON.stringify({motion: true}))'
        )
    page.goto(ORIGIN + "/")
    diagram = page.locator(".gateway-diagram")
    diagram.hover()
    expect(diagram.locator(".tier-top")).to_have_css("translate", top)
    expect(diagram.locator(".tier-base")).to_have_css("translate", base)


@pytest.mark.parametrize("width", [320, 390, 768, 1050, 1440])
def test_homepage_reflows_with_large_text_and_mobile_menu(page, width):
    page.set_viewport_size({"width": width, "height": 800})
    page.add_init_script(
        'localStorage.setItem("amw-a11y", JSON.stringify({scale: 1.4, spacing: true}))'
    )
    page.goto(ORIGIN + "/")
    page.evaluate("document.fonts.ready")
    expect(page.locator(".gateway-diagram svg .tier-top")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    menu = page.get_by_role("button", name="Menu")
    if width <= 1050:
        expect(menu).to_be_visible()
        menu.focus()
        page.keyboard.press("Enter")
        expect(page.locator("#nav-links")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        press_tab(page)
        expect(page.get_by_role("link", name="How it works")).to_be_focused()
        page.keyboard.press("Escape")
        expect(menu).to_be_focused()
        expect(page.locator("#nav-links")).to_be_hidden()
        menu.click()
    page.get_by_role("link", name="How it works").click()
    expect(page.locator("#how-title")).to_be_in_viewport()
    expect(page.locator(".nav-toggle")).to_have_attribute("aria-expanded", "false")


@pytest.mark.parametrize(
    "page", [False, True], indirect=True, ids=["no-js", "enhanced"]
)
def test_retry_guide_and_pilot_intake(page):
    page.goto(ORIGIN + "/")
    summaries = page.locator("#how-it-works .retry-cases summary")
    expect(summaries).to_have_count(4)
    for summary in summaries.all():
        summary.focus()
        if not summary.evaluate("el => el.parentElement.open"):
            page.keyboard.press("Enter")
        expect(summary.locator("+ p")).to_be_visible()
    menu = page.get_by_role("button", name="Menu")
    if menu.is_visible():
        menu.click()
    pilot = page.locator(".site-nav .nav-agent")
    pilot.click()
    expect(page.locator("#pilot-title")).to_be_visible()
    expect(page.locator(".pilot-links .button-primary")).to_have_attribute(
        "href", page.locator(".footer-directory .button-primary").get_attribute("href")
    )
    href = page.locator(".pilot-links .button-primary").get_attribute("href")
    draft = parse_qs(urlsplit(href).query)["body"][0]
    initial, extra = draft.split("Optional details for scoping the pilot")
    assert "Do not include production secrets, credentials, or customer data" in initial
    questions = page.locator(".pilot-questions ol li").all_text_contents()
    assert len(questions) == 2
    assert all(question in initial for question in questions)
    assert "3." not in initial and all(f"{i}." in extra for i in (3, 4, 5))
    details = page.locator(".pilot-optional")
    expect(details.locator("ul")).to_be_hidden()
    details.locator("summary").press("Enter")
    expect(details.locator("ul")).to_be_visible()
    expect(details.locator("li")).to_have_count(3)
    if menu.is_visible():
        menu.click()
    expect(pilot).to_have_attribute("aria-current", "page")
    assert pilot.evaluate(
        "el => getComputedStyle(el).color !== getComputedStyle(el).backgroundColor"
    )


def test_mobile_accessibility_panel_returns_to_its_trigger(page):
    page.set_viewport_size({"width": 320, "height": 548})
    page.goto(ORIGIN + "/proof/")
    toggle = page.locator(".site-nav .amw-a11y-toggle")
    panel = page.locator("#amw-a11y-panel")
    toggle.press("Enter")
    expect(panel).to_be_focused()
    press_tab(page, reverse=True)
    expect(toggle).to_be_focused()
    expect(panel).to_be_hidden()
    toggle.press("Enter")
    press_tab(page)
    smaller = page.get_by_role("button", name="Decrease text size")
    expect(smaller).to_be_focused()
    press_tab(page)
    expect(page.get_by_role("button", name="Increase text size")).to_be_focused()
    press_tab(page, reverse=True)
    expect(smaller).to_be_focused()
    press_tab(page, reverse=True)
    expect(toggle).to_be_focused()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    press_tab(page)
    expect(page.get_by_role("button", name="Menu")).to_be_focused()


def test_demo_key_continues_to_commands_without_reissuing(page):
    requests = []

    def issue(route):
        requests.append(route.request.method)
        route.fulfill(
            status=201,
            headers={"Access-Control-Allow-Origin": ORIGIN},
            json={
                "api_key": "test-key",
                "wallet_id": "test-wallet",
                "budget_credits": 1,
            },
        )

    page.route(ISSUE, issue)
    page.goto(ORIGIN + "/")
    trigger = page.locator("#home-key-trigger")
    trigger.click()
    page.locator("#home-key-reveal").click()
    page.locator("#home-key-next").click()
    expect(page.get_by_role("dialog")).to_be_hidden()
    expect(page.locator("#quickstart")).to_be_focused()
    expect(page.locator("#setup-title")).to_be_in_viewport()
    expect(page.locator("#home-hero-python-copy")).to_be_enabled()
    expect(page.locator("#home-hero-python")).to_contain_text("YOUR_DEMO_KEY")
    trigger.click()
    expect(page.locator("#home-key-value")).to_have_attribute("type", "password")
    page.keyboard.press("Escape")
    setup = page.locator("#home-setup-key")
    expect(setup).to_have_text("View demo key")
    setup.click()
    expect(page.get_by_role("dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(setup).to_be_focused()
    assert requests == ["POST"]


def test_docs_search_keyboard_and_empty_results(page):
    page.set_viewport_size({"width": 320, "height": 700})
    page.goto(ORIGIN + "/docs/")
    page.evaluate("document.fonts.ready")
    search = page.get_by_role("searchbox", name="Search docs")
    status = page.locator("#docs-search-status")
    results = page.locator("#docs-results a")
    browse = page.locator(".docs-sidebar details")
    search.fill("reconciliation")
    expect(status).to_have_text("1 result")
    expect(results).to_contain_text("Pilot operational handbook")
    expect(browse).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    search.press("ArrowDown")
    expect(results.first).to_be_focused()
    page.keyboard.press("Escape")
    expect(search).to_be_focused()
    expect(search).to_have_value("")
    expect(results).to_have_count(0)
    expect(browse).to_be_visible()

    search.fill("no-such-guide-zqx")
    expect(status).to_contain_text("No matches")
    expect(results).to_have_count(0)
    page.locator("#docs-clear").click()
    expect(search).to_be_focused()
    expect(status).to_be_empty()
    expect(browse).to_be_visible()

    search.fill("reconciliation")
    search.press("Enter")
    expect(page).to_have_url(ORIGIN + "/docs/pilot-operations/")
    search.fill("three-minute quickstart")
    search.press("Enter")
    expect(page).to_have_url(ORIGIN + "/docs/three-minute-quickstart/")


@pytest.mark.parametrize(
    "page", [False, True], indirect=True, ids=["no-js", "enhanced"]
)
def test_docs_quickstart_keeps_commands_accessible(page, request):
    page.add_init_script(
        "Object.defineProperty(navigator, 'clipboard', {value: undefined})"
    )
    page.goto(ORIGIN + "/docs/")
    page.locator(".docs-start").click()
    expect(page).to_have_url(ORIGIN + "/docs/three-minute-quickstart/")
    snippet = page.locator(".docs-snippet").first
    pre = snippet.locator("pre")
    expect(pre).to_contain_text(ISSUE)
    copy = snippet.get_by_role("button")
    if request.node.callspec.params["page"]:
        expect(page.locator("#docs-search")).to_be_visible()
        copy.click()
        expect(pre).to_be_focused()
        assert page.evaluate("getSelection().toString()") == pre.text_content()
    else:
        expect(page.locator("#docs-search")).to_be_hidden()
        expect(copy).to_have_count(0)
        page.locator(".docs-sidebar summary").click()
        expect(page.locator(".docs-sidebar-home")).to_be_visible()


def test_compare_filters_match_headings_and_rows(page):
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(ORIGIN + "/compare/")
    against = page.locator("#compare-against")
    focus = page.locator("#compare-focus")
    table = page.locator("#compare-matrix")
    headers = table.get_by_role("columnheader")
    rows = table.locator("tbody tr:visible")
    expect(against).to_have_value("all")
    expect(focus).to_have_value("all")
    expect(headers).to_have_count(5)
    expect(rows).to_have_count(11)
    for option, topic, count in [
        ("audit", "evidence", 3),
        ("policy", "access", 3),
        ("library", "retry", 3),
        ("library", "fit", 2),
        ("all", "all", 11),
    ]:
        against.select_option(option)
        focus.select_option(topic)
        expect(rows).to_have_count(count)
        expect(headers).to_have_count(5 if option == "all" else 3)
        expect(table.get_by_role("cell")).to_have_count(
            count * (4 if option == "all" else 2)
        )
        if option != "all":
            expect(headers.last).to_have_attribute("data-option", option)
            expect(table.locator(f'tr[data-focus="{topic}"]:visible')).to_have_count(
                count
            )
        expect(page.locator("#compare-summary")).to_contain_text(
            f"{count} capabilities"
        )


def test_compare_compact_defaults_preserve_an_explicit_choice(page):
    page.set_viewport_size({"width": 320, "height": 700})
    page.goto(ORIGIN + "/compare/")
    page.evaluate("document.fonts.ready")
    against = page.locator("#compare-against")
    expect(against).to_have_value("policy")
    expect(page.locator("#compare-matrix").get_by_role("columnheader")).to_have_count(3)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator(".matrix-scroll").evaluate(
        "el => el.scrollWidth <= el.clientWidth"
    )
    page.set_viewport_size({"width": 1280, "height": 900})
    expect(against).to_have_value("all")
    against.select_option("audit")
    page.set_viewport_size({"width": 800, "height": 800})
    expect(against).to_have_value("audit")
    expect(page.locator('th[data-option="audit"]')).to_be_visible()


@pytest.mark.parametrize("page", [False], indirect=True)
def test_compare_without_js_exposes_the_complete_scrollable_table(page):
    page.set_viewport_size({"width": 320, "height": 700})
    # With scripts disabled, Firefox can leave the font promise pending.
    # Let the intercepted font requests finish before measuring the table.
    page.goto(ORIGIN + "/compare/", wait_until="networkidle")
    expect(page.locator("#provider-title")).to_have_text(
        "Is provider idempotency enough?"
    )
    expect(page.locator(".provider-options > div h3")).to_have_text(
        ["Use the provider alone", "Add Agent Middleware (AMW)"]
    )
    expect(page.locator("#provider-boundary")).to_contain_text(
        "check the result with the provider"
    )
    assert (
        page.locator("#provider-fit").bounding_box()["y"]
        < page.locator("#compare-matrix").bounding_box()["y"]
    )
    expect(page.locator("#compare-against")).to_be_hidden()
    expect(page.locator("#compare-focus")).to_be_hidden()
    region = page.locator(".matrix-scroll")
    expect(region).to_have_accessible_name("Compare capabilities")
    table = region.get_by_role("table", name="Compare capabilities")
    expect(table.get_by_role("columnheader")).to_have_count(5)
    expect(table.get_by_role("rowheader")).to_have_count(11)
    expect(table.get_by_role("cell")).to_have_count(44)
    expect(region).to_have_attribute("tabindex", "0")
    region.focus()
    expect(region).to_be_focused()
    expect(region).to_have_css("overflow-x", "auto")
    assert region.evaluate("el => el.scrollWidth > el.clientWidth")
    assert page.locator(".compare-closing pre").evaluate(
        "el => el.scrollWidth <= el.clientWidth"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("path", ["/docs/", "/compare/"])
def test_docs_and_compare_link_directly_to_the_retry_demo(page, path):
    page.goto(ORIGIN + path)
    page.locator('main a[href="/#retry-demo"]').click()
    expect(page).to_have_url(ORIGIN + "/#retry-demo")
    expect(page.locator("#lab-title")).to_be_in_viewport()
    expect(page.locator("#lab-action")).to_be_visible()


@pytest.mark.parametrize(
    "page", [False, True], indirect=True, ids=["no-js", "enhanced"]
)
def test_pilot_path_is_keyboard_accessible(page, request):
    page.goto(ORIGIN + "/pilot/")
    first = page.locator("#path-first")
    expect(first).to_be_checked()
    expect(page.locator("#first-call-note")).to_be_visible()
    first.focus()
    first.press("ArrowRight")
    expect(page.locator("#path-repeat")).to_be_checked()
    expect(page.locator("#first-call-note")).to_be_hidden()
    expect(page.locator("#repeat-call-note")).to_be_visible()
    expect(page.locator(".to-agent")).to_have_css("stroke", "rgb(255, 100, 26)")
    if not request.node.callspec.params["page"]:
        expect(page.locator("#pilot-copy")).to_be_hidden()
        expect(page.locator("#brief .pilot-questions ol li")).to_have_count(2)
        expect(page.locator("#brief .pilot-recipient")).to_be_visible()
        expect(page.locator("#brief .button-primary")).to_be_visible()
        expect(page.locator("#fit-example-load")).to_be_hidden()
        page.locator(".fit-example summary").click()
        expect(page.locator(".fit-example")).to_contain_text("$35 per duplicate")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_staging_check_separates_provider_evidence_from_gateway_results(page):
    page.emulate_media(reduced_motion="reduce")
    page.add_init_script("""
        window.copies = [];
        Object.defineProperty(navigator, "clipboard", {
            value: {writeText: async value => window.copies.push(value)}
        });
    """)
    page.goto(ORIGIN + "/proof/?sample=replay#retry-results")
    page.get_by_role("link", name="Check your staging results").press("Enter")
    expect(page.locator("#staging-check")).to_be_focused()
    expect(page.locator("#staging-title")).to_be_in_viewport(ratio=1)
    result = page.locator("#staging-result")
    copy = page.locator("#staging-copy")
    email = page.locator(".pilot-contact .button-primary")
    original = email.get_attribute("href")
    intake = page.locator("#staging-brief")
    expect(intake).to_be_hidden()
    requests = []
    page.on("request", lambda request: requests.append(request))
    expect(result).to_have_attribute("data-state", "empty")
    expect(copy).to_be_disabled()
    expect(page.locator('#staging-questions input[value=""]:checked')).to_have_count(5)
    for name in ("replay", "counts", "signature"):
        page.locator(f'input[name="{name}"][value="yes"]').check()
    expect(result).to_have_attribute("data-state", "partial")
    expect(page.locator("#staging-guidance")).to_contain_text("outcome")
    page.locator('input[name="outcome"][value="success"]').check()
    expect(page.locator("#staging-guidance")).to_contain_text("provider")
    page.locator('input[value="missing"]').check()
    expect(result).to_have_attribute("data-state", "unresolved")
    expect(page.locator("#staging-next")).to_be_visible()
    expect(intake).to_be_hidden()
    page.locator('input[name="provider"][value="none"]').check()
    expect(result).to_have_attribute("data-state", "review")
    expect(page.locator("#staging-guidance")).to_contain_text("did not happen")
    page.locator('input[value="one"]').check()
    expect(result).to_have_attribute("data-state", "consistent")
    expect(page.locator("#staging-next")).to_be_hidden()
    expect(intake).to_be_visible()
    intake.press("Enter")
    expect(page.locator("#brief")).to_be_focused()
    expect(page.locator("#brief-title")).to_be_in_viewport(ratio=1)
    copy.press("Enter")
    expect(page.locator("#staging-message")).to_have_text("Summary copied.")
    (summary,) = page.evaluate("window.copies")
    assert (
        "One matching effect" in summary and "Evidence agrees for this run" in summary
    )
    assert "Based on your answers only" in summary and "rcpt-" not in summary
    assert "5 of 5 answered" in summary and "Success" in summary
    assert "reconciliation" not in summary.lower() and "Stripe" not in summary
    page.locator('input[value="conflict"]').check()
    expect(result).to_have_attribute("data-state", "review")
    expect(page.locator("#staging-message")).to_be_empty()
    expect(intake).to_be_hidden()
    page.locator("#staging-reset").press("Enter")
    expect(result).to_have_attribute("data-state", "empty")
    expect(page.locator("#staging-questions input:checked").first).to_be_focused()
    expect(copy).to_be_disabled()
    expect(email).to_have_attribute("href", original)
    assert_only_static_requests(requests)


@pytest.mark.parametrize("width,scale", [(320, 1.4), (878, 1), (1440, 1)])
def test_uncertain_receipt_and_matching_provider_record_stay_separate(
    page, width, scale
):
    page.set_viewport_size({"width": width, "height": 680})
    page.emulate_media(reduced_motion="reduce")
    page.add_init_script(
        f'localStorage.setItem("amw-a11y", JSON.stringify({{scale: {scale}}}))'
    )
    page.add_init_script("""
        Object.defineProperty(navigator, "clipboard", {
            value: {writeText: async text => { window.summary = text; }}
        });
    """)
    page.goto(ORIGIN + "/pilot/#staging-check")
    page.evaluate("document.fonts.ready")
    questions = page.locator("#staging-questions")
    result = page.locator("#staging-result")
    progress = page.locator("#staging-progress")
    for name in ("replay", "counts", "signature"):
        questions.locator(f'input[name="{name}"][value="yes"]').check()
    questions.locator('input[value="one"]').press("Space")
    expect(result).to_have_attribute("data-state", "partial")
    expect(progress).to_have_text("4 of 5 answered")
    press_tab(page)
    expect(page.locator("#staging-view")).to_be_focused()
    page.keyboard.press("Enter")
    expect(result).to_be_focused()
    expect(page.locator("#staging-verdict")).to_be_in_viewport(ratio=1)
    page.locator("#staging-return").press("Enter")
    expect(questions.locator('input[name="outcome"][value=""]')).to_be_focused()
    expect(
        questions.locator("legend").filter(has_text="What outcome")
    ).to_be_in_viewport(ratio=1)
    questions.locator('input[value="uncertain"]').check()
    expect(result).to_have_attribute("data-state", "unresolved")
    expect(progress).to_have_text("5 of 5 answered")
    expect(page.locator("#staging-verdict")).to_contain_text("reconciliation")
    page.locator("#staging-copy").press("Enter")
    expect(page.locator("#staging-message")).to_have_text("Summary copied.")
    summary = page.evaluate("window.summary")
    assert "Delivery uncertain" in summary and "One matching effect" in summary
    assert "delivery_uncertain" in summary and "Evidence agrees" not in summary
    assert ORIGIN + "/docs/pilot-operations/#5-2-response-procedure" in summary
    questions.locator('input[value="duplicate"]').check()
    expect(result).to_have_attribute("data-state", "review")
    for issue in ("duplicate", "delivery_uncertain"):
        expect(page.locator("#staging-guidance")).to_contain_text(issue)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#staging-next").press("Enter")
    expect(page.locator('[id="5-2-response-procedure"]')).to_be_in_viewport()


@pytest.mark.parametrize("page", [False, True], indirect=True, ids=["no-js", "js"])
def test_stripe_case_is_a_reference_and_never_fills_the_checklist(page):
    page.set_viewport_size({"width": 320, "height": 720})
    page.goto(ORIGIN + "/pilot/#staging-check")
    case = page.locator("#stripe-evidence")
    case.locator("summary").press("Enter")
    expect(case.locator("code")).to_have_text(["success", "delivery_uncertain"])
    expect(case.get_by_role("link", name="Test report #579")).to_have_attribute(
        "href", "https://github.com/agentmiddleware/agent-middleware/pull/579"
    )
    expect(page.locator('#staging-questions input[value=""]:checked')).to_have_count(5)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    case.get_by_role("link", name="Reproduce the tests").press("Enter")
    expect(page.locator("#test-a-stripe-refund")).to_be_in_viewport()
    expect(page.locator("main")).to_contain_text("AMW_STRIPE_OUTCOME_PROOF=success")
    expect(page.locator("main")).to_contain_text("fc5579a")


def test_staging_summary_cannot_restore_cleared_answers(page):
    page.set_viewport_size({"width": 320, "height": 568})
    page.add_init_script("""
        localStorage.setItem("amw-a11y", JSON.stringify({scale: 1.4}));
        Object.defineProperty(navigator, "clipboard", {value: {
            writeText: () => new Promise((resolve, reject) => {window.deny = reject})
        }});
    """)
    page.goto(ORIGIN + "/pilot/#staging-check")
    page.locator('input[name="counts"][value="no"]').check()
    manual = page.locator("#staging-text")
    page.locator("#staging-copy").press("Enter")
    page.evaluate("window.deny()")
    expect(manual).to_be_focused()
    assert "Stop and review" in manual.input_value()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator('input[name="counts"][value="yes"]').check()
    expect(manual).to_be_hidden()
    expect(manual).to_have_value("")
    page.locator("#staging-copy").press("Enter")
    page.locator("#staging-reset").press("Enter")
    page.evaluate("window.deny()")
    expect(manual).to_be_hidden()
    expect(manual).to_have_value("")
    expect(page.locator("#staging-message")).to_be_empty()


@pytest.mark.parametrize("page", [False], indirect=True)
def test_staging_check_without_scripts_offers_manual_steps(page):
    page.goto(ORIGIN + "/pilot/#staging-check")
    expect(page.locator("#staging-manual")).to_contain_text("provider")
    expect(page.locator("#staging-questions")).to_be_hidden()
    expect(page.locator("#staging-result")).to_be_hidden()
    page.get_by_role("link", name="Open the pilot handbook").click()
    expect(page.locator('[id="3-6-acceptance-evidence-entry"]')).to_be_in_viewport()


def test_enlarged_fit_estimate_has_a_keyboard_return_path(page):
    page.set_viewport_size({"width": 320, "height": 568})
    page.emulate_media(reduced_motion="reduce")
    page.add_init_script(
        'localStorage.setItem("amw-a11y", JSON.stringify({scale: 1.4}))'
    )
    page.goto(ORIGIN + "/pilot/#economic-fit")
    view = page.locator("#fit-view")
    expect(view).to_be_hidden()
    page.locator("#fit-example-load").press("Enter")
    view.press("Enter")
    expect(page.locator("#fit-estimate")).to_be_focused()
    expect(page.locator("#fit-required")).to_be_in_viewport(ratio=1)
    press_tab(page)
    expect(page.locator("#fit-edit")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#fit-actions")).to_be_focused()
    expect(page.locator("#fit-actions")).to_be_in_viewport(ratio=1)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width", [320, 1280])
def test_fit_example_is_local_and_restores_visitor_inputs(page, width):
    page.set_viewport_size({"width": width, "height": 850})
    page.goto(ORIGIN + "/pilot/#economic-fit")
    load = page.locator("#fit-example-load")
    email = page.locator(".pilot-contact .button-primary")
    original = email.get_attribute("href")
    requests = []
    page.on("request", lambda request: requests.append(request))
    expect(page.locator("#fit-actions")).to_have_value("")
    expect(page.locator(".fit-dashboard")).to_be_hidden()
    page.locator("#fit-actions").fill("34567")
    load.click()
    expect(page.locator("#fit-avoided")).to_have_text("$4,000.00")
    expect(page.locator("#fit-current")).to_have_text("$5,000.00")
    expect(page.locator("#fit-required")).to_have_text("56%")
    expect(page.locator("#fit-remaining")).to_have_text("$1,000.00")
    expect(page.locator("[data-fit-guidance]")).to_contain_text("$35.00")
    expect(page.locator("[data-fit-next]")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#fit-rate").fill("0.01")
    expect(page.locator("#fit-required")).to_have_text("560%")
    expect(page.locator("[data-fit-guidance]")).to_contain_text(
        "cannot cover this cost"
    )
    expect(page.locator("[data-fit-guidance]")).to_contain_text("$350.00")
    expect(page.locator("[data-fit-alternative]")).to_be_visible()
    expect(page.locator("#fit-source")).to_have_text("Edited example")
    expect(email).to_have_attribute("href", original)
    load.click()
    expect(page.locator("#fit-actions")).to_have_value("34567")
    expect(page.locator("#fit-rate")).to_have_value("")
    expect(page.locator(".fit-dashboard")).to_be_hidden()
    page.locator("#fit-clear").click()
    expect(page.locator("#fit-actions")).to_be_focused()
    expect(page.locator("#fit-actions")).to_have_value("")
    assert_only_static_requests(requests)


def test_break_even_without_guessing_the_reduction(page):
    page.goto(ORIGIN + "/pilot/#economic-fit")
    page.locator("#fit-actions").fill("100000")
    page.locator("#fit-rate").fill("0.1")
    page.locator("#fit-loss").fill("50")
    expect(page.locator("#fit-current")).to_have_text("$5,000.00")
    expect(page.locator("#fit-break-even")).to_be_hidden()
    expect(page.locator("#fit-scenario")).to_be_hidden()
    page.locator("#fit-cost").fill("2800")
    expect(page.locator("#fit-required")).to_have_text("56%")
    expect(page.locator("#fit-scenario")).to_be_hidden()
    expect(page.locator("[data-fit-next]")).to_be_hidden()
    page.locator("#fit-reduction").fill("56")
    expect(page.locator("[data-fit-guidance]")).to_contain_text("equals monthly cost")
    page.locator("#fit-rate").fill("0")
    expect(page.locator("#fit-break-even")).to_be_hidden()


def test_calculator_names_each_invalid_percentage_and_keeps_focus(page):
    page.set_viewport_size({"width": 320, "height": 640})
    page.goto(ORIGIN + "/pilot/#economic-fit")
    page.locator("#fit-example-load").click()
    rate = page.locator("#fit-rate")
    reduction = page.locator("#fit-reduction")
    rate.fill("101")
    reduction.fill("-1")
    expect(reduction).to_be_focused()
    expect(page.locator(".fit-dashboard")).to_be_hidden()
    expect(page.locator(".fit-error:visible")).to_have_count(2)
    for key, label in [("rate", "Duplicate rate"), ("reduction", "Expected reduction")]:
        error = page.locator(f"#fit-{key}-error")
        expect(error).to_contain_text(label + " must be between 0% and 100%")
        expect(page.locator("[data-fit-guidance]")).to_contain_text(
            error.text_content()
        )
        assert (
            f"fit-{key}-error"
            in page.locator(f"#fit-{key}").get_attribute("aria-describedby").split()
        )
    assert "fit-rate-help" in rate.get_attribute("aria-describedby").split()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    reduction.fill("80")
    expect(page.locator("#fit-reduction-error")).to_be_hidden()
    expect(page.locator("#fit-rate-error")).to_be_visible()
    rate.fill("0.01")
    expect(rate).to_be_focused()
    expect(page.locator(".fit-error:visible")).to_have_count(0)
    expect(page.locator("#fit-required")).to_have_text("560%")
    page.locator("[data-fit-alternative] a").click()
    expect(page).to_have_url(ORIGIN + "/compare/#provider-fit")
    expect(page.locator("#provider-title")).to_be_in_viewport()


def test_fit_model_handles_invalid_zero_and_unknown_cost(page):
    page.goto(ORIGIN + "/pilot/#economic-fit")
    page.locator("#fit-example-load").click()
    page.locator("#fit-rate").fill("101")
    expect(page.locator("#fit-rate")).to_have_attribute("aria-invalid", "true")
    expect(page.locator(".fit-dashboard")).to_be_hidden()
    page.locator("#fit-rate").fill("0")
    expect(page.locator("#fit-avoided")).to_have_text("$0.00")
    expect(page.locator("[data-fit-guidance]")).to_contain_text("no avoided duplicates")
    page.locator("#fit-rate").fill("0.1")
    page.locator("#fit-cost").fill("")
    expect(page.locator("[data-fit-guidance]")).to_contain_text(
        "Add total monthly cost"
    )
    expect(page.locator("[data-fit-alternative]")).to_be_hidden()
    expect(page.locator("[data-fit-next]")).to_be_hidden()


@pytest.mark.parametrize("denied", [False, True], ids=["webmail", "manual"])
def test_pilot_draft_contains_only_the_fixed_prompts(page, denied):
    page.emulate_media(reduced_motion="reduce")
    page.add_init_script("""
        Object.defineProperty(navigator, "clipboard", {value: {
            writeText: async text => {
                if (window.denied) throw new Error("Clipboard disabled");
                window.copied = text;
            }
        }});
    """)
    page.goto(ORIGIN + "/pilot/#brief")
    page.evaluate("flag => {window.denied = flag}", denied)
    link = page.locator("#brief .button-primary")
    href = link.get_attribute("href")
    draft = parse_qs(urlsplit(href).query)
    expected = "Subject: " + draft["subject"][0] + "\n\n" + draft["body"][0]
    page.locator('input[name="outcome"][value="uncertain"]').check()
    page.locator("#fit-actions").fill("918273")
    page.evaluate("document.fonts.ready")
    requests = []
    page.on("request", lambda request: requests.append(request))
    copy = page.locator("#pilot-copy")
    copy.press("Enter")
    manual = page.locator("#pilot-copy-text")
    status = page.locator("#pilot-copy-message")
    if denied:
        expect(status).to_have_text("Select and copy the draft below.")
        expect(manual).to_be_focused()
        expect(manual).to_have_value(expected)
        assert manual.evaluate(
            "e => e.selectionStart === 0 && e.selectionEnd === e.value.length"
        )
        page.evaluate("window.denied = false")
        copy.press("Enter")
    expect(status).to_have_text("Draft copied.")
    assert page.evaluate("window.copied") == expected
    expect(manual).to_be_hidden()
    expect(manual).to_have_value("")
    expect(link).to_have_attribute("href", href)
    assert page.url == ORIGIN + "/pilot/#brief"
    assert_only_static_requests(requests)


@pytest.mark.parametrize("width,scale", [(320, 1.4), (1440, 1)])
def test_pilot_fit_inputs_lead_directly_to_the_monthly_estimate(page, width, scale):
    page.set_viewport_size({"width": width, "height": 568})
    page.emulate_media(reduced_motion="reduce")
    page.add_init_script(
        f'localStorage.setItem("amw-a11y", JSON.stringify({{scale: {scale}}}))'
    )
    page.goto(ORIGIN + "/pilot/#economic-fit")
    page.evaluate("document.fonts.ready")
    for field, value in [
        ("actions", "100000"),
        ("rate", "0.1"),
        ("loss", "50"),
        ("cost", "2800"),
        ("reduction", "80"),
    ]:
        page.locator("#fit-" + field).fill(value)
    press_tab(page)
    result = page.get_by_role("region", name="Monthly estimate")
    expect(result).to_be_focused()
    expect(page.locator("#fit-required")).to_be_in_viewport(ratio=1)
    expect(result.get_by_role("status")).to_have_count(0)
    announcement = page.locator("#fit-announcement")
    expect(announcement).to_contain_text("$5,000.00")
    expect(announcement).to_contain_text("56%")
    expect(announcement).to_contain_text("$4,000.00")


@pytest.mark.skipif(
    not os.getenv("AMW_AXE_PATH"), reason="AMW_AXE_PATH needs a local axe.min.js"
)
def test_pilot_journey_accessibility_scan(page):
    page.emulate_media(reduced_motion="reduce")
    page.add_init_script(path=os.environ["AMW_AXE_PATH"])
    page.add_init_script(
        "Object.defineProperty(navigator, 'clipboard', {value: undefined})"
    )

    def scan(state):
        page.evaluate("document.fonts.ready")
        findings = page.evaluate("""async () => {
            const {violations} = await axe.run(document, {
                resultTypes: ["violations"],
                runOnly: {type: "tag", values: [
                    "wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"
                ]}
            });
            return violations.flatMap(rule => rule.nodes.map(node =>
                [rule.id, node.target, node.failureSummary]));
        }""")
        assert not findings, (state, findings)

    page.goto(ORIGIN + "/")
    expect(page.locator("#lab-action")).to_be_visible()
    scan("home")
    page.goto(ORIGIN + "/compare/")
    scan("compare")
    page.goto(ORIGIN + "/proof/?sample=replay#retry-results")
    expect(page.locator("#trace-totals")).to_be_visible()
    scan("replay")
    page.goto(ORIGIN + "/docs/put-a-refund-tool-behind-amw/#test-a-stripe-refund")
    scan("refund guide")
    page.goto(ORIGIN + "/pilot/#staging-check")
    scan("pilot")
    page.locator("#stripe-evidence summary").click()
    page.locator("#fit-example-load").click()
    page.locator('input[name="outcome"][value="uncertain"]').check()
    page.locator('input[name="provider"][value="one"]').check()
    page.locator("#pilot-copy").press("Enter")
    expect(page.locator("#pilot-copy-text")).to_be_visible()
    scan("expanded pilot and manual copy")


@pytest.mark.parametrize("target", ["pilot", "staging"])
def test_pilot_pointer_copy_failure_keeps_directions_in_view(page, target):
    page.set_viewport_size({"width": 320, "height": 568})
    page.emulate_media(reduced_motion="reduce")
    page.add_init_script("""
        localStorage.setItem("amw-a11y", JSON.stringify({scale: 1.4}));
        Object.defineProperty(navigator, "clipboard", {value: undefined});
    """)
    page.goto(ORIGIN + "/pilot/")
    page.evaluate("document.fonts.ready")
    if target == "staging":
        page.locator('input[name="counts"][value="no"]').check()
        message, manual = "#staging-message", "#staging-text"
    else:
        message, manual = "#pilot-copy-message", "#pilot-copy-text"
    copy = page.locator(f"#{target}-copy")
    copy.evaluate("el => el.scrollIntoView({block: 'end'})")
    copy.click()
    expect(page.locator(manual)).to_be_visible()
    expect(page.locator(message)).to_be_in_viewport(ratio=0.99, timeout=1500)
    expect(page.locator(manual)).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_pilot_clipboard_response_does_not_steal_focus_after_navigation(page):
    page.emulate_media(reduced_motion="reduce")
    page.add_init_script("""
        Object.defineProperty(navigator, "clipboard", {value: {
            writeText: () => new Promise((resolve, reject) => {window.deny = reject})
        }});
    """)
    page.goto(ORIGIN + "/pilot/#brief")
    button = page.locator("#pilot-copy")
    button.press("Enter")
    press_tab(page)
    recipient = page.locator("#brief .pilot-recipient")
    expect(recipient).to_be_focused()
    page.evaluate("window.deny()")
    expect(page.locator("#pilot-copy-text")).to_be_visible()
    expect(recipient).to_be_focused()
