import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const siteRoot = dirname(fileURLToPath(import.meta.url));
const repoRoot = dirname(siteRoot);
const badgeAsset = "e2b-startups-badge-black.svg";
const badgeHref = "https://e2b.dev/startups";
const badgeAlt = "Sponsored by E2B for Startups";

function htmlFiles(directory) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    return entry.isDirectory() ? htmlFiles(path) : entry.name.endsWith(".html") ? [path] : [];
  });
}

function build(inspect) {
  mkdirSync(join(siteRoot, "dist"), { recursive: true });
  const temporary = mkdtempSync(join(siteRoot, "dist", "footer-sponsor-check-"));
  const output = join(temporary, "output");
  try {
    const result = spawnSync(
      "python3",
      ["-c", `
import json
import os
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import build_site
payload = json.load(sys.stdin)
build_site.DEFAULT_OUTPUT = Path(payload["output"])
os.environ.clear()
os.environ.update(payload["environment"])
raise SystemExit(build_site.main(["--output", payload["output"]]))
`, siteRoot],
      {
        cwd: repoRoot,
        input: JSON.stringify({
          output,
          environment: {
            PUBLIC_DISPLAY_NAME: "AMW build validation",
            PUBLIC_CONTACT_EMAIL: "build-validation@agentmiddleware.dev",
          },
        }),
        encoding: "utf8",
        env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
      },
    );
    assert.equal(result.status, 0, result.stderr);
    inspect(output);
  } finally {
    rmSync(temporary, { recursive: true, force: true });
  }
}

test("shared footer publishes the E2B for Startups badge on every page", () => {
  const footer = readFileSync(join(siteRoot, "partials", "footer.html"), "utf8");
  assert.match(footer, new RegExp(`href="${badgeHref}"`));
  assert.match(footer, new RegExp(`src="/${badgeAsset}"`));
  assert.match(footer, new RegExp(`alt="${badgeAlt}"`));

  build((output) => {
    assert.equal(existsSync(join(output, badgeAsset)), true);
    const pages = htmlFiles(output);
    assert.ok(pages.length > 0);
    for (const path of pages) {
      const markup = readFileSync(path, "utf8");
      assert.match(markup, new RegExp(`href="${badgeHref}"`));
      assert.match(markup, new RegExp(`src="/${badgeAsset}"`));
      assert.match(markup, new RegExp(`alt="${badgeAlt}"`));
    }
  });
});
