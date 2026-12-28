import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = name => readFileSync(new URL("./proof/" + name, import.meta.url), "utf8");
const script = source("retry-evidence.js");
const trace = JSON.parse(source("retry-trace.json"));
const payout = JSON.parse(source("replay/receipt.json"));
const echo = JSON.parse(source("receipt.json"));
const local = "http://127.0.0.1:8744";
const key = "amw:latest-local-payout";

function load(origin = local, storage = new Map()) {
  const access = [];
  const tab = {
    location: { origin },
    sessionStorage: {
      getItem(name) {
        access.push(["read", name]);
        return storage.get(name) ?? null;
      },
      setItem(name, value) {
        access.push(["write", name]);
        storage.set(name, value);
      },
    },
  };
  tab.window = tab;
  runInNewContext(script, tab);
  return { evidence: tab.AMWRetryEvidence, access };
}

test("a fresh run replaces one tab entry and retains only public trace fields", () => {
  const storage = new Map([[key, "stale"]]);
  const { evidence, access } = load(local, storage);
  const extra = structuredClone(trace);
  extra.receipt = payout;
  for (const stage of ["original", "retry", "conflict"]) extra[stage].extra = "omit";
  assert.deepEqual(structuredClone(evidence.rememberLocalRun(extra, payout)), trace);
  assert.deepEqual([...storage.keys()], [key]);
  assert.deepEqual(JSON.parse(storage.get(key)), trace);
  assert.deepEqual(structuredClone(evidence.localTrace()), trace);
  assert.deepEqual(access, [["write", key], ["read", key]]);
});

test("published and alternate preview origins never read or write trace storage", () => {
  for (const origin of ["https://www.agentmiddleware.dev", "http://127.0.0.1:8743", "http://localhost:8744"]) {
    const { evidence, access } = load(origin, new Map([[key, JSON.stringify(trace)]]));
    assert.deepEqual(structuredClone(evidence.rememberLocalRun(trace, payout)), trace);
    assert.equal(evidence.localTrace(), null);
    assert.deepEqual(access, []);
  }
});

test("blocked or unreadable tab storage does not prevent a fresh run", () => {
  const blocked = () => { throw new Error("Storage unavailable"); };
  const { evidence } = load(local, { get: blocked, set: blocked });
  assert.deepEqual(structuredClone(evidence.rememberLocalRun(trace, payout)), trace);
  assert.equal(evidence.localTrace(), null);
  for (const value of ["{", "[]", "false", "null"]) {
    assert.equal(load(local, new Map([[key, value]])).evidence.localTrace(), null);
  }
});

test("matching IDs from a different run do not qualify as evidence for this payout", () => {
  const stale = structuredClone(trace);
  stale.original.receipt_id = stale.retry.receipt_id = echo.receipt_id;
  const { evidence, access } = load(local, new Map([[key, JSON.stringify(stale)]]));
  assert.throws(() => evidence.checkRun(evidence.localTrace(), payout));
  assert.throws(() => evidence.checkRun(trace, echo));
  assert.throws(() => evidence.rememberLocalRun(stale, payout));
  assert.deepEqual(access, [["read", key]]);
});

test("malformed amounts, unsupported results and inconsistent totals never enter storage", () => {
  const { evidence, access } = load();
  for (const change of [
    { amount_usd: [trace.amount_usd] }, { amount_usd: "1.2" },
    { changed_amount_usd: trace.amount_usd }, { changed_amount_usd: "-" + trace.amount_usd },
    { invoice: [] }, { request_key: " " }, { credits_charged: Number(trace.credits_charged) },
    { original: { ...trace.original, dispatches: 2 } }, { retry: { ...trace.retry, debits: 2 } },
    { conflict: { ...trace.conflict, error: "delivery_uncertain" } },
  ]) {
    assert.throws(() => evidence.rememberLocalRun({ ...trace, ...change }, payout));
  }
  const claims = JSON.parse(payout.signing_input);
  const signing_input = JSON.stringify({ ...claims, outcome: "delivery_uncertain" });
  assert.throws(() => evidence.rememberLocalRun(trace, { ...payout, signing_input }));
  assert.deepEqual(access, []);
});
