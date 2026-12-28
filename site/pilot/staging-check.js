// Summarize a visitor's observations for one completed remote staging test.
// Unknown answers never confirm a result. A discrepancy takes precedence.
(() => {
  "use strict";

  function evaluate(input) {
    const answer = (name, allowed) => {
      const value = input && Object.hasOwn(input, name) ? input[name] : "";
      return allowed.includes(value) ? value : "";
    };
    const replay = answer("replay", ["yes", "no"]);
    const counts = answer("counts", ["yes", "no"]);
    const signature = answer("signature", ["yes", "no"]);
    const outcome = answer("outcome", ["success", "uncertain", "other"]);
    const provider = answer("provider", ["one", "none", "missing", "duplicate", "conflict"]);

    const issues = [];
    if (replay === "no") issues.push("Compare the original and retry receipt IDs.");
    if (counts === "no") issues.push("Reconcile the dispatch and wallet debit counts.");
    if (signature === "no") issues.push("Check the original receipt and trusted signing key.");
    if (outcome === "other") issues.push("Review the receipt outcome and any refund or debit.");
    if (provider === "none") issues.push("Reconcile the provider’s confirmation that the action did not happen.");
    if (provider === "duplicate") issues.unshift("Stop affected calls and escalate the duplicate provider effects immediately.");
    if (provider === "conflict") issues.push("Compare the mismatched provider record with the original request.");

    const review = issues.length > 0;
    const uncertain = outcome === "uncertain";
    if (review || uncertain || provider === "missing") {
      if (uncertain) {
        issues.push(provider === "one"
          ? "The provider shows one matching action. Keep the original delivery_uncertain receipt. Reconcile it with the separate provider record."
          : "The receipt still says delivery_uncertain. Reconcile it with the provider.");
      }
      if (provider === "missing") issues.push("Provider records are inconclusive. Ask the provider to confirm what happened.");
      if (!provider) issues.push("Check the provider’s records before drawing a conclusion.");
      return {
        state: review ? "review" : "unresolved",
        title: review ? "Stop and review" : uncertain ? "Delivery needs reconciliation" : "Provider outcome unconfirmed",
        message: "Pause retries. Keep the action on hold. " + issues.join(" "),
      };
    }
    if (!replay && !counts && !signature && !outcome && !provider) {
      return {
        state: "empty",
        title: "Start with one staging run",
        message: "Choose “Not checked” for anything you haven’t verified. Your answers stay on this page unless you copy them.",
      };
    }
    if (replay === "yes" && counts === "yes" && signature === "yes" && outcome === "success" && provider === "one") {
      return {
        state: "consistent",
        title: "Evidence agrees for this run",
        message: "You reported matching receipt IDs, a verified success receipt, one gateway dispatch, one wallet debit and one effect in the provider’s records.",
      };
    }
    return {
      state: "partial",
      title: "More evidence needed",
      message: !replay ? "Compare the original and retry receipt IDs." :
        !counts ? "Check for one gateway dispatch and one wallet debit across both attempts." :
        !signature ? "Verify the original receipt offline with a separately trusted public key." :
        !outcome ? "Read the outcome on the original receipt. A valid signature alone cannot confirm success." :
        "Check the provider’s records. The receipt alone cannot establish the downstream outcome.",
    };
  }

  window.AMWStagingCheck = Object.freeze({ evaluate });
})();
