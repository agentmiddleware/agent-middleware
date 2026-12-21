(function () {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const inspector = byId("inspector");
  if (!inspector) return;

  const status = byId("proof-status");
  const message = document.querySelector("[data-proof-message]");
  const fields = document.querySelectorAll("[data-proof-field]");
  const verify = byId("proof-verify");
  const tamper = byId("proof-tamper");
  const params = new URLSearchParams(location.search);
  const replay = params.get("sample") === "replay";
  const run = params.get("run");
  const sampleName = replay ? (run ? "Local payout" : "Recorded payout") : "Historical echo";
  const local = location.origin === "http://127.0.0.1:8744";
  const issuer = replay ? "http://sandbox" : "https://api.thisisatest.tech";
  const receiptId = /^rcpt-[a-f0-9]{16}$/;
  const canonical = "awi-canonical-json/1";
  const algorithm = "Ed25519";

  function verdict(result, label, text) {
    inspector.dataset.result = result;
    status.textContent = label;
    message.textContent = text;
  }

  function rejectSample(label, reason) {
    // Validation stopped before displaySample could replace the embedded echo.
    if (replay) {
      byId("offline-warning").hidden = false;
      byId("start-another").hidden = !run;
      reason += " The receipt and downloads shown here belong to the historical echo sample.";
    }
    verdict("unavailable", label, reason);
  }

  // Only these two sample formats are accepted here. Use verify_receipt.py
  // for other bundles, including tagged signatures over large envelopes.
  function decode(value, size) {
    if (typeof value !== "string") throw new Error("Missing base64");
    const raw = atob(value);
    if (raw.length !== size || btoa(raw) !== value) throw new Error("Invalid base64");
    return Uint8Array.from(raw, (byte) => byte.charCodeAt(0));
  }

  function readSample(bundle, snapshot) {
    const original = bundle.signing_input;
    if (typeof original !== "string" || original.length > 4096 ||
        (globalThis.TextEncoder && new TextEncoder().encode(original).length > 4096)) {
      throw new Error("Unsupported signing input");
    }
    // These two sample payloads are flat string maps. Reject lone surrogates
    // before TextEncoder could replace them and verify different bytes.
    const claims = JSON.parse(original);
    if (!claims || !Array.isArray(snapshot.keys) ||
        Object.entries(claims).flat().some((value) =>
          typeof value !== "string" || /[\uD800-\uDFFF]/u.test(value)) ||
        !receiptId.test(claims.receipt_id) ||
        [...fields].some(({ dataset }) => {
          const value = claims[dataset.proofField];
          return typeof value !== "string" || !value;
        }) ||
        claims.tool !== (replay ? "sandbox.payout.send" : "partner.echo") ||
        !/^\d+$/.test(claims.credits_charged) ||
        !Number.isFinite(Date.parse(claims.created_at)) ||
        ![claims.request_hash, claims.response_hash].every((hash) => /^[a-f0-9]{64}$/.test(hash))) {
      throw new Error("Unexpected sample");
    }
    // The signed key ID selects the key. The outer labels are consistency
    // checks only. A snapshot downloaded here cannot authenticate its issuer.
    if (bundle.issuer !== issuer || snapshot.issuer !== issuer ||
        bundle.kid !== claims.kid || bundle.receipt_id !== claims.receipt_id ||
        (run !== null && run !== claims.receipt_id) ||
        [claims, bundle, snapshot].some((item) => item.alg !== algorithm) ||
        bundle.canonicalization !== canonical || snapshot.canonicalization !== canonical ||
        ("canonicalization" in claims && claims.canonicalization !== canonical)) {
      rejectSample("metadata mismatch",
        "The sample labels do not match the signed fields or expected issuer. No signature verdict is available.");
      return;
    }
    const keys = snapshot.keys.filter((key) => key?.kid === claims.kid);
    if (keys.length !== 1 || keys[0].status !== "active" || keys[0].alg !== algorithm) {
      rejectSample("key unavailable",
        "The snapshot needs one active Ed25519 key matching this receipt. No signature check ran.");
      return;
    }
    // Change a single digit and preserve all other bytes in the signed input.
    const altered = original.replace(/("credits_charged"\s*:\s*")(\d)/,
      (_, prefix, digit) => prefix + (Number(digit) ^ 1));
    const alteredClaims = JSON.parse(altered);
    if (alteredClaims.credits_charged === claims.credits_charged) {
      throw new Error("Cannot isolate signed amount");
    }
    return {
      claims, altered, alteredClaims,
      signature: decode(bundle.signature, 64),
      publicKey: decode(keys[0].public_key_b64, 32),
    };
  }

  function renderCopy(bundle, sample, changed) {
    const input = changed ? sample.altered : bundle.signing_input;
    const claims = changed ? sample.alteredClaims : sample.claims;
    fields.forEach((field) => { field.textContent = claims[field.dataset.proofField]; });
    byId("previous-charge").hidden = !changed;
    byId("receipt-state").textContent = changed ? "Edited copy" : "Original";
    inspector.dataset.edited = String(changed);
    tamper.textContent = changed ? "Restore original" : "Tamper with copy";
    byId("receipt-raw").textContent = JSON.stringify({ ...bundle, signing_input: input }, null, 2);
    return input;
  }

  function enableCheck(bundle, sample) {
    if (!globalThis.crypto?.subtle || !globalThis.TextEncoder) {
      verdict("unavailable", "check unavailable",
        "Your browser cannot run this signature check here. Use the offline verifier below.");
      return;
    }

    const encoder = new TextEncoder();
    let changed = false;
    let pending = false;
    async function check(edit) {
      if (pending) return;
      pending = true;
      const focused = document.activeElement;
      verify.setAttribute("aria-disabled", "true");
      tamper.setAttribute("aria-disabled", "true");
      verdict("pending", "checking", "Checking the signed bytes with the sample’s public key.");
      try {
        if (edit) changed = !changed;
        const input = renderCopy(bundle, sample, changed);
        const key = await crypto.subtle.importKey("raw", sample.publicKey, algorithm, false, ["verify"]);
        const valid = await crypto.subtle.verify(algorithm, key, sample.signature, encoder.encode(input));
        if (valid) {
          verdict("valid", "signature valid",
            `${sampleName}. The signature matches this key. Confirm its owner separately. ` +
            `This receipt alone cannot prove call count or ${replay ? "settlement" : "downstream effects"}.`);
        } else {
          verdict("invalid", "signature invalid", changed
            ? `The charge changed from ${sample.claims.credits_charged} to ${sample.alteredClaims.credits_charged}. The original signature no longer matches.`
            : "The original receipt failed verification against this key. Do not rely on it.");
        }
      } catch {
        // An unsupported algorithm or failed verifier is never evidence of tampering.
        verdict("unavailable", "check unavailable",
          "This browser could not complete the Ed25519 check. Use the offline verifier below.");
      } finally {
        pending = false;
        verify.removeAttribute("aria-disabled");
        tamper.removeAttribute("aria-disabled");
        // Keep the controls and result together unless the reader has moved on.
        const button = (edit ? tamper : verify).getBoundingClientRect();
        if (document.activeElement === focused && button.bottom > 0 && button.top < innerHeight) {
          byId("proof-check").scrollIntoView({ block: "nearest", behavior: "instant" });
        }
      }
    }
    verify.addEventListener("click", () => check(false));
    tamper.addEventListener("click", () => check(true));
    byId("proof-actions").hidden = false;
    verdict("ready", "ready to verify",
      `${sampleName}. Your browser checks the signature locally with the supplied public key.`);
  }

  function enableCopy(buttonId, commandId) {
    if (!globalThis.navigator?.clipboard?.writeText) return;
    const button = byId(buttonId);
    const label = button.textContent;
    let reset;
    button.hidden = false;
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(byId(commandId).textContent);
        button.textContent = "Copied";
      } catch {
        button.textContent = "Select and copy the text above";
      }
      clearTimeout(reset);
      reset = setTimeout(() => { button.textContent = label; }, 3000);
    });
  }

  async function readFiles(paths) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      return await Promise.all(paths.map(async path => {
        const response = await fetch(path, {
          credentials: "omit", redirect: "error", cache: "no-store", signal: controller.signal,
        });
        if (!response.ok) throw new Error("File unavailable");
        return response.json();
      }));
    } finally {
      clearTimeout(timeout);
      controller.abort();
    }
  }

  // Both the receipt above the results and the log within them can change
  // height. Preserve the fragment only while the reader is still on it.
  function alignedResults() {
    const results = byId("retry-results");
    if (location.hash !== "#retry-results" || document.activeElement !== results) return null;
    const top = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop);
    return Math.abs(results.getBoundingClientRect().top - top) < 2 ? results : null;
  }

  // Observations are separate from the signed fields. A missing log must
  // never disable signature verification or substitute another run's totals.
  async function showResults(bundle) {
    const evidence = globalThis.AMWRetryEvidence;
    byId("trace-note").textContent = "Looking for a test log matching this receipt…";
    let trace;
    try {
      const data = run ? evidence.localTrace() : (await readFiles(["/proof/retry-trace.json"]))[0];
      trace = evidence.checkRun(data, bundle);
    } catch {
      byId("trace-note").textContent = (run
        ? "This tab has no matching log for the local payout."
        : "The recorded test log is unavailable or does not match this receipt.") +
        " You can still verify the signature. The receipt alone cannot establish how many times the tool ran.";
      return;
    }
    byId("trace-source").textContent = sampleName + " · Test log";
    byId("trace-calls").textContent = trace.conflict.dispatches + " tool call.";
    byId("trace-debits").textContent = trace.conflict.debits + " AMW debit.";
    byId("trace-key").textContent = trace.request_key;
    byId("trace-amount").textContent = byId("trace-repeat").textContent = "$" + trace.amount_usd;
    byId("trace-change").textContent = "$" + trace.changed_amount_usd;
    byId("trace-original").textContent = trace.original.receipt_id;
    byId("trace-retry").textContent = trace.retry.receipt_id;
    byId("trace-conflict").textContent = trace.conflict.error;
    byId("trace-json").textContent = JSON.stringify(trace, null, 2);
    const target = alignedResults();
    byId("trace-fallback").hidden = true;
    byId("trace-summary").hidden = byId("trace-record").hidden = byId("results-link").hidden = false;
    target?.scrollIntoView({ behavior: "instant" });
  }

  function displaySample(bundle, snapshot, sample, base) {
    const target = alignedResults();
    const { claims, signature } = sample;
    const date = claims.created_at.slice(0, 10);
    byId("sample-label").textContent = sampleName;
    byId("offline-sample").textContent = sampleName;
    byId("offline-id").textContent = claims.receipt_id;
    byId("sample-date").textContent = date + " UTC";
    byId("sample-date").dateTime = date;
    byId("previous-charge").textContent = claims.credits_charged;
    byId("request-hash").textContent = claims.request_hash;
    byId("response-hash").textContent = claims.response_hash;
    byId("key-raw").textContent = JSON.stringify(snapshot, null, 2);
    renderCopy(bundle, sample, false);

    // One bar per set bit, most significant bit first. The strip should
    // remain identical when the user changes a field, just like the signature.
    const bits = [...signature].map((byte) => byte.toString(2).padStart(8, "0")).join("");
    byId("signature-bits").setAttribute("d", [...bits].map((bit, x) =>
      bit === "1" ? "M" + (x + 0.5) + " 0v38" : "").join(""));
    for (const id of ["signature-strip", "key-json", "receipt-json", "signed-hashes"]) {
      byId(id).hidden = false;
    }

    if (replay) {
      byId("sample-context").textContent =
        "This sandbox payout used a local tool. No money moved. The expected issuer label is http://sandbox." +
        (run ? " Download the files before this local run expires." : "");
      document.querySelector('[href="/proof/receipt.json"]').href = base + "receipt.json";
      document.querySelector('[href="/proof/trust-keys.json"]').href = base + "trust-keys.json";
      byId("proof-check-command").textContent = byId("proof-check-command").textContent
        .replace("https://api.thisisatest.tech", issuer);
    }
    const origin = local || location.origin === "http://127.0.0.1:8743"
      ? location.origin : "https://www.agentmiddleware.dev";
    byId("proof-download-command").textContent = [...document.querySelectorAll("a[download]")]
      .map((link) => "curl -fsSLO " + origin + link.getAttribute("href")).join("\n");
    if (run) {
      byId("local-sample").hidden = false;
      byId("start-another").hidden = false;
    } else {
      byId(replay ? "replay-sample" : "echo-sample").setAttribute("aria-current", "page");
    }
    enableCopy("copy-downloads", "proof-download-command");
    enableCopy("copy-check", "proof-check-command");
    enableCheck(bundle, sample);
    target?.scrollIntoView({ behavior: "instant" });
    if (replay) showResults(bundle);
  }

  async function load() {
    byId("offline-static").hidden = true;
    byId("sample-links").hidden = false;
    // No user-controlled URL or hostname may participate in retrieval.
    if (run !== null && (!local || !replay || !receiptId.test(run) ||
        params.getAll("run").length !== 1 || params.getAll("sample").length !== 1)) {
      byId("offline-warning").hidden = false;
      byId("start-another").hidden = false;
      verdict("unavailable", "run unavailable",
        "Open a valid run on the local sandbox. Only the historical echo sample is shown here.");
      return;
    }
    const base = run ? "/_local/replay/" + run + "/" : replay ? "/proof/replay/" : "/proof/";
    if (replay) {
      byId("offline-loading").hidden = false;
      verdict("loading", "loading payout", "Waiting for the matching receipt and public key.");
    }
    try {
      const [bundle, snapshot] = await readFiles([base + "receipt.json", base + "trust-keys.json"]);
      const sample = readSample(bundle, snapshot);
      if (sample) displaySample(bundle, snapshot, sample, base);
    } catch {
      // Leave the build-time historical sample and its offline instructions intact.
      byId("offline-warning").hidden = !replay;
      byId("start-another").hidden = !run;
      verdict("unavailable", run ? "run unavailable" : "sample", run
        ? "This local run may have expired. Showing the historical echo sample instead."
        : "Could not read this receipt or key. Showing the historical echo sample. Retry the downloads before verifying offline.");
    } finally {
      byId("offline-loading").hidden = true;
    }
  }

  load();
})();
