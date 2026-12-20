import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = (name) => readFileSync(new URL("./proof/" + name, import.meta.url), "utf8");
const script = source("proof.js");
const markup = source("index.html");
const publishedBundle = JSON.parse(source("receipt.json"));
const publishedKeys = JSON.parse(source("trust-keys.json"));
const replayBundle = JSON.parse(source("replay/receipt.json"));
const replayKeys = JSON.parse(source("replay/trust-keys.json"));
const trace = JSON.parse(source("retry-trace.json"));
const sample = JSON.parse(publishedBundle.signing_input);
const published = "https://www.agentmiddleware.dev";
const local = "http://127.0.0.1:8744";

function element(props = {}) {
  return {
    dataset: {}, textContent: "", ...props,
    addEventListener(type, callback) { this[type] = callback; },
    setAttribute(name, value) { this[name] = value; },
    removeAttribute(name) { delete this[name]; },
    getAttribute(name) { return this[name]; },
    getBoundingClientRect() { return { top: 200, bottom: 260 }; },
    scrollIntoView(options) { this.scrolled = { ...options }; },
  };
}

// Use the page's actual selectors, bundled samples and Web Crypto verification.
async function showProof({
  bundle = publishedBundle, keys = publishedKeys, unavailable,
  origin = published, query = "", crypto = webcrypto, stored = trace,
} = {}) {
  const ids = Object.fromEntries([...markup.matchAll(/\bid="([^"]+)"([^>]*)>/g)]
    .map(([, id, attrs]) => [id, element({ hidden: attrs.includes("hidden") })]));
  const fields = Object.fromEntries([...markup.matchAll(/data-proof-field="([^"]+)"/g)]
    .map(([, field]) => [field, element({ dataset: { proofField: field }, textContent: sample[field] })]));
  const downloads = [...markup.matchAll(/href="([^"]+)"\s+download\b/g)]
    .map(([, href]) => element({ href }));
  ids["proof-check-command"].textContent = markup.match(/id="proof-check-command">([^<]+)/)[1];
  const message = element();
  const requests = [];
  const document = {
    getElementById: (id) => ids[id],
    querySelectorAll(selector) {
      if (selector === "[data-proof-field]") return Object.values(fields);
      if (selector === "a[download]") return downloads;
      throw new Error("Unknown selector " + selector);
    },
    querySelector(selector) {
      if (selector === "[data-proof-message]") return message;
      return downloads.find((link) => selector === '[href="' + link.href + '"]');
    },
  };
  runInNewContext("window = globalThis;\n" + source("retry-evidence.js") + "\n" + script, {
    document, crypto, TextEncoder, atob, btoa, URLSearchParams, innerHeight: 568,
    AbortController, setTimeout, clearTimeout,
    sessionStorage: { getItem() { return JSON.stringify(stored); } },
    location: new URL(origin + "/proof/" + query),
    async fetch(path) {
      requests.push(path);
      return {
        ok: path !== unavailable,
        async json() {
          if (path === "/proof/retry-trace.json") return structuredClone(trace);
          return structuredClone(path.endsWith("receipt.json") ? bundle : keys);
        },
      };
    },
  });
  await new Promise((resolve) => setImmediate(resolve));
  return {
    ids, fields, requests, message, downloads,
    status: ids["proof-status"], verify: ids["proof-verify"], tamper: ids["proof-tamper"],
  };
}

