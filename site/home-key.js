(function () {
  const byId = (id) => document.getElementById(id);
  const trigger = byId("home-key-trigger");
  const panel = byId("home-key-panel");
  const close = byId("home-key-close");
  const status = byId("home-key-status");
  const title = byId("home-key-title");
  const result = byId("home-key-result");
  const error = byId("home-key-error");
  const key = byId("home-key-value");
  const wallet = byId("home-wallet-value");
  const budget = byId("home-key-budget");
  const retry = byId("home-key-retry");
  const demo = byId("home-key-demo");
  const email = byId("home-key-email");
  const heroQuickstart = byId("home-hero-python");
  const copyHeroQuickstart = byId("home-hero-python-copy");
  const setupTrigger = byId("home-setup-key");
  const triggerLabel = trigger.textContent;
  let opener = trigger;

  const copyStatus = byId("home-hero-copy-status");
  const curl = byId("home-hero-curl");
  const curlCopy = byId("home-hero-curl-copy");
  curlCopy.addEventListener("click", () =>
    copy(curl.textContent, "Commands copied.", curl, copyStatus));
  curlCopy.hidden = false;

  // The local previews cannot issue hosted keys. Keep the commands open here
  // while the visitor gets credentials on the hosted page in another tab.
  if (typeof demoClient !== "undefined" && demoClient.preview) {
    for (const link of [byId("home-key-fallback"), byId("home-setup-key-curl")]) {
      link.href = "https://www.agentmiddleware.dev/demo-key/";
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "Get a demo key ↗";
      link.setAttribute("aria-label", "Get a demo key on the live site (opens in a new tab)");
    }
    return;
  }

  if (typeof demoClient === "undefined" || typeof panel.showModal !== "function") return;
  const { shellQuote } = demoClient;
  let pending = false;
  let issued = false;

  async function requestKey() {
    if (!panel.open) panel.showModal();
    // A user can close and reopen while waiting. Do not issue a second key.
    if (pending || issued || retry.disabled) return;
    pending = true;
    trigger.textContent = "Getting your key";
    title.textContent = "Getting your key";
    status.textContent = "Getting your key";
    result.hidden = true;
    error.hidden = true;
    close.focus();

    const outcome = await demoClient.issue();
    pending = false;
    trigger.textContent = triggerLabel;
    if (!outcome.data) {
      title.textContent = outcome.code === 429 ? "Demo key limit reached" : "Could not create a demo key";
      error.hidden = false;
      email.hidden = outcome.code !== 403 && outcome.code !== 404;
      demoClient.showFailure(outcome, status, retry);
      if (panel.open) (retry.disabled ? demo : retry).focus();
      return;
    }

    issued = true;
    trigger.textContent = setupTrigger.textContent = "View demo key";
    key.value = outcome.data.api_key;
    wallet.value = outcome.data.wallet_id;
    budget.textContent = String(outcome.data.budget_credits);
    copyHeroQuickstart.disabled = false;
    title.textContent = "Your demo key is ready";
    status.textContent = "Your demo key is ready";
    result.hidden = false;
  }

  async function copy(value, notice, fallback, target = status, unavailable = "Copy was unavailable. Select the text and copy it manually.") {
    try {
      await navigator.clipboard.writeText(value);
      target.textContent = notice;
    } catch {
      fallback.focus({ preventScroll: true });
      if (typeof fallback.select === "function") fallback.select();
      target.textContent = unavailable;
    }
    target.scrollIntoView?.({ block: "nearest" });
  }

  function setRevealed(input, button, label, revealed) {
    input.type = revealed ? "text" : "password";
    button.textContent = revealed ? "Hide" : "Reveal";
    button.setAttribute("aria-label", `${revealed ? "Hide" : "Reveal"} ${label}`);
    button.setAttribute("aria-pressed", String(revealed));
  }

  const revealKey = byId("home-key-reveal");
  const revealWallet = byId("home-wallet-reveal");
  function closePanel() {
    setRevealed(key, revealKey, "key", false);
    setRevealed(wallet, revealWallet, "wallet", false);
    panel.close();
    opener.focus();
  }

  for (const button of [trigger, setupTrigger]) {
    button.addEventListener("click", () => {
      opener = button;
      return requestKey();
    });
  }
  retry.addEventListener("click", requestKey);
  close.addEventListener("click", closePanel);
  demo.addEventListener("click", closePanel);
  byId("home-key-next").addEventListener("click", closePanel);
  panel.addEventListener("cancel", (event) => {
    event.preventDefault();
    closePanel();
  });
  // showModal makes the background inert. Wrap at the visible controls so
  // Tab also stays in the drawer when only the close button is available.
  panel.addEventListener("keydown", (event) => {
    if (event.key !== "Tab") return;
    const controls = [...panel.querySelectorAll("button, input, a[href]")]
      .filter((control) => !control.disabled && !control.closest("[hidden]"));
    const first = controls[0];
    const last = controls[controls.length - 1];
    if (event.target === (event.shiftKey ? first : last)) {
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
    }
  });
  revealKey.addEventListener("click", () =>
    setRevealed(key, revealKey, "key", key.type === "password"));
  revealWallet.addEventListener("click", () =>
    setRevealed(wallet, revealWallet, "wallet", wallet.type === "password"));
  byId("home-key-copy").addEventListener("click", () =>
    copy(key.value, "Key copied.", key, status, "Copy was unavailable. Reveal the key and copy it manually."));
  byId("home-wallet-copy").addEventListener("click", () =>
    copy(wallet.value, "Wallet copied.", wallet, status, "Copy was unavailable. Reveal the wallet ID and copy it manually."));
  byId("home-key-copy-both").addEventListener("click", () =>
    copy(`export AMW_API_KEY=${shellQuote(key.value)}\nexport AMW_WALLET_ID=${shellQuote(wallet.value)}`,
      "Key and wallet commands copied.", key, status,
      "Copy was unavailable. Copy Key and Wallet separately."));
  copyHeroQuickstart.addEventListener("click", () =>
    copy(demoClient.fillCommands(heroQuickstart.textContent, key.value, wallet.value),
      "Commands copied.", heroQuickstart, copyStatus,
      "Copy was unavailable. Copy the commands manually and replace the placeholders with your key and wallet ID."));

  // Keep the terminal path usable until the client and all handlers are ready.
  byId("home-key-fallback").hidden = true;
  trigger.hidden = false;
  byId("home-setup-key-curl").hidden = true;
  setupTrigger.hidden = false;
  copyHeroQuickstart.hidden = false;
  byId("home-copy-help").hidden = false;
})();
