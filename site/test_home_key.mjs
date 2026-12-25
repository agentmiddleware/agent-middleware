import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { checkIssuance } from "./demo-key-test-cases.mjs";
import { createContext, runInContext } from "node:vm";

const script = readFileSync(new URL("./home-key.js", import.meta.url), "utf8");
const clientScript = readFileSync(new URL("./demo-client.js", import.meta.url), "utf8");
const captureScript = readFileSync(new URL("./utm-capture.js", import.meta.url), "utf8");
const homeHtml = readFileSync(new URL("./index.html", import.meta.url), "utf8");
const heroCode = homeHtml.match(/<pre id="home-hero-python"[^>]*><code>([\s\S]*?)<\/code><\/pre>/);
assert.ok(heroCode, "hero Python command block must exist");
const heroTemplate = heroCode[1].replaceAll("&amp;", "&");

function makePage(fetchResponse, {
  copyFails = false, capture = true, search = "", referrer = "", session: stored = {},
  origin = "https://www.agentmiddleware.dev",
} = {}) {
  const ids = [
    "home-key-fallback", "home-copy-help", "home-setup-key", "home-setup-key-curl",
    "home-key-trigger", "home-key-panel", "home-key-close", "home-key-next", "home-key-status",
    "home-key-title", "home-key-result", "home-key-error",
    "home-key-value", "home-wallet-value", "home-key-reveal", "home-wallet-reveal",
    "home-key-copy", "home-wallet-copy", "home-key-copy-both", "home-key-budget",
    "home-key-retry", "home-key-demo", "home-key-email", "home-hero-python-copy",
    "home-hero-curl-copy", "home-hero-python", "home-hero-curl", "home-hero-copy-status",
  ];
  const elements = new Map(ids.map((id) => [id, {
    id,
    hidden: ["home-key-trigger", "home-setup-key", "home-hero-curl-copy", "home-hero-python-copy",
      "home-copy-help", "home-key-result", "home-key-error", "home-key-email"].includes(id),
    open: false,
    showModal() { this.open = true; },
    close() { this.open = false; },
    disabled: id === "home-hero-python-copy",
    textContent: id === "home-hero-python" ? heroTemplate :
      id === "home-hero-curl" ? "curl -fsS -X POST https://api.agentmiddleware.dev/v1/demo/keys" :
      id === "home-key-trigger" ? "Get a free demo key" : "",
    value: "",
    type: id === "home-key-value" || id === "home-wallet-value" ? "password" : "button",
    attributes: {},
    listeners: {},
    focusCount: 0,
    selectCount: 0,
    addEventListener(event, listener) { this.listeners[event] = listener; },
    setAttribute(name, value) { this.attributes[name] = value; },
    focus() { if (!this.disabled && !this.hidden) this.focusCount += 1; },
    select() { this.selectCount += 1; },
    set innerHTML(_) { throw new Error("API data must not be inserted as HTML"); },
  }]));
  const requests = [];
  const copies = [];
  const session = new Map(Object.entries(stored));
  const forbidden = () => { throw new Error("key must not be stored or logged"); };
  const context = createContext({
    AbortController, Date, setTimeout, clearTimeout,
    document: {
      referrer,
      getElementById(id) { return elements.get(id); },
      set cookie(_) { forbidden(); },
    },
    location: new URL(search, origin),
    URL,
    URLSearchParams,
    async fetch(url, options) {
      requests.push([url, options]);
      return fetchResponse(options);
    },
    navigator: {
      clipboard: {
        async writeText(value) {
          if (copyFails) throw new Error("clipboard blocked");
          copies.push(value);
        },
      },
    },
    localStorage: { getItem: forbidden, setItem: forbidden },
    sessionStorage: {
      getItem(key) { return session.has(key) ? session.get(key) : null; },
      setItem(key, value) { session.set(key, String(value)); },
    },
    console: { log: forbidden, warn: forbidden, error: forbidden, info: forbidden, debug: forbidden, table: forbidden },
    window: { va: forbidden },
  });
  if (capture) runInContext(captureScript, context, { filename: "utm-capture.js" });
  runInContext(clientScript, context, { filename: "demo-client.js" });
  runInContext(script, context, { filename: "home-key.js" });
  return {
    elements,
    requests,
    copies,
    session,
    async click(id) {
      const element = elements.get(id);
      if (element.disabled || element.hidden) return;
      return element.listeners.click({ currentTarget: element });
    },
  };
}

