(function () {
  "use strict";

  const calculator = document.querySelector(".pilot-fit");
  if (!calculator) return;

  const fields = Array.from(calculator.querySelectorAll("input"));
  const summary = calculator.querySelector("[data-fit-summary]");
  const guidance = calculator.querySelector("[data-fit-guidance]");
  const next = calculator.querySelector("[data-fit-next]");
  const alternative = calculator.querySelector("[data-fit-alternative]");
  const dashboard = calculator.querySelector(".fit-dashboard");
  const load = document.getElementById("fit-example-load");
  const source = document.getElementById("fit-source");
  const money = new Intl.NumberFormat("en-US", {
    style: "currency", currency: "USD", maximumFractionDigits: 2
  });
  const cents = new Intl.NumberFormat("en-US", {
    useGrouping: false, maximumFractionDigits: 2
  });
  // These are the illustrative assumptions from the visible worked example.
  // No defaults, tracking, storage, network requests, or changes to mail links.
  const example = ["100000", "0.1", "50", "80", "2800"];
  let previous = null;

  function update() {
    next.hidden = alternative.hidden = dashboard.hidden = true;
    summary.hidden = false;
    guidance.textContent = "";
    for (const field of fields) {
      const invalid = field.validity.badInput ||
        (field.value !== "" && (!field.checkValidity() || !Number.isFinite(field.valueAsNumber)));
      field.setAttribute("aria-invalid", String(invalid));
    }
    const invalid = fields.find(field => field.getAttribute("aria-invalid") === "true");
    if (invalid) {
      summary.textContent = "Check the highlighted input.";
      guidance.textContent = invalid.id === "fit-actions" ? "Enter a whole number of actions, zero or higher." :
        invalid.max === "100" ? "Enter a percentage from 0 to 100." : "Use zero or a positive amount.";
      return;
    }
    if (fields.some(field => field.required && field.value === "")) {
      summary.textContent = "Estimate your avoided loss.";
      guidance.textContent = "Enter the four required values or load the worked example. Add monthly cost to see the break-even point.";
      return;
    }

    const [actions, rate, loss, reduction, cost] = fields.map(field => field.valueAsNumber);
    const duplicates = actions * (rate / 100);
    const avoidedDuplicates = duplicates * (reduction / 100);
    const currentLoss = duplicates * loss;
    const avoidedLoss = currentLoss * (reduction / 100);
    const remainingLoss = currentLoss * ((100 - reduction) / 100);
    const hasCost = fields[4].value !== "";
    const threshold = hasCost && avoidedDuplicates > 0 ? cost / avoidedDuplicates : 0;
    if (![currentLoss, avoidedLoss, remainingLoss, threshold].every(Number.isFinite)) {
      summary.textContent = "These values are too large to calculate. Use smaller estimates.";
      return;
    }

    summary.hidden = true;
    document.getElementById("fit-avoided").textContent = money.format(avoidedLoss);
    document.getElementById("fit-current").textContent = money.format(currentLoss);
    document.getElementById("fit-remaining").textContent = money.format(remainingLoss);
    document.getElementById("fit-current-bar").style.width = currentLoss > 0 ? "100%" : "0%";
    document.getElementById("fit-remaining-bar").style.width = currentLoss > 0 ? (100 - reduction) + "%" : "0%";
    dashboard.hidden = false;
    if (avoidedDuplicates === 0) {
      guidance.textContent = "These assumptions imply no avoided duplicates. Duplicate prevention alone would not justify an added cost.";
      alternative.hidden = false;
    } else if (!hasCost) {
      guidance.textContent = "Add total monthly cost to compare it with the estimated avoided loss.";
    } else {
      // Use the cents shown in the readout when comparing rounded amounts.
      const difference = Number(cents.format(avoidedLoss)) - Number(cents.format(cost));
      const breakEven = " Break even at " + money.format(threshold) + " in loss per duplicate.";
      if (difference > 0) {
        guidance.textContent = "Estimated avoided loss exceeds monthly cost by " + money.format(difference) + "." + breakEven + " Validate these assumptions in staging.";
        next.hidden = false;
      } else {
        guidance.textContent = (difference === 0 ? "Estimated avoided loss equals monthly cost." :
          "Monthly cost exceeds estimated avoided loss by " + money.format(-difference) + ".") + breakEven;
        alternative.hidden = false;
      }
    }
  }

  function fill(values) {
    fields.forEach((field, i) => { field.value = values[i]; });
    load.textContent = previous ? "Restore inputs" : "Load example";
    source.textContent = previous ? "Example only" : "Your inputs";
    update();
  }

  load.addEventListener("click", () => {
    if (previous) {
      const saved = previous;
      previous = null;
      fill(saved);
    } else {
      previous = fields.map(field => field.value);
      fill(example);
    }
  });
  document.getElementById("fit-clear").addEventListener("click", () => {
    previous = null;
    fill(fields.map(() => ""));
    fields[0].focus();
  });
  calculator.addEventListener("input", () => {
    if (previous) source.textContent = "Edited example";
    update();
  });
  calculator.querySelector("[data-fit-inputs]").hidden = false;
  calculator.querySelector("[data-fit-result]").hidden = false;
  calculator.querySelector(".fit-actions").hidden = false;
  update();
})();
