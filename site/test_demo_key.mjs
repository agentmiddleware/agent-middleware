import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { checkIssuance } from "./demo-key-test-cases.mjs";
import { createContext, runInContext } from "node:vm";

const script = readFileSync(new URL("./demo-key/demo-key.js", import.meta.url), "utf8");
const clientScript = readFileSync(new URL("./demo-client.js", import.meta.url), "utf8");
const captureScript = readFileSync(new URL("./utm-capture.js", import.meta.url), "utf8");
const pageHtml = readFileSync(new URL("./demo-key/index.html", import.meta.url), "utf8");
const commandTemplate = pageHtml.match(/<code id="demo-commands">([\s\S]*?)<\/code>/)[1];

function makePage(fetchResponse, options = {}) {
  const ids = [
    "demo-key-panel",
    "demo-key-fallback",
    "demo-copy-help",
    "get-demo-key",
    "reveal-demo-key",
    "copy-demo-key",
    "reveal-demo-wallet",
    "copy-demo-wallet",
    "demo-key-status",
    "demo-key-result",
    "demo-api-key",
    "demo-wallet-id",
    "demo-budget-credits",
    "demo-command-block",
    "demo-commands",
    "copy-demo-commands",
    "demo-commands-status",
  ];
  const elements = new Map(ids.map((id) => [id, {
    disabled: id === "copy-demo-commands",
    hidden: true,
    type: id === "demo-api-key" || id === "demo-wallet-id" ? "password" : "",
    focus() { this.focused = true; },
    select() { this.selected = true; },
    setAttribute(name, value) { this[name] = value; },
    textContent: id === "demo-commands" ? commandTemplate : "",
    value: "",
    listeners: {},
    addEventListener(event, listener) { this.listeners[event] = listener; },
    set innerHTML(_) { throw new Error("API data must not be inserted as HTML"); },
  }]));
  const requests = [];
  const copies = [];
  const session = new Map(Object.entries(options.session || {}));
  const forbidden = () => { throw new Error("key must not be persisted or logged"); };
  const visibility = [];
  const document = {
    referrer: options.referrer || "",
    addEventListener(name, listener) {
      if (name === "visibilitychange") visibility.push(listener);
    },
    getElementById(id) { return elements.get(id); },
    set cookie(_) { forbidden(); },
  };
  const context = createContext({
    AbortController, setTimeout, clearTimeout,
    document,
    location: {
      search: options.search || "",
      origin: options.origin || "https://www.agentmiddleware.dev",
    },
    URLSearchParams,
    URL,
    async fetch(url, options) {
      requests.push([url, options]);
      return fetchResponse(options);
    },
    navigator: { clipboard: { async writeText(value) {
      if (options.copyFails) throw new Error("clipboard blocked");
      copies.push(value);
    } } },
    localStorage: { setItem: forbidden, getItem: forbidden },
    sessionStorage: {
      getItem(key) { return session.has(key) ? session.get(key) : null; },
      setItem(key, value) { session.set(key, String(value)); },
    },
    console: { log: forbidden },
  });
  runInContext(captureScript, context, { filename: "utm-capture.js" });
  runInContext(clientScript, context, { filename: "demo-client.js" });
  runInContext(script, context, { filename: "demo-key.js" });
  return {
    elements,
    requests,
    copies,
    session,
    hide() {
      document.hidden = true;
      for (const listener of visibility) listener();
    },
    async click(id) {
      const element = elements.get(id);
      if (!element.disabled) await element.listeners.click();
    },
  };
}

checkIssuance(makePage, {
  trigger: "get-demo-key", status: "demo-key-status", result: "demo-key-result",
});