function issuedResponse(apiKey = "b2a_" + "test", walletId = "agt-test", credits = "1000") {
  return {
    status: 201,
    async json() {
      return { api_key: apiKey, wallet_id: walletId, budget_credits: credits };
    },
  };
}

checkIssuance(makePage, {
  trigger: "home-key-trigger", retry: "home-key-retry", status: "home-key-status", result: "home-key-result",
});

test("local previews route both key links to the live page and keep curl copy available", async () => {
  for (const hostname of ["127.0.0.1", "localhost"]) {
    for (const port of [8743, 8744]) {
      const page = makePage(() => assert.fail("preview must not issue keys"), {
        origin: `http://${hostname}:${port}`,
      });
      const get = (id) => page.elements.get(id);
      for (const id of ["home-key-fallback", "home-setup-key-curl"]) {
        const link = get(id);
        assert.equal(link.hidden, false);
        assert.equal(link.href, "https://www.agentmiddleware.dev/demo-key/");
        assert.equal(link.target, "_blank");
        assert.equal(link.rel, "noopener noreferrer");
        assert.match(link.textContent, /Get a demo key/);
        assert.match(link.attributes["aria-label"], /live site/);
      }
      for (const id of ["home-key-trigger", "home-setup-key", "home-hero-python-copy", "home-copy-help"]) {
        assert.equal(get(id).hidden, true);
      }
      await page.click("home-hero-curl-copy");
      assert.deepEqual(page.copies, [get("home-hero-curl").textContent]);
      assert.equal(page.requests.length, 0);
    }
  }
});

test("inline issuance remains active outside the designated local previews", async () => {
  for (const origin of ["https://www.agentmiddleware.dev", "https://www.agentmiddleware.dev:8743", "http://localhost:8000"]) {
    const page = makePage(() => issuedResponse(), { origin });
    assert.equal(page.elements.get("home-key-fallback").hidden, true);
    assert.equal(page.elements.get("home-setup-key-curl").hidden, true);
    await page.click("home-setup-key");
    assert.equal(page.requests.length, 1);
    assert.equal(page.elements.get("home-key-panel").open, true);
  }
});

test("hero Python copy requires an issued demo key and wallet", async () => {
  assert.match(heroTemplate, /export AMW_API_KEY='YOUR_DEMO_KEY'\nexport AMW_WALLET_ID='YOUR_WALLET_ID'\npython examples\/permit_echo_retry\.py$/);
  assert.match(homeHtml, /id="home-hero-python-copy"[^>]*disabled/);
  assert.equal(homeHtml.match(/git clone https:\/\/github.com\/agentmiddleware\/amw-demo\.git/g)?.length, 1);
  assert.match(homeHtml, /class="hero-v2-tab"><code>curl<\/code><\/span>/);
  assert.match(homeHtml, /<pre id="home-hero-curl"[^>]*><code>curl -fsS -X POST https:\/\/api\.agentmiddleware\.dev\/v1\/demo\/keys<\/code><\/pre>/);
  assert.match(homeHtml, /id="home-hero-curl-copy"[^>]*aria-label="Copy curl command"/);
  assert.doesNotMatch(homeHtml, /curl<\/code><span>coming soon<\/span>/);
  assert.doesNotMatch(homeHtml, /id="home-quickstart-code"|id="home-copy-quickstart"/);
  const page = makePage(() => { throw new Error("unexpected key request"); });
  await page.click("home-hero-python-copy");
  await page.click("home-hero-curl-copy");
  assert.deepEqual(page.copies, [
    "curl -fsS -X POST https://api.agentmiddleware.dev/v1/demo/keys",
  ]);
  assert.equal(page.elements.get("home-hero-copy-status").textContent, "Commands copied.");
  assert.equal(page.requests.length, 0);
});

