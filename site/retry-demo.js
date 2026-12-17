// This is playback, not a client for production tools. Only the opt-in local
// server can run a fresh, isolated sandbox. All counts come from its trace.
(() => {
  "use strict";
  const byId = (id) => document.getElementById(id);
  const view = byId("lab-console");
  const action = byId("lab-action");
  const reset = byId("lab-reset");
  const fresh = byId("lab-fresh");
  const proof = byId("lab-proof");
  proof.href = "/proof/?sample=replay#inspector";
  const step = byId("lab-step");
  const parts = view.querySelectorAll("[data-part]");
  const partDetail = byId("lab-part");
  const counters = view.querySelector(".lab-counters");
  const notice = byId("lab-notice");
  const isPreview = location.origin === "http://127.0.0.1:8744";
  let trace;
  let startRequested = false;
  let local = false;

  async function read(path, options = {}) {
    const response = await fetch(path, {
      credentials: "omit", cache: "no-store", redirect: "error", ...options,
    });
    if (!response.ok) throw new Error("Unavailable");
    return response.json();
  }

  // The signed receipt and the independent test observations must refer to
  // one run. Signature verification is a separate action in the inspector.
  function checkRun(data, receipt) {
    const claims = JSON.parse(receipt.signing_input);
    const id = claims.receipt_id;
    if (!/^rcpt-[a-f0-9]{16}$/.test(id) || receipt.receipt_id !== id ||
        data.original.receipt_id !== id || data.retry.receipt_id !== id ||
        data.tool !== "sandbox.payout.send" || data.tool !== claims.tool ||
        receipt.issuer !== "http://sandbox" || claims.outcome !== "success" ||
        claims.created_at !== data.created_at || claims.credits_charged !== data.credits_charged ||
        data.changed_amount_usd === data.amount_usd || data.conflict.error !== "idempotency_key_reused" ||
        ![data.original, data.retry, data.conflict].every(row => row.dispatches === 1 && row.debits === 1) ||
        ![data.amount_usd, data.changed_amount_usd].every(value => /^\d+\.\d{2}$/.test(value)) ||
        !data.invoice || !data.request_key) throw new Error("Inconsistent evidence");
    return data;
  }

  function describePart(part) {
    const details = {
      agent: `The agent saves request key ${trace.request_key} for invoice ${trace.invoice} before sending.`,
      gateway: "AMW checks the permit and records the result. A matching retry stops here and recovers the signed receipt.",
      tool: `${trace.tool} records a simulated payout in memory. It never contacts a payment provider.`,
    };
    for (const node of parts) node.setAttribute("aria-pressed", String(node.dataset.part === part));
    partDetail.textContent = details[part] || "";
    partDetail.hidden = !part;
  }

  function show(stage) {
    const amount = "$" + trace.amount_usd;
    const changed = "$" + trace.changed_amount_usd;
    const states = {
      ready: ["Sandbox payout", "Send a payout, then lose the reply",
        `Follow ${amount} for invoice ${trace.invoice}. Select any part of the path to explore its role.`, "Send " + amount + " in sandbox"],
      original: ["01 / Response lost", "The tool responded. The agent timed out.",
        `The gateway recorded ${amount} for ${trace.invoice}. Retry with the same key and amount to recover the response.`, "Retry same request"],
      retry: ["02 / Receipt recovered", "Both receipt IDs match.",
        "AMW returned the original receipt without another tool call or debit. Try changing the amount with the same key.", "Change to " + changed],
      conflict: ["03 / Conflict", "The gateway rejected the change.",
        `The key already belongs to ${amount}. Changing the amount to ${changed} returned ${trace.conflict.error} before another dispatch.`, "Replay from start"],
    };
    const [label, title, story, next] = states[stage];
    view.dataset.step = stage;
    step.textContent = label;
    byId("lab-event").textContent = title;
    byId("lab-story").textContent = story;
    action.textContent = next;
    reset.hidden = stage === "ready";
    proof.hidden = stage === "ready" || stage === "original";
    counters.hidden = stage === "ready";
    if (!counters.hidden) {
      const result = trace[stage];
      byId("lab-sends").textContent = result.dispatches;
      byId("lab-debits").textContent = result.debits;
      byId("lab-first").textContent = trace.original.receipt_id;
      byId("lab-second").textContent = stage === "original" ? "Awaiting retry" : trace.retry.receipt_id;
    }
    describePart(null);
  }

  function useRun(data, receipt, isFresh) {
    trace = checkRun(data, receipt);
    local = isFresh;
    byId("lab-mode").textContent = local
      ? "Fresh local run. Step through the results. No money moved."
      : "Recorded sandbox run. No money moves.";
    const query = local ? "&run=" + encodeURIComponent(trace.original.receipt_id) : "";
    proof.href = "/proof/?sample=replay" + query + "#inspector";
    byId("lab-log").hidden = local;
    for (const node of parts) node.disabled = false;
    action.hidden = false;
    notice.textContent = "";
    show(local || startRequested ? "original" : "ready");
    startRequested = false;
  }

  for (const node of parts) {
    node.addEventListener("click", () => {
      describePart(node.getAttribute("aria-pressed") === "true" ? null : node.dataset.part);
    });
  }
  action.addEventListener("click", () => {
    const next = {ready: "original", original: "retry", retry: "conflict", conflict: "ready"};
    show(next[view.dataset.step]);
    // The counters and inspect link add height as the story unfolds.
    const controls = action.parentElement;
    if (controls.getBoundingClientRect().bottom > window.innerHeight) {
      controls.scrollIntoView({ block: "nearest" });
    }
  });
  reset.addEventListener("click", () => {
    show("ready");
    action.focus({ preventScroll: true });
  });
  byId("see-retry").addEventListener("click", () => {
    if (!trace) startRequested = true;
    else if (view.dataset.step === "ready") show("original");
  });

  async function prepare() {
    try {
      const [data, receipt] = await Promise.all([
        read("/proof/retry-trace.json"), read("/proof/replay/receipt.json"),
      ]);
      useRun(data, receipt, false);
    } catch {
      notice.textContent = "The recording could not be loaded. You can still check the published receipt.";
    }
    if (!isPreview) return;
    try {
      const health = await read("/_local/health");
      if (health.sandbox === true) fresh.hidden = false;
    } catch { /* A static preview has no local runner. */ }
  }

  fresh.addEventListener("click", async () => {
    if (!isPreview || fresh.disabled) return;
    fresh.disabled = reset.disabled = action.disabled = true;
    notice.textContent = "Running the gateway in a temporary sandbox…";
    try {
      const run = await read("/_local/retry", {
        method: "POST", headers: { "X-AMW-Demo": "run" },
      });
      useRun(run.trace, run.receipt, true);
      notice.textContent = "New results ready.";
    } catch {
      notice.textContent = "Fresh run unavailable. The displayed results have not changed.";
    } finally {
      fresh.disabled = reset.disabled = action.disabled = false;
    }
  });
  prepare();
})();