test("issuance uses an empty credential-free POST and keeps credentials out of the command block", async () => {
  const key = "demo_<img src=x onerror=alert(1)>";
  const page = makePage(async () => ({
    status: 201,
    async json() {
      return { api_key: key, wallet_id: "wallet_demo_1", budget_credits: 25 };
    },
  }));

  assert.match(pageHtml, /id="copy-demo-commands"[^>]*disabled/);
  assert.match(pageHtml, /id="demo-commands-status" role="status"/);
  await page.click("copy-demo-commands");
  assert.deepEqual(page.copies, []);
  await page.click("get-demo-key");
  assert.equal(page.requests.length, 1);
  const [url, options] = page.requests[0];
  assert.equal(url, "https://api.agentmiddleware.dev/v1/demo/keys");
  assert.equal(options.method, "POST");
  assert.equal(options.credentials, "omit");
  assert.deepEqual(Object.keys(options).sort(), ["credentials", "method", "signal"]);
  assert.equal(page.elements.get("get-demo-key").disabled, true);
  assert.equal(page.elements.get("demo-key-result").hidden, false);
  assert.equal(page.elements.get("demo-api-key").value, key);
  assert.equal(page.elements.get("demo-wallet-id").value, "wallet_demo_1");
  assert.equal(page.elements.get("demo-budget-credits").textContent, "25");
  assert.equal(page.elements.get("demo-commands").textContent, commandTemplate);
  await page.click("copy-demo-commands");
  assert.equal(page.elements.get("demo-commands").textContent, commandTemplate);
  assert.equal(page.copies[0],
    commandTemplate.replace("KEY='YOUR_DEMO_KEY'", `KEY='${key}'`)
      .replace("WALLET='YOUR_WALLET_ID'", "WALLET='wallet_demo_1'"));
  await page.click("copy-demo-key");
  assert.equal(page.copies[1], key);
  await page.click("get-demo-key");
  assert.equal(page.requests.length, 1);
  assert.equal(page.session.size, 0);
  assert.equal([...page.session.values()].some((value) => value.includes(key)), false);
});

test("reveal is per credential and switching tabs or copying masks credentials again", async () => {
  const key = randomUUID(), wallet = randomUUID();
  const page = makePage(() => ({
    status: 201,
    async json() { return { api_key: key, wallet_id: wallet, budget_credits: 1 }; },
  }));
  await page.click("get-demo-key");
  const api = page.elements.get("demo-api-key");
  const id = page.elements.get("demo-wallet-id");
  assert.match(pageHtml, /id="demo-api-key" type="password" readonly/);
  assert.match(pageHtml, /id="demo-wallet-id" type="password" readonly/);
  await page.click("copy-demo-key");
  assert.equal(api.type, "password");
  await page.click("reveal-demo-wallet");
  assert.equal(id.type, "text");
  assert.equal(api.type, "password");
  await page.click("copy-demo-wallet");
  assert.equal(id.type, "password");
  assert.deepEqual(page.copies, [key, wallet]);
  await page.click("reveal-demo-key");
  await page.click("reveal-demo-wallet");
  page.hide();
  assert.equal(api.type, "password");
  assert.equal(id.type, "password");
  assert.equal(page.elements.get("reveal-demo-key")["aria-label"], "Reveal API key");
  assert.equal(page.elements.get("reveal-demo-wallet")["aria-label"], "Reveal wallet ID");
  assert.equal(page.requests.length, 1);
});

test("blocked clipboard never reveals the masked credential without an explicit click", async () => {
  const page = makePage(() => ({
    status: 201,
    async json() { return { api_key: randomUUID(), wallet_id: randomUUID(), budget_credits: 1 }; },
  }), { copyFails: true });
  await page.click("get-demo-key");
  const input = page.elements.get("demo-api-key");
  await page.click("copy-demo-key");
  assert.equal(input.type, "password");
  assert.equal(page.elements.get("reveal-demo-key").focused, true);
  assert.match(page.elements.get("demo-key-status").textContent, /Reveal your API key/);
  await page.click("reveal-demo-key");
  assert.equal(input.type, "text");
  await page.click("copy-demo-key");
  assert.equal(input.selected, true);
  assert.equal(input.focused, true);
  assert.deepEqual(page.copies, []);
});

