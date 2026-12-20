// This is playback, not a client for production tools. Only the opt-in local
// server can run a fresh, isolated sandbox. All counts come from its trace.
(() => {
  "use strict";
  const byId = (id) => document.getElementById(id);
  const view = byId("lab-console");
  const action = byId("lab-action");
  const uncertain = byId("lab-uncertain");
  const decision = view.querySelector(".lab-decision");
  const reset = byId("lab-reset");
  const fresh = byId("lab-fresh");
  const proof = byId("lab-proof");
  const step = byId("lab-step");
  const parts = view.querySelectorAll("[data-part]");
  const partDetail = byId("lab-part");
  const counters = view.querySelector(".lab-counters");
  const notice = byId("lab-notice");
  const isPreview = location.origin === "http://127.0.0.1:8744";
  let trace;
  let startRequested = false;
  let local = false;

  function linkReceipt(id) {
    const query = id ? "&run=" + encodeURIComponent(id) : "";
    const href = "/proof/?sample=replay" + query + "#inspector";
    proof.href = href;
    byId("home-proof").href = href;
  }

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

  // Preserve the mode and the explanation when a control changes height.
  // At extreme zoom the primary control takes precedence over the whole group.
  function revealDecision() {
    const primary = proof.hidden ? action : proof;
    primary.focus({ preventScroll: true });
    decision.scrollIntoView({ block: "nearest", behavior: "instant" });
    const bounds = primary.getBoundingClientRect();
    if (bounds.top < 0 || bounds.bottom > window.innerHeight) {
      primary.scrollIntoView({ block: "center", behavior: "instant" });
    }
  }

  function show(stage) {
    const amount = "$" + trace.amount_usd;
    const changed = "$" + trace.changed_amount_usd;
    const states = {
      ready: ["Sandbox payout", "Follow a payout",
        `Step through the ${amount} request for invoice ${trace.invoice} and see what happens when the reply is lost.`, "Play " + amount + " payout"],
      original: ["01 / Response lost", "AMW recorded success",
        `The agent missed the ${amount} payout reply. Retry with the same key and payload to recover the receipt.`, "Retry request"],
      // A recovery rule, not a fabricated fourth trace or a new request.
      uncertain: ["Recovery guide", "If delivery is uncertain",
        "AMW charged the call and won’t resend it. Check the provider’s record to find out what happened. Never use a new key to check status.", "Back to saved result"],
      retry: ["02 / Receipt recovered", "Both receipt IDs match.",
        "AMW returned the original receipt without another tool call or debit.", "Try " + changed + " with this key"],
      conflict: ["03 / Conflict", "The gateway rejected the change.",
        `The key already belongs to ${amount}. Changing the amount to ${changed} returned ${trace.conflict.error} before another dispatch.`, "Replay from start"],
    };
    const [label, title, story, next] = states[stage];
    view.dataset.step = stage;
    const guidance = stage === "uncertain";
    byId("lab-mode").textContent = guidance
      ? "Guidance only"
      : local ? "Fresh local run. No money moved." : "Recorded sandbox. No money moves.";
    step.textContent = label;
    byId("lab-event").textContent = title;
    byId("lab-story").textContent = story;
    action.textContent = next;
    reset.hidden = stage === "ready";
    uncertain.hidden = stage !== "original";
    proof.hidden = stage !== "retry" && stage !== "conflict";
    action.classList.toggle("lab-primary", proof.hidden);
    counters.hidden = stage === "ready" || guidance;
    byId("lab-log").hidden = local || guidance;
    for (const node of parts) node.disabled = guidance;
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
    linkReceipt(local ? trace.original.receipt_id : null);
    action.hidden = false;
    notice.textContent = "";
    show(local || startRequested ? "original" : "ready");
  }

  for (const node of parts) {
    node.addEventListener("click", () => {
      describePart(node.getAttribute("aria-pressed") === "true" ? null : node.dataset.part);
    });
  }
  action.addEventListener("click", () => {
    const next = {ready: "original", original: "retry", uncertain: "original", retry: "conflict", conflict: "ready"};
    show(next[view.dataset.step]);
    revealDecision();
  });
  uncertain.addEventListener("click", () => {
    show("uncertain");
    revealDecision();
  });
  reset.addEventListener("click", () => {
    show("ready");
    revealDecision();
  });
  for (const link of document.querySelectorAll('a[href="#retry-demo"]')) {
    link.addEventListener("click", (event) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (!trace && view.dataset.step !== "unavailable") startRequested = true;
      else if (view.dataset.step === "ready") show("original");
      // Let native fragment navigation (including Back) finish before aligning the decision.
      requestAnimationFrame(() => {
        if (!startRequested && location.hash === "#retry-demo") revealDecision();
      });
    });
  }

  async function prepare() {
    linkReceipt();
    try {
      const [data, receipt] = await Promise.all([
        read("/proof/retry-trace.json"), read("/proof/replay/receipt.json"),
      ]);
      useRun(data, receipt, false);
    } catch {
      view.dataset.step = "unavailable";
      byId("lab-log").hidden = true;
      byId("lab-mode").textContent = "Published sample. No money moves.";
      byId("lab-event").textContent = "Recording unavailable";
      byId("lab-story").textContent = "You can still inspect the published payout receipt.";
      notice.textContent = "The recording could not be loaded.";
    }
    view.querySelector(".lab-message").setAttribute("aria-live", "polite");
    if (startRequested && document.activeElement === byId("retry-demo")) revealDecision();
    startRequested = false;
    if (!isPreview) return;
    try {
      const health = await read("/_local/health");
      if (health.sandbox === true) fresh.hidden = false;
    } catch { /* A static preview has no local runner. */ }
  }

  fresh.addEventListener("click", async () => {
    if (!isPreview || fresh.getAttribute("aria-disabled") === "true") return;
    fresh.setAttribute("aria-disabled", "true");
    reset.disabled = action.disabled = uncertain.disabled = true;
    const focused = document.activeElement;
    notice.textContent = "Running the gateway in a temporary sandbox…";
    try {
      const run = await read("/_local/retry", {
        method: "POST", headers: { "X-AMW-Demo": "run" },
      });
      useRun(run.trace, run.receipt, true);
      notice.textContent = "New results ready.";
    } catch {
      notice.textContent = "Fresh run unavailable. The displayed results have not changed.";
      return;
    } finally {
      fresh.removeAttribute("aria-disabled");
      reset.disabled = action.disabled = uncertain.disabled = false;
    }
    const bounds = fresh.getBoundingClientRect();
    if (document.activeElement === focused && bounds.bottom > 0 && bounds.top < innerHeight) {
      revealDecision();
    }
  });
  prepare();
})();
