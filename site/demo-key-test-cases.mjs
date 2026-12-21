import assert from "node:assert/strict";
import test from "node:test";

// The same contract should hold regardless of which of the three UIs issued
// the request. Each suite supplies its own DOM and fetch stub.
export function checkIssuance(makePage, { trigger, retry = trigger, status, result }) {
  test("rate limit delays manual retry without issuing automatically", async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const page = makePage(() => ({
      status: 429,
      headers: { get(name) { assert.equal(name, "Retry-After"); return "1"; } },
    }));
    await page.click(trigger);
    assert.match(page.elements.get(status).textContent, /rate limited.*1 second/);
    assert.equal(page.elements.get(result).hidden, true);
    assert.equal(page.elements.get(retry).disabled, true);
    await page.click(retry);
    t.mock.timers.tick(999);
    assert.equal(page.elements.get(retry).disabled, true);
    t.mock.timers.tick(1);
    assert.equal(page.elements.get(retry).disabled, false);
    assert.equal(page.requests.length, 1);
    await page.click(retry);
    assert.equal(page.requests.length, 2);
  });

  test("503 offers a keyless sample and respects the delay without auto-issuing", async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const page = makePage(() => ({
      status: 503,
      headers: { get() { return "60"; } },
    }));
    await page.click(trigger);
    assert.match(page.elements.get(status).textContent, /published sample offline.*1 minute/);
    assert.equal(page.elements.get(result).hidden, true);
    assert.equal(page.elements.get(retry).disabled, true);
    t.mock.timers.tick(60000);
    assert.equal(page.elements.get(retry).disabled, false);
    assert.equal(page.requests.length, 1);
  });

  test("an unresponsive demo API times out and allows a manual retry", async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const page = makePage(({ signal }) => new Promise((resolve, reject) => {
      signal.addEventListener("abort", () => reject(signal.reason));
    }));
    const pending = page.click(trigger);
    t.mock.timers.tick(15000);
    await pending;
    assert.equal(page.requests[0][1].signal.aborted, true);
    assert.match(page.elements.get(status).textContent, /timed out/);
    assert.equal(page.elements.get(result).hidden, true);
    assert.equal(page.elements.get(retry).disabled, false);
    assert.equal(page.requests.length, 1);
  });

  test("malformed demo credentials or budget never enter the success state", async () => {
    for (const field of [{ api_key: " " }, { wallet_id: "id\n" }, { budget_credits: "none" }, { budget_credits: -1 }]) {
      const page = makePage(() => ({
        status: 201,
        async json() { return { api_key: "test_key", wallet_id: "wallet_test", budget_credits: 25, ...field }; },
      }));
      await page.click(trigger);
      assert.match(page.elements.get(status).textContent, /usable key/);
      assert.equal(page.elements.get(result).hidden, true);
      assert.equal(page.elements.get(retry).disabled, false);
      assert.equal(page.requests.length, 1);
    }
  });
}
