// Match test observations to one payout. Only the receipt's signing_input
// is signed. The inspector checks that signature separately.
(() => {
  "use strict";
  const local = location.origin === "http://127.0.0.1:8744";
  const traceKey = "amw:latest-local-payout";

  function checkRun(data, receipt) {
    if (typeof receipt?.signing_input !== "string") throw new Error("Missing signing input");
    const claims = JSON.parse(receipt.signing_input);
    const id = claims.receipt_id;
    const { tool, request_key, invoice, amount_usd, changed_amount_usd,
      created_at, credits_charged, original, retry, conflict } = data;
    if (typeof id !== "string" || !/^rcpt-[a-f0-9]{16}$/.test(id) || receipt.receipt_id !== id ||
        original.receipt_id !== id || retry.receipt_id !== id ||
        tool !== "sandbox.payout.send" || tool !== claims.tool ||
        receipt.issuer !== "http://sandbox" || claims.outcome !== "success" ||
        typeof created_at !== "string" || !Number.isFinite(Date.parse(created_at)) ||
        claims.created_at !== created_at || claims.credits_charged !== credits_charged ||
        typeof credits_charged !== "string" || !/^\d+$/.test(credits_charged) ||
        changed_amount_usd === amount_usd || conflict.error !== "idempotency_key_reused" ||
        ![original, retry, conflict].every(row => row.dispatches === 1 && row.debits === 1) ||
        ![amount_usd, changed_amount_usd].every(value =>
          typeof value === "string" && /^(?:0|[1-9]\d*)\.\d{2}$/.test(value)) ||
        ![invoice, request_key].every(value => typeof value === "string" && value.trim())) {
      throw new Error("Inconsistent evidence");
    }

    // Keep only the public trace fields, even if the runner adds metadata.
    const observation = ({ receipt_id, dispatches, debits }) => ({ receipt_id, dispatches, debits });
    return {
      tool, request_key, invoice, amount_usd, changed_amount_usd, created_at, credits_charged,
      original: observation(original), retry: observation(retry),
      conflict: { error: conflict.error, dispatches: conflict.dispatches, debits: conflict.debits },
    };
  }

  function rememberLocalRun(data, receipt) {
    const trace = checkRun(data, receipt);
    if (local) {
      try {
        sessionStorage.setItem(traceKey, JSON.stringify(trace));
      } catch { /* A fresh run works even if the tab cannot retain its observations. */ }
    }
    return trace;
  }

  // Tab storage is untrusted. Call checkRun again with the selected receipt.
  function localTrace() {
    if (!local) return null;
    try {
      const trace = JSON.parse(sessionStorage.getItem(traceKey));
      return trace && typeof trace === "object" && !Array.isArray(trace) ? trace : null;
    } catch {
      return null;
    }
  }

  window.AMWRetryEvidence = Object.freeze({ checkRun, rememberLocalRun, localTrace });
})();