test("scoped echo commands bind the same public tool in the permit, invocation and receipt checks", async () => {
  const alias = "finance." + createHash("sha256").update("partner.echo").digest("hex");
  for (const [allowed, name] of [
    [["partner.echo"], "partner.echo"], [[alias], alias], [null, "partner.echo"],
    [[], null], [[alias + "$(id)"], null], [[alias, "other"], null], ["partner.echo", null],
  ]) {
    const key = randomUUID(), wallet = randomUUID();
    const page = makePage(async () => ({
      status: 201,
      async json() {
        return { api_key: key, wallet_id: wallet, budget_credits: 1, allowed_tools: allowed,
          base_url: "https://untrusted.invalid", demo_tool: "$(id)" };
      },
    }));
    await page.click("get-demo-key");
    const displayed = page.elements.get("demo-commands").textContent;
    assert(!displayed.includes(key) && !displayed.includes(wallet));
    assert(!displayed.includes("untrusted.invalid") && !displayed.includes("$(id)"));
    assert.equal(page.elements.get("copy-demo-commands").disabled, !name);
    await page.click("copy-demo-commands");
    if (!name) {
      assert.deepEqual(page.copies, []);
      assert.match(page.elements.get("demo-commands-status").textContent, /cannot run/);
      continue;
    }
    assert.equal(displayed, commandTemplate.replaceAll("partner.echo", name));
    assert.equal(page.copies[0], displayed.replace("YOUR_DEMO_KEY", key).replace("YOUR_WALLET_ID", wallet));
  }
});

test("dollar sequences in response values remain literal in commands", async () => {
  const replacementTokens = ["$&", "$`", "$$"].join("");
  const key = randomUUID() + replacementTokens;
  const wallet = randomUUID() + replacementTokens;
  const page = makePage(async () => ({
    status: 201,
    async json() {
      return { api_key: key, wallet_id: wallet, budget_credits: 25 };
    },
  }));

  await page.click("get-demo-key");
  await page.click("copy-demo-commands");
  assert.equal(
    page.copies[0],
    commandTemplate.replace("KEY='YOUR_DEMO_KEY'", () => `KEY='${key}'`)
      .replace("WALLET='YOUR_WALLET_ID'", () => `WALLET='${wallet}'`),
  );
});

test("command copy failure retains placeholders and gives manual instructions", async () => {
  const page = makePage(() => ({
    status: 201,
    async json() { return { api_key: randomUUID(), wallet_id: randomUUID(), budget_credits: 25 }; },
  }), { copyFails: true });
  await page.click("get-demo-key");
  await page.click("copy-demo-commands");
  assert.equal(page.elements.get("demo-commands").textContent, commandTemplate);
  assert.equal(page.elements.get("demo-command-block").focused, true);
  assert.match(page.elements.get("demo-commands-status").textContent, /replace the placeholders/);
  assert.deepEqual(page.copies, []);
});

test("issuance sends stored UTM overridden by the page URL plus referrer", async () => {
  const key = "not a real key";
  const page = makePage(async () => ({
    status: 201,
    async json() {
      return { api_key: key, wallet_id: "wallet_demo_1", budget_credits: 25 };
    },
  }), {
    search: "?utm_source=newsletter&utm_medium=%20&utm_term=receipts",
    referrer: " https://news.example/item ",
    session: {
      amwDemoKeyUtm: JSON.stringify({
        utm_source: "old-source",
        utm_campaign: "launch",
        utm_content: "  ",
      }),
    },
  });

  const storedBeforeClick = JSON.parse(page.session.get("amwDemoKeyUtm"));
  assert.deepEqual(storedBeforeClick, {
    utm_source: "newsletter",
    utm_campaign: "launch",
    utm_term: "receipts",
    referrer: "https://news.example/item",
  });

  await page.click("get-demo-key");
  const [, request] = page.requests[0];
  assert.equal(request.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(request.body), {
    utm_source: "newsletter",
    utm_campaign: "launch",
    utm_term: "receipts",
    referrer: "https://news.example/item",
  });
  assert.deepEqual(JSON.parse(page.session.get("amwDemoKeyUtm")), {
    utm_source: "newsletter",
    utm_campaign: "launch",
    utm_term: "receipts",
    referrer: "https://news.example/item",
  });
  assert.equal([...page.session.values()].some((value) => value.includes(key)), false);
});