for (const [name, bundle, keys, query, base, origin] of [
  ["historical echo", publishedBundle, publishedKeys, "", "/proof/", published],
  ["recorded payout", replayBundle, replayKeys, "?sample=replay", "/proof/replay/", published],
  ["local payout", replayBundle, replayKeys, "?sample=replay&run=" + replayBundle.receipt_id,
    "/_local/replay/" + replayBundle.receipt_id + "/", local],
]) {
  test(name + " verifies, detects a one-byte edit and restores without a network call", async () => {
    const { ids, fields, requests, downloads, status, message, verify, tamper } =
      await showProof({ bundle, keys, query, origin });
    const files = [base + "receipt.json", base + "trust-keys.json"];
    const raw = () => JSON.parse(ids["receipt-raw"].textContent);
    assert.equal(status.textContent, "ready to verify");
    assert.equal(ids["sample-label"].textContent.toLowerCase(), name);
    assert.equal(ids["offline-sample"].textContent, ids["sample-label"].textContent);
    assert.equal(ids["offline-id"].textContent, bundle.receipt_id);
    assert.equal(ids["offline-warning"].hidden, true);
    assert.equal(ids["local-sample"].hidden, origin !== local);
    assert.equal(ids["start-another"].hidden, origin !== local);
    assert.equal(ids["trace-record"].hidden, !query);
    assert.equal(ids["results-link"].hidden, !query);
    if (query) {
      assert.equal(ids["trace-original"].textContent, bundle.receipt_id);
      assert.equal(ids["trace-retry"].textContent, bundle.receipt_id);
      assert.equal(ids["trace-conflict"].textContent, trace.conflict.error);
      assert.deepEqual(JSON.parse(ids["trace-json"].textContent), trace);
    }
    assert.ok(message.textContent.toLowerCase().startsWith(name));
    assert.equal(ids["proof-check"].scrolled, undefined);
    assert.equal(ids["proof-actions"].hidden, false);
    assert.equal(fields.kid.textContent, JSON.parse(bundle.signing_input).kid);
    assert.equal(fields.receipt_id.textContent, bundle.receipt_id);
    assert.deepEqual(JSON.parse(ids["key-raw"].textContent), keys);
    assert.deepEqual(downloads.map((link) => link.href), [...files, "/proof/verify_receipt.py", "/proof/jcs.py"]);
    assert.ok(ids["proof-check-command"].textContent.endsWith("--expect-issuer " + bundle.issuer));
    assert.ok(ids["proof-download-command"].textContent.includes(origin + files[0]));
    assert.deepEqual(raw(), bundle);
    await verify.click();
    assert.equal(status.textContent, "signature valid");
    const validMessage = message.textContent;
    assert.ok(validMessage.toLowerCase().startsWith(name));
    assert.match(validMessage, /signature matches this key\. Confirm its owner separately\./);
    assert.match(validMessage, /receipt alone cannot prove call count/);
    assert.match(validMessage, query ? /settlement/ : /downstream effects/);
    assert.deepEqual(ids["proof-check"].scrolled, { block: "nearest", behavior: "instant" });
    const bars = ids["signature-bits"].d;
    assert.ok(bars.length);
    await tamper.click();
    assert.equal(status.textContent, "signature invalid");
    assert.doesNotMatch(message.textContent, /signature matches this key/);
    assert.equal(tamper.textContent, "Restore original");
    assert.equal(ids["signature-bits"].d, bars);
    assert.equal(fields.credits_charged.textContent, "0");
    assert.deepEqual(raw(), { ...bundle, signing_input:
      bundle.signing_input.replace('"credits_charged":"1"', '"credits_charged":"0"') });
    await verify.click();
    assert.equal(status.textContent, "signature invalid");
    await tamper.click();
    assert.equal(status.textContent, "signature valid");
    assert.equal(message.textContent, validMessage);
    assert.deepEqual(raw(), bundle);
    assert.deepEqual(requests, query && origin === published ? [...files, "/proof/retry-trace.json"] : files);
  });
}

test("local receipt checks survive missing or stale tab logs without using the published trace", async () => {
  for (const stored of [null, { ...trace, retry: { ...trace.retry, receipt_id: sample.receipt_id } }]) {
    const id = replayBundle.receipt_id;
    const { ids, requests, status, verify } = await showProof({
      bundle: replayBundle, keys: replayKeys, origin: local, query: "?sample=replay&run=" + id, stored,
    });
    assert.equal(ids["trace-record"].hidden, true);
    assert.equal(ids["results-link"].hidden, true);
    assert.match(ids["trace-note"].textContent, /no matching log/);
    await verify.click();
    assert.equal(status.textContent, "signature valid");
    assert.deepEqual(requests, ["receipt.json", "trust-keys.json"].map(file => "/_local/replay/" + id + "/" + file));
  }
});

test("a completed check does not scroll a reader back to offscreen controls", async () => {
  const { ids, verify, status } = await showProof();
  verify.getBoundingClientRect = () => ({ top: -90, bottom: -30 });
  await verify.click();
  assert.equal(status.textContent, "signature valid");
  assert.equal(ids["proof-check"].scrolled, undefined);
});

test("verification uses the exact signing input, including whitespace", async () => {
  const bundle = { ...publishedBundle, signing_input: publishedBundle.signing_input + " " };
  const { verify, status } = await showProof({ bundle });
  await verify.click();
  assert.equal(status.textContent, "signature invalid");
});

test("relabeling the wrapper or the snapshot cannot override the signed kid or expected metadata", async () => {
  for (const changes of [
    { bundle: { ...publishedBundle, kid: "wrong" } },
    { bundle: { ...publishedBundle, receipt_id: "wrong" } },
    { bundle: { ...publishedBundle, issuer: replayBundle.issuer } },
    { keys: { ...publishedKeys, issuer: replayKeys.issuer } },
    { keys: { ...publishedKeys, alg: "unknown" } },
    { bundle: { ...publishedBundle, canonicalization: "unknown" } },
    { bundle: replayBundle, keys: replayKeys, origin: local, query: "?sample=replay&run=rcpt-0123456789abcdef" },
  ]) {
    const { fields, status, ids } = await showProof(changes);
    assert.equal(fields.kid.textContent, sample.kid);
    assert.equal(status.textContent, "metadata mismatch");
    assert.equal(ids["proof-actions"].hidden, true);
  }
});

