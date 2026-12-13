(function () {
  const byId = (id) => document.getElementById(id);
  const issueButton = byId("get-demo-key");
  const copyButton = byId("copy-demo-key");
  const status = byId("demo-key-status");
  const result = byId("demo-key-result");
  const keyInput = byId("demo-api-key");
  const walletId = byId("demo-wallet-id");
  const budgetCredits = byId("demo-budget-credits");
  const commands = byId("demo-commands");
  const copyCommands = byId("copy-demo-commands");
  const copyStatus = byId("demo-commands-status");

  issueButton.addEventListener("click", async () => {
    issueButton.disabled = true;
    status.textContent = "Requesting a demo key…";
    const issued = await demoClient.issue();
    if (!issued.data) {
      demoClient.showFailure(issued, status, issueButton);
      if (issued.code === 403) status.textContent += " Try the curl fallback below.";
      return;
    }

    const data = issued.data;
    keyInput.value = data.api_key;
    walletId.textContent = data.wallet_id;
    budgetCredits.textContent = String(data.budget_credits);
    copyCommands.disabled = false;
    result.hidden = false;
    status.textContent = "Demo key ready. Copy and store it now.";
  });

  copyButton.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(keyInput.value);
      status.textContent = "Demo key copied.";
    } catch {
      keyInput.focus();
      keyInput.select();
      status.textContent = "Copy was unavailable. The key is selected so you can copy it manually.";
    }
  });

  copyCommands.addEventListener("click", async () => {
    try {
      const text = demoClient.fillCommands(commands.textContent, keyInput.value, walletId.textContent);
      await navigator.clipboard.writeText(text);
      copyStatus.textContent = "Commands copied with your demo key and wallet ID.";
    } catch {
      byId("demo-command-block").focus();
      copyStatus.textContent = "Copy was unavailable. Copy the commands manually and replace the placeholders with your key and wallet ID.";
    }
  });
})();