test("homepage HTML does not hard-code receipt IDs", () => {
  assert.doesNotMatch(homeHtml, /hero-v2-output|Recorded local run/);
  assert.doesNotMatch(homeHtml, /rcpt-[0-9a-f]{16}/);
  assert.equal(homeHtml.match(/<h1\b/g)?.length, 1);
  assert.doesNotMatch(homeHtml, /rcpt-[0-9a-z]+\u2026/);
  assert.ok(homeHtml.includes("<h1>Let agents retry safely.</h1>"));
  assert.ok(homeHtml.includes('<p class="ledger-lede"><strong>AMW is a gateway that sits in front of an MCP tool.</strong> AMW is also called Agent Middleware and Agent Middleware API. It is not the middleware feature in LangChain or Microsoft Agent Framework.</p>'));
  assert.ok(homeHtml.includes("For developers whose AI agents call real tools and APIs, and who need every call permitted, logged and safe to retry."));
  assert.ok(homeHtml.includes('<h2 id="guarantee-title">At most one gateway dispatch and debit <em>per accepted key.</em></h2>'));
  assert.ok(homeHtml.includes("<dt>Provider outcome</dt><dd>Not tested</dd>"));
  assert.doesNotMatch(homeHtml, /never recorded values/);
  assert.ok(homeHtml.includes('<p class="ledger-footnote">The table shows the receipt format. The demo below replays a recorded sandbox payout.</p>'));
  assert.match(homeHtml, /Some requests can be refused before a signed receipt is available\./);
  assert.doesNotMatch(homeHtml, /127-call stress run|Summary of the Dec 15 stress run|Never a duplicate charge/);
  assert.match(homeHtml, /hero-v2-audience">[^<]*completed call with the same key and payload[^<]*without another tool call or AMW debit/);
  assert.match(homeHtml, /id="demo-options">The payout demo needs no key\. Demo keys are for the hosted echo tool/);
  assert.match(homeHtml, /creates a permit for <code>partner\.echo<\/code>/);
  assert.match(homeHtml, /delivery_uncertain[\s\S]*?Check the tool directly/);
  assert.doesNotMatch(homeHtml, /Same receipt\. The tool did not run again\.|order-123/);
  assert.match(homeHtml, /at most one gateway dispatch and one debit/);
  assert.match(homeHtml, /same key and payload to retrieve the finalized receipt/);
  assert.doesNotMatch(homeHtml, /rcpt-9daf745e477d45ab/);
  assert.doesNotMatch(homeHtml, /trust-plane-echo|Each action runs once/);
  assert.doesNotMatch(homeHtml, /rcpt_[A-Za-z0-9]+/);
});

test("issuance keeps placeholders visible and fills the quickstart only on copy", async () => {
  let resolveResponse;
  const page = makePage(() => new Promise((resolve) => { resolveResponse = resolve; }));
  const get = (id) => page.elements.get(id);
  assert.equal(get("home-key-trigger").hidden, false);
  assert.equal(get("home-key-panel").open, false);
  assert.equal(get("home-hero-python-copy").disabled, true);
  assert.equal(page.requests.length, 0);

  const pending = page.click("home-key-trigger");
  assert.equal(get("home-key-panel").open, true);
  assert.equal(get("home-key-trigger").disabled, false);
  assert.equal(get("home-key-trigger").textContent, "Getting your key");
  assert.equal(get("home-key-status").textContent, "Getting your key");
  await get("home-key-retry").listeners.click();
  assert.equal(page.requests.length, 1);
  const [url, request] = page.requests[0];
  assert.equal(url, "https://api.agentmiddleware.dev/v1/demo/keys");
  assert.equal(request.method, "POST");
  assert.equal(request.credentials, "omit");
  assert.deepEqual(Object.keys(request).sort(), ["credentials", "method", "signal"]);

  const key = "b2a_test_'$&<img>";
  resolveResponse(issuedResponse(key, "agt-test", "1000"));
  await pending;
  assert.equal(get("home-key-title").textContent, "Your demo key is ready");
  assert.equal(get("home-key-status").textContent, "Your demo key is ready");
  assert.equal(get("home-key-close").focusCount, 1);
  assert.equal(get("home-key-result").hidden, false);
  assert.equal(get("home-key-error").hidden, true);
  assert.equal(get("home-key-value").type, "password");
  assert.equal(get("home-wallet-value").type, "password");
  assert.equal(get("home-key-value").value, key);
  assert.equal(get("home-wallet-value").value, "agt-test");
  assert.equal(get("home-key-budget").textContent, "1000");
  assert.equal(get("home-hero-python-copy").disabled, false);
  assert.equal(get("home-hero-python").textContent, heroTemplate);
  await page.click("home-key-close");
  assert.equal(get("home-hero-python").textContent, heroTemplate);
  await page.click("home-hero-python-copy");
  assert.equal(page.copies[0],
    heroTemplate.replace("export AMW_API_KEY='YOUR_DEMO_KEY'", () => "export AMW_API_KEY='b2a_test_'\"'\"'$&<img>'")
      .replace("export AMW_WALLET_ID='YOUR_WALLET_ID'", "export AMW_WALLET_ID='agt-test'"));
  assert.equal(get("home-hero-python").textContent, heroTemplate);
  assert.equal(get("home-hero-copy-status").textContent, "Commands copied.");
  assert.match(page.copies[0], /export AMW_WALLET_ID='agt-test'\npython examples\/permit_echo_retry\.py$/);
  assert.equal(page.copies[0].includes("YOUR_DEMO_KEY"), false);
  assert.equal(get("home-key-trigger").disabled, false);
  assert.equal(get("home-key-panel").open, false);
  assert.equal(get("home-key-trigger").focusCount, 1);
  await page.click("home-key-trigger");
  assert.equal(get("home-key-panel").open, true);
  assert.equal(page.requests.length, 1);
});

test("inline issuance sends UTM and referrer without storing the issued key", async () => {
  const issuedKey = "not a real key";
  const page = makePage(() => issuedResponse(issuedKey), {
    search: "?utm_source=newsletter&utm_medium=%20&utm_term=receipts",
    referrer: " https://news.example/item ",
    session: {
      amwDemoKeyUtm: JSON.stringify({ utm_source: "old-source", utm_campaign: "launch" }),
    },
  });
  const expected = {
    utm_source: "newsletter",
    utm_campaign: "launch",
    utm_term: "receipts",
    referrer: "https://news.example/item",
  };
  await page.click("home-key-trigger");
  assert.equal(page.requests.length, 1);
  const [, request] = page.requests[0];
  assert.equal(request.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(request.body), expected);
  assert.deepEqual(JSON.parse(page.session.get("amwDemoKeyUtm")), expected);
  assert.equal(page.elements.get("home-key-value").value, issuedKey);
  assert.equal(request.body.includes(issuedKey), false);
  assert.equal([...page.session.values()].some((value) => value.includes(issuedKey)), false);

  const sameOrigin = makePage(() => issuedResponse(), {
    referrer: "https://www.agentmiddleware.dev/docs",
  });
  await sameOrigin.click("home-key-trigger");
  assert.deepEqual(JSON.parse(sameOrigin.requests[0][1].body), {
    referrer: "https://www.agentmiddleware.dev/docs",
  });
  assert.equal(sameOrigin.session.size, 0);
});

test("issuance still works if the attribution script does not load", async () => {
  const page = makePage(() => issuedResponse(), { capture: false });
  await page.click("home-key-trigger");
  assert.equal(page.requests.length, 1);
  assert.deepEqual(Object.keys(page.requests[0][1]).sort(), ["credentials", "method", "signal"]);
  assert.equal(page.elements.get("home-key-result").hidden, false);
});

test("reveal and copy controls use full values and quote shell commands", async () => {
  const page = makePage(() => issuedResponse("b2a_a'b", "agt-w"));
  const get = (id) => page.elements.get(id);
  await page.click("home-key-trigger");
  await page.click("home-key-reveal");
  assert.equal(get("home-key-value").type, "text");
  assert.equal(get("home-key-reveal").attributes["aria-pressed"], "true");
  assert.equal(get("home-key-reveal").attributes["aria-label"], "Hide key");
  await page.click("home-key-reveal");
  assert.equal(get("home-key-value").type, "password");
  assert.equal(get("home-key-reveal").attributes["aria-label"], "Reveal key");
  await page.click("home-wallet-reveal");
  assert.equal(get("home-wallet-value").type, "text");
  assert.equal(get("home-wallet-reveal").attributes["aria-label"], "Hide wallet");
  await page.click("home-key-copy");
  await page.click("home-wallet-copy");
  await page.click("home-key-copy-both");
  assert.deepEqual(page.copies, [
    "b2a_a'b",
    "agt-w",
    "export AMW_API_KEY='b2a_a'\"'\"'b'\nexport AMW_WALLET_ID='agt-w'",
  ]);
});

test("network and service failures show retry and a later request can succeed", async () => {
  for (const fail of [() => { throw new Error("offline"); }, () => ({ status: 503 })]) {
    let count = 0;
    const page = makePage(() => count++ === 0 ? fail() : issuedResponse());
    const get = (id) => page.elements.get(id);
    await page.click("home-key-trigger");
    assert.match(get("home-key-status").textContent, /try again/i);
    assert.equal(get("home-key-error").hidden, false);
    assert.equal(get("home-key-retry").hidden, false);
    assert.equal(get("home-key-email").hidden, true);
    assert.equal(get("home-key-result").hidden, true);
    await page.click("home-key-retry");
    assert.equal(page.requests.length, 2);
    assert.equal(get("home-key-result").hidden, false);
  }
});

test("failed issuance focuses the visible action when open or trigger when closed", async () => {
  for (const [status, action] of [[503, "home-key-retry"], [429, "home-key-retry"]]) {
    const page = makePage(() => ({ status }));
    const get = (id) => page.elements.get(id);
    await page.click("home-key-trigger");
    assert.equal(get("home-key-panel").open, true);
    assert.equal(get(action).hidden, false);
    assert.equal(get(action).focusCount, 1);
    assert.equal(get("home-key-trigger").focusCount, 0);
  }

  let resolveResponse;
  const page = makePage(() => new Promise((resolve) => { resolveResponse = resolve; }));
  const pending = page.click("home-key-trigger");
  await page.click("home-key-close");
  resolveResponse({ status: 503 });
  await pending;
  assert.equal(page.elements.get("home-key-panel").open, false);
  assert.equal(page.elements.get("home-key-trigger").focusCount, 1);
  assert.equal(page.elements.get("home-key-retry").focusCount, 0);
});

test("unavailable and forbidden responses offer email and manual retry", async () => {
  for (const [code, reason] of [[403, /cannot issue/], [404, /demo is off/]]) {
    const page = makePage(() => ({ status: code }));
    const get = (id) => page.elements.get(id);
    await page.click("home-key-trigger");
    assert.match(get("home-key-status").textContent, reason);
    assert.equal(get("home-key-error").hidden, false);
    assert.equal(get("home-key-retry").disabled, false);
    assert.equal(get("home-key-email").hidden, false);
    await page.click("home-key-retry");
    assert.equal(page.requests.length, 2);
  }
});

test("a long cooldown gives a local retry time and a key-free way to try the demo", async (t) => {
  const reset = new Date("2026-12-21T00:00:00Z");
  const delay = 43901;
  t.mock.timers.enable({ apis: ["Date", "setTimeout"], now: reset.getTime() - delay * 1000 });
  const page = makePage(() => ({ status: 429, headers: { get: () => String(delay) } }));
  const get = (id) => page.elements.get(id);
  await page.click("home-key-trigger");
  const localTime = reset.toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short",
  });
  assert.ok(get("home-key-status").textContent.includes(localTime));
  assert.equal(get("home-key-error").hidden, false);
  assert.match(homeHtml, /id="home-key-demo" href="#retry-demo">See a retry without a key<\/a>/);
  assert.equal(get("home-key-demo").focusCount, 1);
  await page.click("home-key-demo");
  assert.equal(get("home-key-panel").open, false);
  t.mock.timers.tick(delay * 1000 - 1);
  assert.equal(get("home-key-retry").disabled, true);
  t.mock.timers.tick(1);
  assert.equal(get("home-key-retry").disabled, false);
  assert.equal(page.requests.length, 1);
});

