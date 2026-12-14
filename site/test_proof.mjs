import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("./proof/proof.js", import.meta.url), "utf8");
const publishedBundle = JSON.parse(readFileSync(new URL("./proof/receipt.json", import.meta.url), "utf8"));
const publishedKeys = JSON.parse(readFileSync(new URL("./proof/trust-keys.json", import.meta.url), "utf8"));

const sampleKid = JSON.parse(publishedBundle.signing_input).kid;

async function showProof(bundle, keys, unavailable) {
  const field = { dataset: { proofField: "kid" }, textContent: sampleKid };
  const status = { textContent: "" };
  const message = { textContent: "" };
  const document = {
    querySelectorAll(selector) {
      if (selector === "[data-proof-field]") return [field];
      if (selector === "[data-proof-status]") return [status];
      if (selector === "[data-proof-message]") return [message];
      return [];
    },
  };
  runInNewContext(script, {
    document,
    async fetch(path) {
      return {
        ok: path !== unavailable,
        async json() { return path.includes("receipt") ? bundle : keys; },
      };
    },
  });
  await new Promise((resolve) => setImmediate(resolve));
  return { field, status, message };
}

test("proof key display and match use the signed kid", async () => {
  const bundle = { ...publishedBundle, kid: "" };
  const { field, status } = await showProof(bundle, publishedKeys);
  assert.equal(field.textContent, JSON.parse(bundle.signing_input).kid);
  assert.equal(status.textContent, "artifacts loaded");
});

test("proof page does not claim a matching key when the snapshot has none", async () => {
  const { field, status } = await showProof(publishedBundle, { ...publishedKeys, keys: [] });
  assert.equal(field.textContent, sampleKid);
  assert.equal(status.textContent, "key unavailable");
});

test("a failed download leaves the embedded proof clearly identified as a sample", async () => {
  for (const path of ["/proof/receipt.json", "/proof/trust-keys.json"]) {
    const { field, status, message } = await showProof(publishedBundle, publishedKeys, path);
    assert.equal(field.textContent, sampleKid);
    assert.equal(status.textContent, "sample");
    assert.match(message.textContent, /Retry the downloads/);
  }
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
