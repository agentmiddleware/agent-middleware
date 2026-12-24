import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const read = (relative) => readFileSync(new URL(relative, import.meta.url), "utf8");
const require = createRequire(import.meta.url);

const indexHtml = read("./index.html");
const liveDemoJs = read("./live-demo.js");
const buildSite = read("./build_site.py");
const apiSource = read("./api/demo-receipt.js");
const handler = require("./api/demo-receipt.js");

function fakeRes() {
  return {
    status: null,
    headers: null,
    body: null,
    writeHead(status, headers) {
      this.status = status;
      this.headers = headers;
    },
    end(body) {
      this.body = body;
    },
    json() {
      return JSON.parse(this.body);
    },
  };
}

async function* noBody() {}

function fakeReq(method, cookie) {
  return {
    method,
    headers: cookie ? { cookie } : {},
    [Symbol.asyncIterator]: noBody,
  };
}

test("homepage carries the live staging demo panel, clearly labelled", () => {
  assert.match(indexHtml, /id="live-demo"/);
  assert.match(indexHtml, /id="live-demo-run"/);
  assert.match(indexHtml, /id="live-demo-verify"/);
  assert.match(indexHtml, /Staging &mdash; test environment/);
  assert.match(indexHtml, /never shows a\s+simulated receipt/);
  assert.match(indexHtml, /<script defer src="\/live-demo\.js"><\/script>/);
});

test("Botpress embed is untouched", () => {
  assert.match(indexHtml, /cdn\.botpress\.cloud\/webchat\/v3\.7\/inject\.js/);
  assert.match(indexHtml, /files\.bpcontent\.cloud\/2025\/08\/20\/22\/20250820224742-U4AVK59V\.js/);
});

test("build copies live-demo.js into the output", () => {
  assert.match(buildSite, /"live-demo\.js",/);
});

test("panel script renders gateway data as text, never markup", () => {
  assert.doesNotMatch(liveDemoJs, /\.innerHTML\s*=/);
  assert.match(liveDemoJs, /textContent/);
  assert.match(liveDemoJs, /\/api\/demo-receipt/);
});

test("endpoint holds no credential and reads it from the environment", () => {
  assert.doesNotMatch(apiSource, /key_[0-9a-f]{16,}/);
  assert.doesNotMatch(apiSource, /X-API-Key":\s*"/);
  assert.match(apiSource, /process\.env\.AMW_STAGING_DEMO_API_KEY/);
  assert.match(apiSource, /process\.env\.AMW_STAGING_DEMO_PERMIT_ID/);
});

test("unconfigured endpoint reports the demo unavailable and issues nothing", async () => {
  delete process.env.AMW_STAGING_DEMO_API_KEY;
  delete process.env.AMW_STAGING_DEMO_PERMIT_ID;
  let fetchCalls = 0;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => {
    fetchCalls += 1;
    throw new Error("must not be called");
  };
  try {
    const res = fakeRes();
    await handler(fakeReq("GET"), res);
    assert.equal(res.status, 200);
    const data = res.json();
    assert.equal(data.available, false);
    assert.equal(data.reason, "not_configured");
    assert.equal(data.receipt, undefined);
    assert.equal(fetchCalls, 0);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("per-visitor cap closes the demo before any gateway call", async () => {
  process.env.AMW_STAGING_DEMO_API_KEY = "test-only-value";
  process.env.AMW_STAGING_DEMO_PERMIT_ID = "permit-test";
  process.env.AMW_DEMO_VISITOR_LIMIT = "3";
  const originalFetch = globalThis.fetch;
  let invokeCalls = 0;
  globalThis.fetch = async (url) => {
    if (String(url).includes("/invoke")) invokeCalls += 1;
    return {
      ok: true,
      json: async () => ({ spent_credits: 0 }),
    };
  };
  try {
    const req = fakeReq("POST", "amw_demo_runs=3");
    req[Symbol.asyncIterator] = async function* () {
      yield Buffer.from(JSON.stringify({ action: "run" }));
    };
    const res = fakeRes();
    await handler(req, res);
    const data = res.json();
    assert.equal(data.available, false);
    assert.equal(data.reason, "visitor_limit");
    assert.equal(data.receipt, undefined);
    assert.equal(invokeCalls, 0);
  } finally {
    globalThis.fetch = originalFetch;
    delete process.env.AMW_STAGING_DEMO_API_KEY;
    delete process.env.AMW_STAGING_DEMO_PERMIT_ID;
    delete process.env.AMW_DEMO_VISITOR_LIMIT;
  }
});

test("a gateway refusal yields no receipt, only an honest unavailable", async () => {
  process.env.AMW_STAGING_DEMO_API_KEY = "test-only-value";
  process.env.AMW_STAGING_DEMO_PERMIT_ID = "permit-test";
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    if (String(url).includes("/invoke")) {
      return { ok: false, status: 402, json: async () => ({}) };
    }
    return { ok: true, json: async () => ({ spent_credits: 0 }) };
  };
  try {
    const req = fakeReq("POST");
    req[Symbol.asyncIterator] = async function* () {
      yield Buffer.from(JSON.stringify({ action: "run" }));
    };
    const res = fakeRes();
    await handler(req, res);
    const data = res.json();
    assert.equal(data.available, false);
    assert.equal(data.reason, "gateway_refused");
    assert.equal(data.receipt, undefined);
  } finally {
    globalThis.fetch = originalFetch;
    delete process.env.AMW_STAGING_DEMO_API_KEY;
    delete process.env.AMW_STAGING_DEMO_PERMIT_ID;
  }
});
