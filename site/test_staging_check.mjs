import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("./pilot/staging-check.js", import.meta.url), "utf8");
const window = {};
runInNewContext(source, { window });
const { evaluate } = window.AMWStagingCheck;
const confirmed = Object.freeze({ replay: "yes", counts: "yes", signature: "yes", provider: "one" });

test("only all four positive observations describe a consistent staging run", () => {
  const answers = ["", "yes", "no"];
  const states = { empty: 0, partial: 0, consistent: 0, unresolved: 0, review: 0 };
  for (const replay of answers) {
    for (const counts of answers) {
      for (const signature of answers) {
        for (const provider of ["", "one", "none", "missing", "conflict"]) {
          const input = Object.freeze({ replay, counts, signature, provider });
          const { state, title, message } = evaluate(input);
          assert.ok(title && message);
          assert.ok(Object.hasOwn(states, state));
          states[state]++;
          if (state === "consistent") assert.deepEqual(input, confirmed);
          if (state === "empty") assert.ok(Object.values(input).every(value => value === ""));
          if (provider === "conflict" || provider === "none" || Object.values(input).includes("no")) {
            assert.equal(state, "review", JSON.stringify(input));
          } else if (provider === "missing") {
            assert.equal(state, "unresolved", JSON.stringify(input));
          }
        }
      }
    }
  }
  assert.deepEqual(states, { empty: 1, partial: 14, consistent: 1, unresolved: 8, review: 111 });
});

test("an omitted or unsupported answer points to the remaining evidence", () => {
  for (const value of [undefined, null, {}, []]) assert.equal(evaluate(value).state, "empty");
  assert.equal(evaluate(Object.create(confirmed)).state, "empty");
  for (const [key, hint] of [
    ["replay", /receipt IDs/],
    ["counts", /dispatch.*debit/],
    ["signature", /trusted public key/],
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