test("overlong UTM and referrer are capped before storage and before POST", async () => {
  const page = makePage(async () => ({
    status: 201,
    async json() {
      return { api_key: "not a real key", wallet_id: "wallet_demo_1", budget_credits: 25 };
    },
  }), {
    search: `?utm_source=${encodeURIComponent(`  ${"s".repeat(140)}  `)}&utm_campaign=${"c".repeat(200)}&utm_medium=%20%20`,
    referrer: ` https://news.example/${"r".repeat(600)} `,
  });

  const stored = JSON.parse(page.session.get("amwDemoKeyUtm"));
  assert.equal(stored.utm_source, "s".repeat(128));
  assert.equal(stored.utm_campaign, "c".repeat(128));
  assert.equal("utm_medium" in stored, false);
  assert.equal(stored.referrer.length, 512);
  assert.equal(stored.referrer, `https://news.example/${"r".repeat(600)}`.slice(0, 512));
  assert.equal([...page.session.values()].some((value) => value.includes("c".repeat(129))), false);

  await page.click("get-demo-key");
  const [, request] = page.requests[0];
  assert.deepEqual(JSON.parse(request.body), stored);
});

test("the first external referrer sticks and a same-origin referrer is only posted", async () => {
  const issued = async () => ({
    status: 201,
    async json() {
      return { api_key: "not a real key", wallet_id: "wallet_demo_1", budget_credits: 25 };
    },
  });
  const kept = makePage(issued, {
    referrer: "https://www.agentmiddleware.dev/compare/",
    session: {
      amwDemoKeyUtm: JSON.stringify({
        utm_source: "newsletter",
        referrer: `https://first.example/${"p".repeat(600)}`,
      }),
    },
  });
  const stored = JSON.parse(kept.session.get("amwDemoKeyUtm"));
  assert.equal(stored.referrer, `https://first.example/${"p".repeat(600)}`.slice(0, 512));
  await kept.click("get-demo-key");
  assert.equal(JSON.parse(kept.requests[0][1].body).referrer, stored.referrer);

  const sameOrigin = makePage(issued, {
    referrer: " https://www.agentmiddleware.dev/ ",
  });
  assert.equal(sameOrigin.session.size, 0);
  await sameOrigin.click("get-demo-key");
  assert.deepEqual(JSON.parse(sameOrigin.requests[0][1].body), {
    referrer: "https://www.agentmiddleware.dev/",
  });
  assert.equal(sameOrigin.session.size, 0);
});

test("issuance failures show actionable messages and allow retry", async () => {
  const messages = new Map([
    [403, "This page cannot issue demo keys right now. Try the curl fallback below."],
    [404, "The demo is off right now. Please try again later."],
    [429, "Demo key requests are rate limited. Please try again later."],
    [503, "Demo key issuance is temporarily unavailable. You can verify the published sample offline. Please try again later."],
  ]);
  for (const [code, message] of messages) {
    const page = makePage(async () => ({ status: code }));
    await page.click("get-demo-key");
    assert.equal(page.elements.get("demo-key-status").textContent, message);
    assert.equal(page.elements.get("get-demo-key").disabled, false);
    assert.equal(page.elements.get("demo-key-result").hidden, true);
  }

  const network = makePage(async () => { throw new Error("offline"); });
  await network.click("get-demo-key");
  assert.equal(network.elements.get("demo-key-status").textContent,
    "Could not reach the demo API. Check your connection and try again.");
  assert.equal(network.elements.get("get-demo-key").disabled, false);
});

test("utm-capture.js and demo-key.js share one classic-script global", () => {
  const session = new Map();
  const listeners = {};
  const context = createContext({
    AbortController, setTimeout, clearTimeout,
    document: {
      referrer: "https://news.example/item",
      addEventListener() {},
      getElementById(id) {
        return {
          disabled: false,
          hidden: true,
          textContent: id === "demo-commands" ? commandTemplate : "",
          value: "",
          addEventListener(event, listener) { listeners[id] = listener; },
        };
      },
    },
    location: {
      search: "?utm_source=newsletter",
      origin: "https://www.agentmiddleware.dev",
    },
    URLSearchParams,
    URL,
    sessionStorage: {
      getItem(key) { return session.has(key) ? session.get(key) : null; },
      setItem(key, value) { session.set(key, String(value)); },
    },
  });
  runInContext(captureScript, context, { filename: "utm-capture.js" });
  runInContext(clientScript, context, { filename: "demo-client.js" });
  runInContext(script, context, { filename: "demo-key.js" });
  assert.equal(typeof listeners["get-demo-key"], "function");
  assert.equal(JSON.parse(session.get("amwDemoKeyUtm")).utm_source, "newsletter");
});