test("a closed rate limited drawer accepts a new request only after the interval", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const page = makePage(() => ({ status: 429, headers: { get: () => "1" } }));
  await page.click("home-key-trigger");
  await page.click("home-key-close");
  await page.click("home-key-trigger");
  assert.equal(page.requests.length, 1);
  await page.click("home-key-close");
  t.mock.timers.tick(1000);
  assert.equal(page.requests.length, 1);
  await page.click("home-key-trigger");
  assert.equal(page.requests.length, 2);
});

test("both close and Escape mask revealed fields and return focus", async () => {
  const page = makePage(() => issuedResponse());
  const get = (id) => page.elements.get(id);
  for (const action of ["close", "cancel"]) {
    await page.click("home-key-trigger");
    await page.click("home-key-reveal");
    await page.click("home-wallet-reveal");
    if (action === "cancel") get("home-key-panel").listeners.cancel({ preventDefault() {} });
    else await page.click("home-key-close");
    assert.equal(get("home-key-panel").open, false);
    assert.equal(get("home-key-value").type, "password");
    assert.equal(get("home-wallet-value").type, "password");
    assert.equal(get("home-key-reveal").attributes["aria-pressed"], "false");
    assert.equal(get("home-wallet-reveal").attributes["aria-pressed"], "false");
    assert.equal(get("home-hero-python").textContent, heroTemplate);
  }
  assert.equal(get("home-key-trigger").focusCount, 2);
  assert.equal(page.requests.length, 1);
});

