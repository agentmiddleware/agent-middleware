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

function inspectHtml(source, render = true) {
  return python(`
from html.parser import HTMLParser

class Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)

markup = build_docs.render_markdown(payload["source"]) if payload["render"] else payload["source"]
parser = Elements()
parser.feed(markup)
parser.close()
print(json.dumps({"markup": markup, "tags": parser.tags}))
`, { source, render });
}

test("bold labels and task states render safely without executable markup", () => {
  const { markup, tags } = inspectHtml([
    "**Status:** Draft",
    "- [ ] **Pending:** verify <script>alert(1)</script>",
    "- [x] Reviewed `source`",
    "- [X] Reviewed again",
  ].join("\n"));
  assert.match(markup, /<strong>Status:<\/strong> Draft/);
  assert.match(markup, /<input type="checkbox" disabled \/> <strong>Pending:<\/strong>/);
  assert.equal((markup.match(/type="checkbox" disabled checked/g) || []).length, 2);
  assert.match(markup, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.equal(tags.includes("script"), false);
});

test("HTML inspection recognizes mixed-case script elements with attributes", () => {
  const { tags } = inspectHtml('<ScRiPt src="/untrusted.js"></ScRiPt>', false);
  assert.deepEqual(tags, ["script"]);
});

for (const source of [
  "<script>alert(1)</script>",
  "<SCRIPT>alert(1)</SCRIPT>",
  '<ScRiPt src="/untrusted.js"></ScRiPt>',
  '**<SCRIPT src="/untrusted.js">alert(1)</SCRIPT>**',
  "`<SCRIPT>alert(1)</SCRIPT>`",
]) {
  test(`rendering escapes script markup structurally: ${source}`, () => {
    const { markup, tags } = inspectHtml(source);
    assert.equal(tags.includes("script"), false);
    assert.ok(markup.includes("&lt;"), "script input is escaped, not silently dropped");
  });
}

for (const [source, expected] of [
  ["**`a**b`**", "<p><strong><code>a**b</code></strong></p>"],
  ["**left `a**b` right**", "<p><strong>left <code>a**b</code> right</strong></p>"],
  ["`a**b`", "<p><code>a**b</code></p>"],
  ["**`<SCRIPT>`**", "<p><strong><code>&lt;SCRIPT&gt;</code></strong></p>"],
  ["**Status:** Draft", "<p><strong>Status:</strong> Draft</p>"],
  ["**[glob](https://example.com/**)**", '<p><strong><a href="https://example.com/**">glob</a></strong></p>'],
  ["**left [glob](https://example.com/a**b) right**", '<p><strong>left <a href="https://example.com/a**b">glob</a> right</strong></p>'],
  ["**literal [Required]**", "<p><strong>literal [Required]</strong></p>"],
  ["**unclosed `a**b`", "<p>**unclosed <code>a**b</code></p>"],
  ["**first** and **unclosed", "<p><strong>first</strong> and **unclosed</p>"],
]) {
  test(`bold preserves atomic code spans: ${source}`, () => {
    assert.equal(inspectHtml(source).markup, expected);
  });
}

test("handbook requires compromised-key disabling and original-attempt fencing", () => {
  const source = readFileSync(new URL("./docs-src/pilot-operations.md", import.meta.url), "utf8");
  assert.ok(source.includes('status="disabled"'));
  assert.ok(source.includes("Rotation or retirement alone is not sufficient"));
  assert.ok(source.includes("gateway/docs/key-management.md#compromise-response"));
  assert.ok(source.includes("Do not delay disabling a compromised signing key"));
  assert.ok(source.includes("If the original attempt may still resume or send, keep the operation quarantined"));
  assert.ok(source.includes("**Original-attempt fencing evidence / verified at (UTC):**"));
  assert.ok(source.includes("Original-attempt fencing was verified before any replacement was approved."));
  assert.ok(source.includes("fresh authoritative non-execution lookup after fencing completes and outstanding sends are resolved"));
  assert.ok(source.includes("**Post-fence lookup time / authority / finality evidence:**"));
});

test("bold links preserve unsafe-destination rejection", () => {
  const result = python(`
try:
    build_docs.render_markdown(payload)
except build_docs.DocsBuildError:
    print(json.dumps({"rejected": True}))
else:
    print(json.dumps({"rejected": False}))
`, "**[unsafe](javascript:alert**)**");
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
  assert.equal((page.match(/type="checkbox"/g) || []).length, 62);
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
