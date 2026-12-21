// All three entry points use the same issuance contract. Only a user action
// starts a POST, even when an earlier request timed out or was rate limited.
const demoClient = (() => {
  function attributionFields() {
    if (typeof captureAttribution === "function") {
      const fields = captureAttribution();
      persistAttribution(fields);
      // Same-origin referrers are sent on this request only.
      const referrer = fields.referrer || pageReferrer();
      if (referrer) fields.referrer = referrer;
      return fields;
    }
    // A failed analytics asset must not prevent a direct visit from working.
    const fields = {};
    const params = new URLSearchParams(location.search);
    for (const name of ["utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term"]) {
      const value = params.get(name)?.trim().slice(0, 128);
      if (value) fields[name] = value;
    }
    const referrer = document.referrer?.trim().slice(0, 512);
    if (referrer) fields.referrer = referrer;
    return fields;
  }

  function usableIssue(data) {
    const validId = (value) => typeof value === "string" && value.length > 0 &&
      value === value.trim() && !/[\x00-\x1f\x7f]/.test(value);
    const credits = data?.budget_credits;
    return validId(data?.api_key) && validId(data?.wallet_id) &&
      ((typeof credits === "number" && Number.isFinite(credits) && credits >= 0) ||
        (typeof credits === "string" && /^\d+(?:\.\d+)?$/.test(credits)));
  }

  function retryDelay(header) {
    if (!header) return 0;
    const seconds = /^\d+$/.test(header) ? Number(header) :
      Math.ceil((Date.parse(header) - Date.now()) / 1000);
    // Avoid overflowing setTimeout for an invalid or excessively long delay.
    return seconds > 0 && seconds <= 2147483 ? seconds : 0;
  }

  function waitMessage(seconds) {
    if (seconds < 60) return `Try again in ${seconds} second${seconds === 1 ? "" : "s"}.`;
    if (seconds === 60) return "Try again in 1 minute.";
    const reset = new Date(Date.now() + seconds * 1000);
    const localTime = reset.toLocaleString(undefined, {
      month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short",
    });
    return `Try again around ${localTime}.`;
  }

  async function issue() {
    const fields = attributionFields();
    const controller = new AbortController();
    const request = { method: "POST", credentials: "omit", signal: controller.signal };
    if (Object.keys(fields).length > 0) {
      request.headers = { "Content-Type": "application/json" };
      request.body = JSON.stringify(fields);
    }
    const deadline = setTimeout(() => controller.abort(), 15000);
    let response;
    try {
      response = await fetch("https://api.agentmiddleware.dev/v1/demo/keys", request);
      const code = response.status;
      if (code === 429 || code === 503) {
        const seconds = retryDelay(response.headers?.get("Retry-After"));
        const reason = code === 429 ? "Demo key requests are rate limited." :
          "Demo key issuance is temporarily unavailable. You can verify the published sample offline.";
        const advice = seconds ? waitMessage(seconds) : "Please try again later.";
        return { code, message: reason + " " + advice, seconds };
      }
      if (code === 403) return { code, message: "This page cannot issue demo keys right now." };
      if (code === 404) return { code, message: "The demo is off right now. Please try again later." };
      if (code !== 201) return { code, message: "Could not issue a demo key. Please try again later." };
      const data = await response.json();
      if (!usableIssue(data)) return { message: "The demo API did not return a usable key. Please try again later." };
      return { data, fields };
    } catch {
      if (controller.signal.aborted) return { message: "The demo key request timed out. Please try again later." };
      if (response) return { message: "The demo API returned an unreadable response. Please try again later." };
      return { message: "Could not reach the demo API. Check your connection and try again." };
    } finally {
      clearTimeout(deadline);
    }
  }

  function showFailure({ message, seconds }, status, button) {
    status.textContent = message;
    button.disabled = Boolean(seconds);
    if (seconds) {
      setTimeout(() => {
        button.disabled = false;
        status.textContent = "You can request a demo key again.";
      }, seconds * 1000);
    }
  }

  function shellQuote(value) {
    return "'" + value.replace(/'/g, "'\"'\"'") + "'";
  }

  // Only fill the clipboard payload. Leave the displayed commands unchanged.
  function fillCommands(template, key, wallet) {
    return template.replace(/'(YOUR_DEMO_KEY|YOUR_WALLET_ID)'/g,
      (_, field) => shellQuote(field === "YOUR_DEMO_KEY" ? key : wallet));
  }

  // The local walkthroughs can't issue hosted keys. Keep the terminal paths
  // usable and send visitors to the public site for browser-based issuance.
  const preview = ["127.0.0.1", "localhost"].includes(globalThis.location?.hostname) &&
    ["8743", "8744"].includes(globalThis.location?.port);
  return { issue, showFailure, shellQuote, fillCommands, preview };
})();
