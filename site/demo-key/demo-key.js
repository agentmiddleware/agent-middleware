(function () {
  if (typeof demoClient === "undefined" || demoClient.preview) return;
  const byId = (id) => document.getElementById(id);
  const issueButton = byId("get-demo-key");
  const status = byId("demo-key-status");
  const result = byId("demo-key-result");
  const keyInput = byId("demo-api-key");
  const walletId = byId("demo-wallet-id");
  const budgetCredits = byId("demo-budget-credits");
  const commands = byId("demo-commands");
  const copyCommands = byId("copy-demo-commands");
  const copyStatus = byId("demo-commands-status");

  // Multi-tool gateways expose <namespace>.<sha256(upstream tool name)>.
  // Only substitute this known echo route. Never put an API-provided tool
  // name or host into a shell command.
  const echoAlias = "finance.e89d6b4a4f741ee8774ad05cddea15bbc9b730aac58cff0a161955d0b14faa01";
  const template = commands.textContent;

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
    walletId.value = data.wallet_id;
    budgetCredits.textContent = String(data.budget_credits);
    const tools = data.allowed_tools;
    const direct = tools == null || (Array.isArray(tools) && tools.includes("partner.echo"));
    const aliased = !direct && Array.isArray(tools) && tools.length === 1 && tools[0] === echoAlias;
    commands.textContent = aliased ? template.replaceAll("partner.echo", echoAlias) : template;
    copyCommands.disabled = !(direct || aliased);
    if (copyCommands.disabled) {
      copyStatus.textContent = "This key does not include the echo tool. The example commands cannot run with it.";
    } else if (aliased) {
      copyStatus.textContent = "These commands use the gateway’s registered name for partner.echo.";
    }
    result.hidden = false;
    status.textContent = "Demo key ready. Save your API key and wallet ID.";
  });

  function bindCredential(input, reveal, copy, name) {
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
  bindCredential(keyInput, byId("reveal-demo-key"), byId("copy-demo-key"), "API key");
  bindCredential(walletId, byId("reveal-demo-wallet"), byId("copy-demo-wallet"), "wallet ID");

  copyCommands.addEventListener("click", async () => {
    if (copyCommands.disabled) return;
    try {
      const text = demoClient.fillCommands(commands.textContent, keyInput.value, walletId.value);
      await navigator.clipboard.writeText(text);
      copyStatus.textContent = "Commands copied with your demo key and wallet ID.";
      copyStatus.scrollIntoView?.({ block: "nearest" });
    } catch {
      // Keep the instructions visible even when the command block spans several screens.
      byId("demo-command-block").focus({ preventScroll: true });
      copyStatus.textContent = "Copy was unavailable. Copy the commands manually and replace the placeholders with your key and wallet ID.";
      copyStatus.scrollIntoView?.({ block: "center" });
    }
  });

  byId("demo-key-fallback").hidden = true;
  byId("demo-key-panel").hidden = false;
  byId("demo-copy-help").hidden = false;
  copyCommands.hidden = false;
})();
