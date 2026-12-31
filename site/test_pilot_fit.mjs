import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("./pilot-fit.js", import.meta.url), "utf8");
const markup = readFileSync(new URL("./pilot/index.html", import.meta.url), "utf8");

// Exercise the actual calculator in markup order. Browser tests cover native input validity.
function calculator() {
  const nodes = new Map();
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, {
      style: {},
      addEventListener(event, handler) { this[event] = handler; },
    });
    return nodes.get(id);
  }
  const fields = Array.from(markup.matchAll(/<input id="(fit-[^"]+)"[^>]*>/g), ([tag, id]) => ({
    id, value: "", required: /\brequired\b/.test(tag), validity: {},
    get valueAsNumber() { return this.value === "" ? NaN : Number(this.value); },
    checkValidity() { return true; },
    setAttribute(key, value) { this[key] = value; },
    getAttribute(key) { return this[key]; },
  }));
  const form = node(".pilot-fit");
  form.querySelectorAll = () => fields;
  form.querySelector = node;
  runInNewContext(script, { document: { querySelector: node, getElementById: node } });
  node("fit-example-load").click();
  function edit(values) {
    for (const [key, value] of Object.entries(values)) {
      fields.find(field => field.id === "fit-" + key).value = String(value);
    }
    form.input();
  }
  return { node, edit };
}

test("unknown cost and reduction do not imply zero or trigger a recommendation", () => {
  const { node, edit } = calculator();
  assert.equal(node("fit-required").textContent, "56%");
  edit({ cost: "", reduction: "" });
  assert.equal(node("fit-current").textContent, "$5,000.00");
  assert.equal(node("fit-break-even").hidden, true);
  assert.equal(node("fit-scenario").hidden, true);
  assert.equal(node("[data-fit-next]").hidden, true);
  assert.equal(node("[data-fit-alternative]").hidden, true);
  edit({ cost: 2800 });
  assert.equal(node("fit-required").textContent, "56%");
  assert.equal(node("fit-scenario").hidden, true);
  edit({ rate: 0.01 });
  assert.equal(node("fit-required").textContent, "560%");
  assert.match(node("[data-fit-guidance]").textContent, /cannot cover.*\$2,300\.00/);
  assert.equal(node("[data-fit-alternative]").hidden, false);
});

test("zero cost, no expected reduction and zero exposure have distinct outcomes", () => {
  const { node, edit } = calculator();
  edit({ reduction: 0 });
  assert.equal(node("fit-avoided").textContent, "$0.00");
  assert.equal(node("fit-required").textContent, "56%");
  edit({ cost: 0 });
  assert.equal(node("fit-required").textContent, "0%");
  edit({ loss: 0 });
  assert.equal(node("fit-break-even").hidden, true);
  assert.equal(node("fit-required").textContent, "");
  assert.equal(node("fit-current").textContent, "$0.00");
  assert.equal(node("[data-fit-next]").hidden, true);
});

test("a one-cent shortfall cannot round into a feasible 100% reduction", () => {
  const { node, edit } = calculator();
  edit({ reduction: 100, cost: 5000.01 });
  assert.equal(node("fit-required").textContent, ">100%");
  assert.match(node("[data-fit-guidance]").textContent, /cannot cover.*\$0\.01/);
  edit({ cost: 5000 });
  assert.equal(node("fit-required").textContent, "100%");
  assert.match(node("[data-fit-guidance]").textContent, /equals monthly cost/);
  edit({ cost: 4999.99 });
  assert.equal(node("fit-required").textContent, "<100%");
  assert.equal(node("[data-fit-next]").hidden, false);
  edit({ cost: 0.01 });
  assert.equal(node("fit-required").textContent, "<0.01%");
});
