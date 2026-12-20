import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("./pilot/staging-check.js", import.meta.url), "utf8");
const window = {};
runInNewContext(source, { window });
const { evaluate } = window.AMWStagingCheck;
const confirmed = Object.freeze({ replay: "yes", counts: "yes", signature: "yes", outcome: "success", provider: "one" });

test("only all five positive observations agree across all 648 combinations", () => {
  const answers = ["", "yes", "no"];
  const states = { empty: 0, partial: 0, consistent: 0, unresolved: 0, review: 0 };
  for (const replay of answers) {
    for (const counts of answers) {
      for (const signature of answers) {
        for (const outcome of ["", "success", "uncertain", "other"]) {
          for (const provider of ["", "one", "none", "missing", "duplicate", "conflict"]) {
            const input = Object.freeze({ replay, counts, signature, outcome, provider });
            const { state, title, message } = evaluate(input);
            assert.ok(title && message);
            assert.ok(Object.hasOwn(states, state));
            states[state]++;
            const values = Object.values(input);
            const discrepancy = values.some(value => ["no", "other", "duplicate", "conflict", "none"].includes(value));
            if (discrepancy) {
              assert.equal(state, "review", JSON.stringify(input));
            } else if (outcome === "uncertain" || provider === "missing") {
              assert.equal(state, "unresolved", JSON.stringify(input));
            } else if (values.includes("")) {
              assert.equal(state, values.every(value => !value) ? "empty" : "partial");
            } else {
              assert.deepEqual(input, confirmed);
              assert.equal(state, "consistent");
            }
            if (state === "review" || state === "unresolved") assert.match(message, /Pause retries.*on hold/);
            if (outcome === "uncertain") assert.match(message, /delivery_uncertain.*Reconcile/);
            if (provider === "missing") assert.match(message, /inconclusive/);
            if (provider === "duplicate") assert.match(message, /Stop affected calls.*duplicate/);
            if (provider === "conflict") assert.match(message, /mismatched/);
            if (outcome === "other") assert.match(message, /Review the receipt outcome/);
          }
        }
      }
    }
  }
  assert.deepEqual(states, { empty: 1, partial: 30, consistent: 1, unresolved: 40, review: 576 });
});

test("an omitted or unsupported answer points to the remaining evidence", () => {
  for (const value of [undefined, null, {}, []]) assert.equal(evaluate(value).state, "empty");
  assert.equal(evaluate(Object.create(confirmed)).state, "empty");
  for (const [key, hint] of [
    ["replay", /receipt IDs/],
    ["counts", /dispatch.*debit/],
    ["signature", /trusted public key/],
    ["outcome", /outcome on the original receipt/],
    ["provider", /provider’s records/],
  ]) {
    const incomplete = { ...confirmed };
    delete incomplete[key];
    assert.equal(evaluate(incomplete).state, "partial");
    for (const value of ["", "unknown", "YES", true, 1, [confirmed[key]], null]) {
      const result = evaluate({ ...confirmed, [key]: value });
      assert.equal(result.state, "partial");
      assert.match(result.message, hint);
    }
  }
});

test("one matching effect leaves the original uncertain receipt unchanged", () => {
  const result = evaluate({ ...confirmed, outcome: "uncertain" });
  assert.equal(result.state, "unresolved");
  assert.match(result.message, /one matching action.*Keep the original delivery_uncertain receipt.*separate provider record/);
  assert.doesNotMatch(result.message, /did not happen|no effect/);
});

test("missing provider evidence stays unresolved and discrepancies stay visible", () => {
  const missing = evaluate({ ...confirmed, provider: "missing" });
  assert.equal(missing.state, "unresolved");
  assert.match(missing.message, /on hold/);
  const none = evaluate({ ...confirmed, provider: "none" });
  assert.match(none.message, /Pause retries.*did not happen/);
  const review = evaluate({ replay: "no", counts: "no", signature: "no", provider: "conflict" });
  assert.equal(review.state, "review");
  assert.match(review.message, /Pause retries.*receipt IDs.*debit.*signing key.*provider/);
  assert.equal(evaluate(confirmed).state, "consistent");
  assert.equal(evaluate({}).state, "empty");
});