function permitWalkthroughUntilFirstMcp() {
  const start = commandTemplate.indexOf("PERMIT_IDEM=");
  const callAt = commandTemplate.indexOf("RECEIPT=$(call_echo)");
  assert.ok(start >= 0 && callAt > start, "expected permit request and first MCP call");
  return commandTemplate.slice(start, callAt + "RECEIPT=$(call_echo)".length);
}

function runPermitWalkthrough(shell, permitReply, envExtra = {}) {
  const probe = spawnSync(shell, ["-c", "exit 0"], { encoding: "utf8" });
  assert.equal(probe.error, undefined, `${shell} is required to execute the walkthrough`);
  const markerDir = mkdtempSync(join(tmpdir(), "demo-key-permit-"));
  const marker = join(markerDir, "mcp-called");
  const script = `
set -eu
API=https://api.agentmiddleware.dev
KEY=test-key
WALLET=wallet_demo
curl() {
  for arg in "$@"; do
    case "$arg" in
      *"/mcp"*) : > "$MCP_MARKER"; printf '%s' '{}'; return 0 ;;
    esac
  done
  printf '%s' "$PERMIT_STUB_REPLY"
}
${permitWalkthroughUntilFirstMcp()}
`;
  try {
    const result = spawnSync(shell, ["-c", script], {
      encoding: "utf8",
      env: {
        ...process.env,
        MCP_MARKER: marker,
        PERMIT_STUB_REPLY: permitReply,
        ...envExtra,
      },
    });
    return { ...result, mcpCalled: existsSync(marker) };
  } finally {
    rmSync(markerDir, { recursive: true, force: true });
  }
}

test("demo-key walkthrough requests a 60-second demo permit", () => {
  assert.doesNotMatch(pageHtml, /timedelta\(\s*minutes\s*=\s*15\s*\)/);
  assert.doesNotMatch(pageHtml, /\b15[\s-]*minute(?:s)?\b/i);
  assert.doesNotMatch(commandTemplate, /minutes\s*=\s*(?:1[5-9]|[2-9]\d+)\b/);

  const secondWindows = [...commandTemplate.matchAll(/timedelta\(\s*seconds\s*=\s*(\d+)\s*\)/g)]
    .map((match) => Number(match[1]));
  const minuteWindows = [...commandTemplate.matchAll(/timedelta\(\s*minutes\s*=\s*(\d+)\s*\)/g)]
    .map((match) => Number(match[1]));
  assert.ok(
    secondWindows.length + minuteWindows.length > 0,
    "expected a sample permit expiry window in the walkthrough commands",
  );
  assert.deepEqual(secondWindows, [60]);
  for (const seconds of secondWindows) {
    assert.ok(seconds <= 120, `sample permit window ${seconds}s exceeds 120s`);
    assert.ok(seconds < 120, `sample permit window ${seconds}s leaves no clock-skew margin under 120s`);
  }
  for (const minutes of minuteWindows) {
    assert.ok(minutes * 60 <= 120, `sample permit window ${minutes}m exceeds 120s`);
  }

  assert.match(pageHtml, /at most 2 minutes \(120 seconds\)/);
  assert.match(commandTemplate, /permit\.get\("expires_at"\)/);
  assert.match(commandTemplate, /permit\.get\("scopes"\)/);
});

