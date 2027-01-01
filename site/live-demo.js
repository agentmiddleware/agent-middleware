// Homepage live staging demo panel.
//
// The panel talks only to the same-origin /api/demo-receipt endpoint. The
// staging API key never reaches the browser: the endpoint holds it
// server-side, charges one bounded staging permit, and returns the receipt
// the gateway actually issued. When the endpoint reports the demo as
// unavailable (not switched on, cap reached, staging down), the panel shows
// that message and never renders a receipt.
(() => {
  const runButton = document.getElementById("live-demo-run");
  const status = document.getElementById("live-demo-status");
  const result = document.getElementById("live-demo-result");
  const receiptIdEl = document.getElementById("live-demo-receipt-id");
  const toolEl = document.getElementById("live-demo-tool");
  const creditsEl = document.getElementById("live-demo-credits");
  const creditsRow = document.getElementById("live-demo-credits-row");
  const echoEl = document.getElementById("live-demo-echo");
  const verifyButton = document.getElementById("live-demo-verify");
  const verdict = document.getElementById("live-demo-verdict");
  if (!runButton || !status || !result) return;

  let currentReceiptId = null;

  const say = (el, text) => {
    el.textContent = text || "";
  };

  async function call(payload) {
    const response = await fetch("/api/demo-receipt", {
      method: payload ? "POST" : "GET",
      credentials: "same-origin",
      headers: payload ? { "Content-Type": "application/json" } : undefined,
      body: payload ? JSON.stringify(payload) : undefined,
    });
    return response.json();
  }

  async function refreshStatus() {
    try {
      const data = await call(null);
      if (!data.available) {
        runButton.disabled = true;
        say(status, data.message || "The live staging demo is unavailable right now.");
      } else if (typeof data.remaining === "number") {
        say(status, `${data.remaining} live demo run${data.remaining === 1 ? "" : "s"} left in the demo budget.`);
      }
    } catch {
      runButton.disabled = true;
      say(status, "The live staging demo is unavailable right now.");
    }
  }

  runButton.addEventListener("click", async () => {
    runButton.disabled = true;
    say(status, "Calling the staging gateway…");
    result.hidden = true;
    say(verdict, "");
    try {
      const data = await call({ action: "run" });
      if (!data.available || !data.receipt) {
        say(status, data.message || "The live staging demo is unavailable right now.");
        return;
      }
      currentReceiptId = data.receipt.receipt_id;
      receiptIdEl.textContent = currentReceiptId;
      toolEl.textContent = data.receipt.tool || "partner.echo";
      if (typeof data.receipt.credits_charged === "number") {
        creditsEl.textContent = String(data.receipt.credits_charged);
        creditsRow.hidden = false;
      } else {
        creditsRow.hidden = true;
      }
      echoEl.textContent = data.echo || "(echo returned no text)";
      result.hidden = false;
      say(status, "Receipt issued by the staging gateway. Verify it below.");
    } catch {
      say(status, "The live staging demo did not answer. No receipt was issued.");
    } finally {
      runButton.disabled = false;
    }
  });

  verifyButton.addEventListener("click", async () => {
    if (!currentReceiptId) return;
    verifyButton.disabled = true;
    say(verdict, "Asking the staging gateway to verify…");
    try {
      const data = await call({ action: "verify", receipt_id: currentReceiptId });
      say(
        verdict,
        data.valid
          ? "Verified: the staging gateway confirms this receipt is genuine."
          : `Not verified${data.reason ? `: ${data.reason}` : "."}`,
      );
    } catch {
      say(verdict, "Verification did not answer. Try again in a moment.");
    } finally {
      verifyButton.disabled = false;
    }
  });

  refreshStatus();
})();