test("a key must be an unambiguous active Ed25519 match", async () => {
  const match = publishedKeys.keys.find((key) => key.kid === sample.kid);
  for (const keys of [[], [match, match], [{ ...match, status: "revoked" }], [{ ...match, alg: "unknown" }]]) {
    const { status } = await showProof({ keys: { ...publishedKeys, keys } });
    assert.equal(status.textContent, "key unavailable");
  }
});

for (const [name, origin, query] of [
  ["recorded payout", published, "?sample=replay"],
  ["local payout", local, "?sample=replay&run=" + replayBundle.receipt_id],
]) {
  test(name + " identifies the historical echo card and downloads when validation stops", async () => {
    for (const [reason, keys] of [
      ["metadata mismatch", { ...replayKeys, issuer: publishedKeys.issuer }],
      ["key unavailable", { ...replayKeys, keys: [] }],
    ]) {
      const { fields, ids, status, message, downloads } =
        await showProof({ origin, query, bundle: replayBundle, keys });
      assert.equal(status.textContent, reason);
      assert.match(message.textContent, /receipt and downloads.*historical echo sample/);
      assert.equal(ids["proof-actions"].hidden, true);
      assert.equal(ids["start-another"].hidden, origin !== local);
      assert.equal(ids["offline-warning"].hidden, false);
      assert.equal(ids["local-sample"].hidden, true);
      assert.equal(fields.receipt_id.textContent, sample.receipt_id);
      assert.equal(fields.tool.textContent, sample.tool);
      assert.deepEqual(downloads.slice(0, 2).map((link) => link.href),
        ["/proof/receipt.json", "/proof/trust-keys.json"]);
      assert.ok(ids["proof-check-command"].textContent.endsWith("--expect-issuer " + publishedBundle.issuer));
    }
  });
}

test("malformed samples, unavailable crypto and rejected key imports never return a signature verdict", async () => {
  for (const changes of [
    { bundle: { ...publishedBundle, signature: "!" } },
    { bundle: { ...publishedBundle, signing_input: "{" } },
    { bundle: { ...publishedBundle, signing_input: JSON.stringify({ ...sample, extra: "\uD800" }) } },
    { bundle: { ...publishedBundle, signing_input: publishedBundle.signing_input.replace(
      '"credits_charged"', '"credits_charged":"1","credits_charged"') } },
    { bundle: { ...publishedBundle, signing_input: publishedBundle.signing_input.padEnd(4100) } },
    { crypto: {} },
    { crypto: { subtle: { async importKey() { throw new Error("unsupported"); } } } },
  ]) {
    const { ids, verify } = await showProof(changes);
    if (verify.click) await verify.click();
    assert.equal(ids.inspector.dataset.result, "unavailable");
  }
});

test("a failed download leaves the embedded proof clearly identified as a sample", async () => {
  for (const unavailable of ["/proof/receipt.json", "/proof/trust-keys.json"]) {
    const { fields, status, message } = await showProof({ unavailable });
    assert.equal(fields.kid.textContent, sample.kid);
    assert.equal(status.textContent, "sample");
    assert.match(message.textContent, /Retry the downloads/);
  }
});

test("local runs require loopback, explicit replay, and a single valid ID", async () => {
  const query = "?sample=replay&run=" + replayBundle.receipt_id;
  for (const changes of [
    { origin: published, query },
    { origin: "http://127.0.0.1:8743", query },
    { origin: local, query: "?run=" + replayBundle.receipt_id },
    { origin: local, query: query + "&run=" + replayBundle.receipt_id },
    { origin: local, query: query + "%2F.." },
  ]) {
    const { requests, status } = await showProof(changes);
    assert.deepEqual(requests, []);
    assert.equal(status.textContent, "run unavailable");
  }
  const { message, ids } = await showProof({ query, origin: local,
    unavailable: "/_local/replay/" + replayBundle.receipt_id + "/receipt.json" });
  assert.match(message.textContent, /expired/);
  assert.equal(ids["offline-warning"].hidden, false);
  assert.equal(ids["copy-downloads"].hidden, true);
  assert.equal(ids["copy-check"].hidden, true);
});

test("documented verification commands expect the issuer the published receipt claims", () => {
  const documents = [
    "./proof/index.html",
    "./docs-src/proof-and-published-receipts.md",
    "./llm.txt",
    "./llms.txt",
    "./llms-full.txt",
  ];
  assert.equal(publishedKeys.issuer, publishedBundle.issuer);
  for (const relative of documents) {
    const text = readFileSync(new URL(relative, import.meta.url), "utf8");
    const issuers = [...text.matchAll(/--expect-issuer\s+(https:\/\/[^\s`<]+)/g)].map((match) => match[1]);
    assert.ok(issuers.length > 0, `${relative} documents no --expect-issuer`);
    for (const issuer of issuers) {
      assert.equal(issuer, publishedBundle.issuer, `${relative} expects ${issuer}`);
    }
  }
});
