(function () {
  if (typeof demoClient === "undefined" || demoClient.preview) return;
  const issueButton = document.getElementById("get-try-key");
  const status = document.getElementById("try-key-status");
  const result = document.getElementById("try-key-result");
  const keyInput = document.getElementById("try-api-key");
  const walletInput = document.getElementById("try-wallet-id");
  const emailInput = document.getElementById("try-email");
  const emailError = document.getElementById("try-email-error");

  async function onKeyIssued({ wallet_id, fields }) {
    const signup = { wallet_id, ...fields };

    const email = emailInput.value.trim();
    if (email) {
      if (email.length <= 254 && /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
        signup.email = email;
      } else {
        emailError.textContent = "That email address was not included. Your test key is ready.";
        emailError.hidden = false;
      }
    }

    try {
      await fetch("https://cqtlzicxmaklslvxderm.supabase.co/functions/v1/amw-test-signup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "omit",
        keepalive: true,
        body: JSON.stringify(signup),
      });
    } catch {
      // Signup is optional and never interrupts key issuance.
    }
  }

  issueButton.addEventListener("click", async () => {
    issueButton.disabled = true;
    status.textContent = "Requesting a test key…";

    const issued = await demoClient.issue();
    if (!issued.data) {
      demoClient.showFailure(issued, status, issueButton);
      return;
    }
    const { data, fields } = issued;
    keyInput.value = data.api_key;
    walletInput.value = data.wallet_id;
    result.hidden = false;
    status.textContent = "Test key ready. Copy it now.";
    void onKeyIssued({ wallet_id: data.wallet_id, fields });
  });

  function bindCredential(input, field, name) {
    const reveal = document.getElementById("reveal-try-" + field);
    const copy = document.getElementById("copy-try-" + field);
    function show(visible) {
      input.type = visible ? "text" : "password";
      reveal.textContent = visible ? "Hide" : "Reveal";
      reveal.setAttribute("aria-label", reveal.textContent + " " + name);
    }
    reveal.addEventListener("click", () => show(input.type === "password"));
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) show(false);
    });
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(input.value);
        show(false);
        status.textContent = name === "API key" ? "API key copied." : "Wallet ID copied.";
      } catch {
        if (input.type === "password") {
          reveal.focus();
          status.textContent = "Copy was unavailable. Reveal your " + name + " to copy it manually.";
        } else {
          input.focus();
          input.select();
          status.textContent = "Copy was unavailable. Your " + name + " is selected for manual copying.";
        }
      }
    });
  }
  bindCredential(keyInput, "key", "API key");
  bindCredential(walletInput, "wallet", "wallet ID");

  document.getElementById("try-key-fallback").hidden = true;
  document.getElementById("try-key-panel").hidden = false;
})();
