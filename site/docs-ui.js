// The rendered directory doubles as the index, including on article pages.
(() => {
  "use strict";

  const finder = document.getElementById("docs-finder");
  const input = document.getElementById("docs-search");
  const clear = document.getElementById("docs-clear");
  const status = document.getElementById("docs-search-status");
  const results = document.getElementById("docs-results");
  const menu = document.querySelector(".docs-sidebar details");
  const normalize = (value) => value.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  const pages = Array.from(menu.querySelectorAll("a[data-description]"), (link) => ({
    link,
    title: normalize(link.textContent),
    text: normalize(link.textContent + " " + link.dataset.description),
  }));

  function search() {
    const query = input.value.trim();
    const phrase = normalize(query);
    const words = phrase.split(" ");
    clear.hidden = !input.value;
    menu.hidden = Boolean(query);
    results.replaceChildren();
    results.hidden = true;
    status.textContent = "";
    if (!query) return;

    // Prefer titles and contiguous phrases. Keep ties in documentation order.
    const matches = phrase ? pages.filter((page) =>
      words.every((word) => page.text.includes(word))
    ) : [];
    const rank = (page) => {
      if (page.title === phrase) return 3;
      if (words.every((word) => page.title.includes(word))) return 2;
      return Number(page.text.includes(phrase));
    };
    matches.sort((a, b) => rank(b) - rank(a));
    for (const { link } of matches) {
      const item = document.createElement("li");
      const result = document.createElement("a");
      const description = document.createElement("span");
      result.href = link.href;
      result.textContent = link.textContent;
      description.textContent = link.dataset.description;
      result.append(description);
      item.append(result);
      results.append(item);
    }
    results.hidden = !matches.length;
    status.textContent = matches.length
      ? matches.length + (matches.length === 1 ? " result" : " results")
      : "No matches. Try a tool name or a shorter search.";
  }

  function reset() {
    input.value = "";
    search();
    input.focus();
  }

  finder.addEventListener("keydown", (event) => {
    if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.key === "Escape" && input.value) {
      event.preventDefault();
      reset();
      return;
    }
    const links = Array.from(results.querySelectorAll("a"));
    if (!links.length || (event.target !== input && !links.includes(event.target))) return;
    if (event.key === "Enter" && event.target === input) {
      event.preventDefault();
      links[0].click();
    } else if (event.key === "ArrowDown" || (event.key === "ArrowUp" && event.target !== input)) {
      event.preventDefault();
      const index = links.indexOf(event.target) + (event.key === "ArrowDown" ? 1 : -1);
      (links[index] || input).focus();
    }
  });
  clear.addEventListener("click", reset);
  input.addEventListener("input", search);
  finder.hidden = false;
  search();

  // Leave code selectable with no JS or clipboard permission.
  for (const snippet of document.querySelectorAll(".docs-snippet")) {
    const pre = snippet.querySelector("pre");
    const copy = document.createElement("button");
    copy.type = "button";
    copy.textContent = "Copy";
    copy.setAttribute("aria-live", "polite");
    let timer;
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(pre.textContent);
        copy.textContent = "Copied";
      } catch {
        pre.focus();
        window.getSelection().selectAllChildren(pre);
        copy.textContent = "Copy manually";
      }
      clearTimeout(timer);
      timer = setTimeout(() => { copy.textContent = "Copy"; }, 3000);
    });
    snippet.append(copy);
  }
})();
