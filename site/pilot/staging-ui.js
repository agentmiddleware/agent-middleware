// One staging run, selected by the reader. No receipt, calculator or mail data.
(() => {
  "use strict";
  const byId = id => document.getElementById(id);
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
  let revision = 0;

  function update() {
    revision++;
    message.textContent = "";
    manual.hidden = true;
    manual.value = "";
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
  copy.addEventListener("click", async () => {
    const current = revision;
    const text = summary();
    try {
      await navigator.clipboard.writeText(text);
      if (current !== revision) return;
      manual.hidden = true;
      message.textContent = "Summary copied.";
    } catch {
      // Keep an older clipboard request from restoring cleared answers.
      if (current !== revision) return;
      message.textContent = "Select and copy the summary below.";
      manual.value = text;
      manual.hidden = false;
      if (document.activeElement === copy) {
        manual.focus();
        manual.select();
      }
    }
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
