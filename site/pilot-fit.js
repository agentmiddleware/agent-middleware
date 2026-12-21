(function () {
  "use strict";

  const calculator = document.querySelector(".pilot-fit");
  if (!calculator) return;

  const fields = Array.from(calculator.querySelectorAll("input"));
  const fieldErrors = {
    "fit-actions": "For actions per month, enter zero or a positive whole number.",
    "fit-rate": "Duplicate rate must be between 0% and 100%.",
    "fit-loss": "Net loss per duplicate must be zero or more.",
    "fit-cost": "Total monthly cost must be zero or more.",
    "fit-reduction": "Expected reduction must be between 0% and 100%.",
  };
  const summary = calculator.querySelector("[data-fit-summary]");
  const guidance = calculator.querySelector("[data-fit-guidance]");
  const next = calculator.querySelector("[data-fit-next]");
  const alternative = calculator.querySelector("[data-fit-alternative]");
  const dashboard = calculator.querySelector(".fit-dashboard");
  const viewEstimate = document.getElementById("fit-view");
  const breakEven = document.getElementById("fit-break-even");
  const required = document.getElementById("fit-required");
  const scenario = document.getElementById("fit-scenario");
  const load = document.getElementById("fit-example-load");
  const source = document.getElementById("fit-source");
  const estimate = document.getElementById("fit-estimate");
  const announcement = document.getElementById("fit-announcement");
  const money = new Intl.NumberFormat("en-US", {
    style: "currency", currency: "USD", maximumFractionDigits: 2
  });
  const cents = new Intl.NumberFormat("en-US", {
    useGrouping: false, maximumFractionDigits: 2
  });
  // These are the illustrative assumptions from the visible worked example.
  // No defaults, tracking, storage, network requests, or changes to mail links.
  const example = ["100000", "0.1", "50", "2800", "80"];
  let previous = null;

  // Keep the comparison and percentage consistent with the displayed cents.
  const rounded = amount => Number(cents.format(amount));

  function reductionNeeded(cost, exposure) {
    const percent = rounded(cost / exposure * 100);
    if (percent === 0 && cost > 0) return "<0.01%";
    if (percent === 100 && cost !== exposure) return cost > exposure ? ">100%" : "<100%";
    return percent + "%";
  }

  function update() {
    next.hidden = alternative.hidden = dashboard.hidden = viewEstimate.hidden = true;
    summary.hidden = false;
    guidance.textContent = "";
    const errors = [];
    for (const field of fields) {
      const invalid = field.validity.badInput ||
        (field.value !== "" && (!field.checkValidity() || !Number.isFinite(field.valueAsNumber)));
      field.setAttribute("aria-invalid", String(invalid));
      const error = document.getElementById(field.id + "-error");
      error.textContent = invalid ? fieldErrors[field.id] : "";
      error.hidden = !invalid;
      if (invalid) errors.push(error.textContent);
    }
    if (errors.length) {
      summary.textContent = errors.length === 1 ? "Check one input." : "Check " + errors.length + " inputs.";
      guidance.textContent = errors.join(" ");
      return;
    }
    if (fields.some(field => field.required && field.value === "")) {
      summary.textContent = "Estimate monthly duplicate losses.";
      guidance.textContent = "Enter actions, duplicate rate and net loss per duplicate, or load the example.";
      return;
    }

    const [actions, rate, loss, monthlyCost, reduction] = fields.map(field => field.valueAsNumber);
    const hasCost = Number.isFinite(monthlyCost);
    const hasEstimate = Number.isFinite(reduction);
    const duplicates = actions * (rate / 100);
    const currentLoss = rounded(duplicates * loss);
    const cost = hasCost ? rounded(monthlyCost) : null;
    const avoidedDuplicates = hasEstimate ? duplicates * (reduction / 100) : 0;
    const threshold = hasCost && avoidedDuplicates > 0 ? cost / avoidedDuplicates : null;
    if (!Number.isFinite(currentLoss) || (threshold !== null && !Number.isFinite(threshold)) ||
        (hasCost && currentLoss > 0 && !Number.isFinite(cost / currentLoss * 100))) {
      summary.textContent = "These values are too large to calculate. Use smaller estimates.";
      return;
    }

    summary.hidden = true;
    breakEven.hidden = !hasCost || currentLoss === 0;
    required.textContent = breakEven.hidden ? "" : reductionNeeded(cost, currentLoss);
    document.getElementById("fit-current").textContent = money.format(currentLoss);
    document.getElementById("fit-current-bar").style.width = currentLoss > 0 ? "100%" : "0%";
    scenario.hidden = !hasEstimate;
    const avoidedLoss = hasEstimate ? rounded(currentLoss * (reduction / 100)) : null;
    document.getElementById("fit-avoided").textContent = hasEstimate ? money.format(avoidedLoss) : "";
    document.getElementById("fit-remaining").textContent = hasEstimate ? money.format(currentLoss - avoidedLoss) : "";
    document.getElementById("fit-remaining-bar").style.width =
      hasEstimate && currentLoss > 0 ? (100 - reduction) + "%" : "0%";
    dashboard.hidden = viewEstimate.hidden = false;
    const perDuplicate = threshold === null || cost === 0 ? "" :
      " At your estimated reduction, the break-even loss is " + money.format(threshold) + " per duplicate.";
    if (currentLoss === 0) {
      const reason = duplicates === 0 ? "These inputs imply no avoided duplicates." :
        "Monthly duplicate losses round to zero.";
      guidance.textContent = reason + " There is no loss to offset an added cost.";
      alternative.hidden = !hasCost || cost === 0;
    } else if (!hasCost) {
      guidance.textContent = "Add total monthly cost to see the reduction needed to break even.";
    } else if (cost > currentLoss) {
      guidance.textContent = "Duplicate prevention alone cannot cover this cost. Even eliminating all duplicates leaves a monthly shortfall of " +
        money.format(cost - currentLoss) + "." + perDuplicate;
      alternative.hidden = false;
    } else if (!hasEstimate) {
      guidance.textContent = cost === 0 ? "There is no added cost to cover." :
        "Compare this target with the reduction you can measure in staging.";
    } else if (avoidedDuplicates === 0) {
      guidance.textContent = "These assumptions imply no avoided duplicates." +
        (cost > 0 ? " Duplicate prevention alone would not justify the added cost." : "");
      alternative.hidden = cost === 0;
    } else {
      const difference = avoidedLoss - cost;
      if (difference > 0) {
        guidance.textContent = "Estimated avoided loss exceeds monthly cost by " + money.format(difference) + "." + perDuplicate + " Validate these assumptions in staging.";
        next.hidden = false;
      } else {
        guidance.textContent = (difference === 0 ? "Estimated avoided loss equals monthly cost." :
          "Monthly cost exceeds estimated avoided loss by " + money.format(-difference) + ".") + perDuplicate;
        alternative.hidden = false;
      }
    }
  }

  // Update the chart while typing, but announce one short summary on commit.
  function announce() {
    const text = dashboard.hidden ? summary.textContent :
      "Monthly duplicate loss " + document.getElementById("fit-current").textContent + "." +
      (breakEven.hidden ? "" : " Reduction needed to break even " + required.textContent + ".") +
      (scenario.hidden ? "" : " Estimated avoided loss " + document.getElementById("fit-avoided").textContent + ".");
    if (announcement.textContent !== text) announcement.textContent = text;
  }

  function fill(values) {
    fields.forEach((field, i) => { field.value = values[i]; });
    load.textContent = previous ? "Restore inputs" : "Load example";
    source.textContent = previous ? "Example only" : "Your inputs";
    update();
    announce();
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
  calculator.addEventListener("change", announce);
  estimate.addEventListener("focus", () => {
    // Tab can center the tall chart with its headline above the viewport.
    if (estimate.matches(":focus-visible")) {
      estimate.scrollIntoView({ block: "start", behavior: "instant" });
    }
  });
  calculator.querySelector("[data-fit-inputs]").hidden = false;
  calculator.querySelector("[data-fit-result]").hidden = false;
  calculator.querySelector(".fit-actions").hidden = false;
  update();
})();
