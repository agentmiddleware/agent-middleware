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
    const provider = answer("provider", ["one", "none", "missing", "conflict"]);

    const issues = [];
    if (replay === "no") issues.push("Compare the original and retry receipt IDs.");
    if (counts === "no") issues.push("Reconcile the dispatch and wallet debit counts.");
    if (signature === "no") issues.push("Check the original receipt and trusted signing key.");
    if (provider === "none") issues.push("Reconcile the gateway result with the provider’s confirmation that the action did not happen.");
    if (provider === "conflict") issues.push("Resolve conflicting or duplicate provider records.");
    if (issues.length) {
      return {
        state: "review",
        title: "Stop and review",
        message: "Pause retries. " + issues.join(" "),
      };
    }
    if (provider === "missing") {
      return {
        state: "unresolved",
        title: "Provider outcome unconfirmed",
        message: "A missing record can appear later. Keep the action on hold and ask the provider to confirm what happened.",
      };
    }
    if (!replay && !counts && !signature && !provider) {
      return {
        state: "empty",
        title: "Start with one staging run",
        message: "Choose “Not checked” for anything you haven’t verified. Your answers stay on this page unless you copy them.",
      };
    }
    if (replay === "yes" && counts === "yes" && signature === "yes" && provider === "one") {
      return {
        state: "consistent",
        title: "Evidence agrees for this run",
        message: "You reported matching receipt IDs, a valid signature, one gateway dispatch, one wallet debit and one effect in the provider’s records.",
      };
    }
    return {
      state: "partial",
      title: "More evidence needed",
      message: !replay ? "Compare the original and retry receipt IDs." :
        !counts ? "Check for one gateway dispatch and one wallet debit across both attempts." :
        !signature ? "Verify the original receipt offline with a separately trusted public key." :
        "Check the provider’s records. The receipt alone cannot establish the downstream outcome.",
    };
  }

  window.AMWStagingCheck = Object.freeze({ evaluate });
})();
