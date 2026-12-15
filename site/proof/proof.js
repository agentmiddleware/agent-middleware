(function () {
  "use strict";

  const fieldNodes = Array.from(document.querySelectorAll("[data-proof-field]"));
  if (fieldNodes.length === 0) return;

  const statusNodes = document.querySelectorAll("[data-proof-status]");
  const messageNodes = document.querySelectorAll("[data-proof-message]");

  function setStatus(status, message) {
    statusNodes.forEach(function (node) {
      node.textContent = status;
    });
    messageNodes.forEach(function (node) {
      node.textContent = message;
    });
  }

  function showSample() {
    // Keep the fields embedded at build time if either download fails.
    setStatus(
      "sample",
      "The receipt or key snapshot could not be loaded. Showing the sample from this page. Retry the downloads before verifying offline."
    );
  }

  Promise.all([
    fetch("/proof/receipt.json", { credentials: "omit" }).then(function (response) {
      if (!response.ok) throw new Error("receipt unavailable");
      return response.json();
    }),
    fetch("/proof/trust-keys.json", { credentials: "omit" }).then(function (response) {
      if (!response.ok) throw new Error("key snapshot unavailable");
      return response.json();
    }),
  ])
    .then(function (artifacts) {
      const bundle = artifacts[0];
      const keyDocument = artifacts[1];
      if (typeof bundle.signing_input !== "string") {
        throw new Error("missing signed payload");
      }
      const claims = JSON.parse(bundle.signing_input);
      if (typeof claims.kid !== "string" || !claims.kid) {
        throw new Error("signed key id absent");
      }
      const matchingKey = Array.isArray(keyDocument.keys)
        ? keyDocument.keys.some(function (key) {
            return (key.kid || key.key_id) === claims.kid;
          })
        : false;
      if (!matchingKey) {
        setStatus(
          "key unavailable",
          "The downloaded snapshot has no matching key for this receipt. The sample below remains unverified."
        );
        return;
      }

      fieldNodes.forEach(function (node) {
        const value = claims[node.dataset.proofField];
        node.textContent = value === undefined || value === null ? "not signed" : String(value);
      });
      setStatus(
        "artifacts loaded",
        "The receipt and matching key snapshot loaded. Run the offline verifier for a cryptographic verdict."
      );
    })
    .catch(showSample);
})();
