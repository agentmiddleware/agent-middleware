import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { dirname } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const siteRoot = dirname(fileURLToPath(import.meta.url));

function python(code, input = null) {
  const result = spawnSync("python3", ["-c", `
import json
import sys
sys.path.insert(0, sys.argv[1])
import build_docs
payload = json.load(sys.stdin)
${code}
`, siteRoot], {
    input: JSON.stringify(input),
    encoding: "utf8",
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
  });
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout);
}

test("bold labels and task states render safely without executable markup", () => {
  const markup = python("print(json.dumps(build_docs.render_markdown(payload)))", [
    "**Status:** Draft",
    "- [ ] **Pending:** verify <script>alert(1)</script>",
    "- [x] Reviewed `source`",
    "- [X] Reviewed again",
  ].join("\n"));
  assert.match(markup, /<strong>Status:<\/strong> Draft/);
  assert.match(markup, /<input type="checkbox" disabled \/> <strong>Pending:<\/strong>/);
  assert.equal((markup.match(/type="checkbox" disabled checked/g) || []).length, 2);
  assert.match(markup, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.doesNotMatch(markup, /<script>/);
});

test("bold links preserve unsafe-destination rejection", () => {
  const result = python(`
try:
    build_docs.render_markdown(payload)
except build_docs.DocsBuildError:
    print(json.dumps({"rejected": True}))
else:
    print(json.dumps({"rejected": False}))
`, "**[unsafe](javascript:alert)**");
  assert.equal(result.rejected, true);
});

test("handbook is discoverable and renders all templates and internal anchors", () => {
  const pages = python("print(json.dumps(build_docs.build_docs()))");
  const path = "/docs/pilot-operations/";
  const page = pages["docs/pilot-operations/index.html"];
  assert.ok(page);
  assert.ok(pages["docs/index.html"].includes(`href="${path}"`));
  assert.ok(pages["docs/llms.txt"].includes(`https://www.agentmiddleware.dev${path}`));
  assert.ok(page.includes(`rel="canonical" href="https://www.agentmiddleware.dev${path}"`));
  assert.match(page, /href="\/docs\/pilot-operations\/" aria-current="page"/);
  assert.match(page, /<h2 id="6-incident-log-template">/);
  assert.match(page, /<h2 id="7-reconciliation-report-template">/);
  assert.match(page, /<strong>Status:<\/strong> Draft for operational approval/);
  assert.equal((page.match(/type="checkbox"/g) || []).length, 60);
  assert.equal((page.match(/type="checkbox" disabled checked/g) || []).length, 6);
  assert.doesNotMatch(page, /\*\*|\[ \]|\[x\]/);
  const ids = new Set([...page.matchAll(/\bid="([^"]+)"/g)].map((match) => match[1]));
  for (const match of page.matchAll(/href="#([^"]+)"/g)) {
    assert.ok(ids.has(match[1]), `missing anchor ${match[1]}`);
  }
});

test("handbook directory URL has an explicit canonical redirect", () => {
  const config = JSON.parse(readFileSync(new URL("./vercel.json", import.meta.url), "utf8"));
  assert.ok(config.redirects.some((rule) =>
    rule.source === "/docs/pilot-operations" &&
    rule.destination === "/docs/pilot-operations/" &&
    rule.permanent === true
  ));
  const sitemap = readFileSync(new URL("./sitemap.xml", import.meta.url), "utf8");
  assert.match(sitemap, /<loc>https:\/\/www\.agentmiddleware\.dev\/docs\/pilot-operations\/<\/loc>/);
});
