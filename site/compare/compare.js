(() => {
  "use strict";

  const table = document.getElementById("compare-matrix");
  const tools = document.getElementById("matrix-tools");
  const against = document.getElementById("compare-against");
  const focus = document.getElementById("compare-focus");
  const summary = document.getElementById("compare-summary");
  if (!table || !tools || !against || !focus || !summary) return;

  const compact = window.matchMedia("(max-width: 800px)");
  const columns = table.querySelectorAll("[data-option]");
  const rows = table.querySelectorAll("[data-focus]");
  let userPicked = false;

  // Keep the published table as the source for every view, including no JS.
  function update() {
    const pair = against.value !== "all";
    table.classList.toggle("matrix-pair", pair);
    for (const column of columns) {
      column.hidden = pair && column.dataset.option !== against.value;
      for (const row of rows) row.cells[column.cellIndex].hidden = column.hidden;
    }
    let count = 0;
    for (const row of rows) {
      row.hidden = focus.value !== "all" && row.dataset.focus !== focus.value;
      if (!row.hidden) count++;
    }
    const selection = pair ? against.selectedOptions[0].text : "all alternatives";
    summary.textContent = "Comparing Agent Middleware with " + selection + " across " + count + " capabilities.";
  }

  function useDefault() {
    if (userPicked) return;
    against.value = compact.matches ? "policy" : "all";
    update();
  }

  against.addEventListener("change", () => {
    userPicked = true;
    update();
  });
  focus.addEventListener("change", update);
  compact.addEventListener("change", useDefault);
  useDefault();
  tools.hidden = false;
})();
