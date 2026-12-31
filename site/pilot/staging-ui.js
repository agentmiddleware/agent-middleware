// The fixed pilot draft and the visitor's staging summary are separate actions.
(() => {
  "use strict";
  const byId = id => document.getElementById(id);

  function bindCopy(button, message, manual, label, getText) {
    let revision = 0;
    function reset() {
      revision++;
      message.textContent = "";
      manual.hidden = true;
      manual.value = "";
    }
    button.addEventListener("click", async () => {
      const focused = document.activeElement;
      reset();
      const current = revision;
      const text = getText();
      try {
        await navigator.clipboard.writeText(text);
        if (current !== revision) return;
        message.textContent = label === "draft" ? "Draft copied." : "Summary copied.";
      } catch {
        // A late response must never restore a cleared or superseded summary.
        if (current !== revision) return;
        message.textContent = "Select and copy the " + label + " below.";
        manual.value = text;
        manual.hidden = false;
      }
      // WebKit can focus a button's ancestor on click. Only follow the
      // result if the visitor has stayed on the original control or section.
      if (document.activeElement !== focused || !focused?.contains(button)) return;
      const rect = button.getBoundingClientRect();
      if (rect.bottom <= 0 || rect.top >= innerHeight) return;
      if (!manual.hidden) {
        manual.focus({ preventScroll: true });
        manual.select();
      }
      message.scrollIntoView({ block: manual.hidden ? "nearest" : "center", behavior: "instant" });
    });
    return reset;
  }

  function setupDraft() {
    const link = document.querySelector("#brief .pilot-contact .button-primary");
    const button = byId("pilot-copy");
    if (link?.protocol !== "mailto:" || !button) return;
    // Capture just the same two fixed fields the native mail client receives.
    const draft = new URL(link.href).searchParams;
    if (!draft.get("subject") || !draft.get("body")) return;
    const text = "Subject: " + draft.get("subject") + "\n\n" + draft.get("body");
    bindCopy(button, byId("pilot-copy-message"), byId("pilot-copy-text"), "draft", () => text);
    button.hidden = false;
  }
  setupDraft();

  // One staging run, selected by the reader. No receipt, calculator or mail data.
  const questions = byId("staging-questions");
  const model = window.AMWStagingCheck;
  if (!questions || !model) return;

  const result = byId("staging-result");
  const copy = byId("staging-copy");
  const clear = byId("staging-reset");
  const message = byId("staging-message");
  const manual = byId("staging-text");
  const groups = Array.from(questions.querySelectorAll("fieldset"));
  const back = byId("staging-return");
  const procedure = byId("staging-next");
  const progress = byId("staging-progress");
  const resetCopy = bindCopy(copy, message, manual, "summary", summary);

  function update() {
    resetCopy();
    const answers = {};
    for (const input of questions.querySelectorAll("input:checked")) {
      answers[input.name] = input.value;
    }
    const count = Object.values(answers).filter(Boolean).length;
    progress.textContent = count + " of " + groups.length + " answered";
    back.textContent = count === groups.length ? "Review answers" : "Go to first unchecked question";
    const { state, title, message: guidance } = model.evaluate(answers);
    result.dataset.state = state;
    byId("staging-verdict").textContent = title;
    byId("staging-guidance").textContent = guidance;
    procedure.hidden = state !== "review" && state !== "unresolved";
    byId("staging-brief").hidden = state !== "consistent";
    copy.disabled = clear.disabled = state === "empty";
  }

  function summary() {
    const rows = groups.map(group => {
      const question = group.querySelector("legend").textContent;
      const selected = group.querySelector("input:checked").closest("label").textContent;
      return question + " " + selected;
    });
    const lines = [
      "Agent Middleware | Staging checklist",
      progress.textContent,
      result.querySelector(".staging-limit").textContent,
      "", ...rows, "",
      byId("staging-verdict").textContent,
      byId("staging-guidance").textContent,
    ];
    if (!procedure.hidden) {
      const base = document.querySelector('link[rel="canonical"]').href;
      lines.push("", "Reconciliation steps", new URL(procedure.getAttribute("href"), base).href);
    }
    return lines.join("\n");
  }

  // Keep the legend visible with the selected answer, including at enlarged text sizes.
  function returnToChecks() {
    const input = questions.querySelector('input[value=""]:checked') ||
      questions.querySelector("input:checked");
    input.focus({ preventScroll: true });
    input.closest("fieldset").scrollIntoView({ block: "start", behavior: "instant" });
  }
  back.addEventListener("click", returnToChecks);
  byId("staging-view").addEventListener("click", () => {
    result.focus({ preventScroll: true });
    result.scrollIntoView({ block: "start", behavior: "instant" });
  });
  clear.addEventListener("click", () => {
    for (const group of groups) group.querySelector('input[value=""]').checked = true;
    update();
    returnToChecks();
  });
  questions.addEventListener("change", update);
  window.addEventListener("pageshow", update);
  update();
  byId("staging-manual").hidden = true;
  questions.hidden = result.hidden = false;
})();