test("malformed success fails closed and unavailable clipboard focuses a manual fallback", async () => {
  const invalidResponses = [
    { status: 201, async json() { return { api_key: "b2a_x" }; } },
    { status: 201, async json() { throw new Error("invalid JSON"); } },
    issuedResponse(" b2a_x"),
  ];
  for (const response of invalidResponses) {
    const invalid = makePage(() => response);
    await invalid.click("home-key-trigger");
    assert.equal(invalid.elements.get("home-key-result").hidden, true);
    assert.equal(invalid.elements.get("home-key-retry").hidden, false);
    assert.equal(invalid.elements.get("home-hero-python-copy").disabled, true);
  }

  const page = makePage(() => issuedResponse(), { copyFails: true });
  await page.click("home-key-trigger");
  await page.click("home-key-copy");
  assert.equal(page.elements.get("home-key-value").focusCount, 1);
  assert.equal(page.elements.get("home-key-value").selectCount, 1);
  await page.click("home-key-copy-both");
  assert.equal(page.elements.get("home-key-status").textContent,
    "Copy was unavailable. Copy Key and Wallet separately.");
  await page.click("home-hero-python-copy");
  assert.equal(page.elements.get("home-hero-python").focusCount, 1);
  assert.equal(page.elements.get("home-hero-copy-status").textContent,
    "Copy was unavailable. Copy the commands manually and replace the placeholders with your key and wallet ID.");
});

test("closing during issuance keeps the drawer closed until the visitor reopens it", async () => {
  let resolveResponse;
  const page = makePage(() => new Promise((resolve) => { resolveResponse = resolve; }));
  const pending = page.click("home-key-trigger");
  await page.click("home-key-close");
  resolveResponse(issuedResponse());
  await pending;
  assert.equal(page.elements.get("home-key-panel").open, false);
  assert.equal(page.elements.get("home-key-trigger").focusCount, 1);
  await page.click("home-key-trigger");
  assert.equal(page.elements.get("home-key-panel").open, true);
  assert.equal(page.requests.length, 1);
});