test("a failed permit parse stops before /mcp even when a stale permit is already set", () => {
  const stale = {
    PERMIT: "stale_permit",
    PERMIT_EXPIRES: "stale_expires",
    PERMIT_SCOPES: '["stale"]',
  };
  const badReplies = [
    '{"permit_id":"not valid id!!!","expires_at":"2027-01-01T00:01:00Z","scopes":["tool:partner.echo:invoke"]}',
    '{"permit_id":"ok_id"}',
  ];
  for (const shell of ["dash", "bash"]) {
    for (const reply of badReplies) {
      const result = runPermitWalkthrough(shell, reply, stale);
      assert.notEqual(result.status, 0, `${shell} continued after a failed permit parse`);
      assert.equal(result.mcpCalled, false, `${shell} called /mcp with a stale permit`);
    }
  }
});

test("the walkthrough binds an explicit permit and reuses a single MCP request key", () => {
  assert.match(commandTemplate, /curl -fsS -X POST "\$API\/mcp"/);
  assert.match(commandTemplate, /Accept: application\/json, text\/event-stream/);
  assert.match(commandTemplate, /Idempotency-Key: \$CALL_IDEM/);
  assert.equal(commandTemplate.match(/CALL_IDEM=/g).length, 1);
  assert.equal(commandTemplate.match(/=\$\(call_echo\)/g).length, 2);
  assert.match(commandTemplate, /test "\$RECEIPT" = "\$REPLAY"/);
  const payload = commandTemplate.match(/call_echo\(\) \{[\s\S]*?-d "(.*)"\) /)[1];
  const body = JSON.parse(payload.replaceAll('\\"', '"'));
  assert.equal(body.method, "tools/call");
  assert.equal(body.params.name, "partner.echo");
  assert.equal(body.params.arguments.message, "hello from the AMW demo");
  assert.match(commandTemplate, /print\(hashlib\.sha256\(encoded\.encode\(\)\)\.hexdigest\(\)\)/);
  assert.match(commandTemplate, /receipt\.get\("request_hash"\) != sys\.argv\[3\]/);
  assert.match(commandTemplate, /-o "\$PROOF\/receipt.json"/);
  assert.match(commandTemplate, /-o "\$PROOF\/trust-keys.json"/);
  assert.match(commandTemplate, /from amw import key_set_from_document, verify_bundle[\s\S]+?PERMIT_REPLY=/);
  assert.doesNotMatch(commandTemplate, /^\s*#/m, "interactive zsh treats pasted comments as commands");
  assert.ok(commandTemplate.indexOf("Permit ID:") > 0);
  assert.ok(commandTemplate.indexOf("Permit ID:") < commandTemplate.indexOf("RECEIPT=$(call_echo)"));
  assert.equal(body.params._meta["io.agentmiddleware/permit_id"], "$PERMIT");
  assert.doesNotMatch(commandTemplate, /\/mcp\/tools\/.*\/invoke/);
});

test("curl failures terminate the walkthrough before parsing a partial transfer", () => {
  const fn = commandTemplate.match(/call_echo\(\) \{[\s\S]*?\n\}/)[0];
  const script = `
    curl() { printf '%s' '{}'; return 18; }
    python3() { echo "unexpected parse"; }
    ${fn}
    call_echo
  `;
  const result = spawnSync("sh", ["-c", script], { encoding: "utf8" });
  assert.equal(result.status, 1);
  assert.equal(result.stdout, "");
  assert.match(commandTemplate, /PERMIT_REPLY=\$\(curl [\s\S]*?\) \|\| exit 1/);
  assert.equal(commandTemplate.match(/--max-time 30/g).length, 4);
});

test("a tool error or mismatched RPC id cannot trigger the curl replay", () => {
  const fn = commandTemplate.match(/call_echo\(\) \{[\s\S]*?\n\}/)[0];
  for (const reply of [
    {jsonrpc: "2.0", id: 2, result: {}},
    {jsonrpc: "2.0", id: 1, result: {isError: true, _meta: {outcome: "delivery_uncertain"}}},
  ]) {
    const result = spawnSync("sh", ["-c", `
      curl() { printf '%s' '${JSON.stringify(reply)}'; }
      ${fn}
      call_echo
    `], {encoding: "utf8"});
    assert.equal(result.status, 1);
    assert.equal(result.stdout, "");
    assert.match(result.stderr, /Check the call|Check its outcome/);
  }
});
