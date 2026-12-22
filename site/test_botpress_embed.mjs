import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (relative) => readFileSync(new URL(relative, import.meta.url), "utf8");

const config = JSON.parse(read("./vercel.json"));
const cspEntries = config.headers.filter((entry) =>
  entry.headers.some((header) => header.key === "Content-Security-Policy"),
);
const cspOf = (entry) =>
  entry.headers.find((header) => header.key === "Content-Security-Policy").value;
const directivesOf = (csp) =>
  new Map(
    csp.split("; ").map((directive) => {
      const [name, ...sources] = directive.split(" ");
      return [name, sources];
    }),
  );

// The strict global policy is the first CSP rule and must stay byte-identical.
// Its source "/(.+)" requires at least one path character, so it matches every
// page and asset except the bare homepage path "/", which carries its own rule.
const STRICT_CSP =
  "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'self'; form-action 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; connect-src 'self' https://us.i.posthog.com https://api.agentmiddleware.dev https://cqtlzicxmaklslvxderm.supabase.co; manifest-src 'self'; upgrade-insecure-requests";

test("exactly two CSP rules exist: the strict global rule and the homepage rule", () => {
  assert.equal(cspEntries.length, 2);
  assert.equal(cspEntries[0].source, "/(.+)");
  assert.equal(cspEntries[1].source, "/");
});

test("global CSP is unchanged, with no Botpress origins and no unsafe-inline", () => {
  const csp = cspOf(cspEntries[0]);
  assert.equal(csp, STRICT_CSP);
  assert.doesNotMatch(csp, /botpress|bpcontent|unsafe-inline|unsafe-eval|\*/);
});

test("global source matches subpaths but not the bare homepage path", () => {
  const globalPattern = new RegExp(`^${cspEntries[0].source}$`);
  assert.equal(globalPattern.test("/"), false);
  assert.equal(globalPattern.test("/pilot/"), true);
  assert.equal(globalPattern.test("/styles.css"), true);
});

test("homepage rule repeats the non-CSP security headers of the global rule", () => {
  const keys = (entry) => entry.headers.map((header) => header.key);
  assert.deepEqual(keys(cspEntries[1]), keys(cspEntries[0]));
  for (const header of cspEntries[1].headers) {
    if (header.key === "Content-Security-Policy") continue;
    const global = cspEntries[0].headers.find((candidate) => candidate.key === header.key);
    assert.equal(header.value, global.value, header.key);
  }
});

test("homepage CSP widens only the approved Botpress directives", () => {
  const strict = directivesOf(STRICT_CSP);
  const home = directivesOf(cspOf(cspEntries[1]));

  assert.deepEqual(home.get("script-src"), [
    "'self'",
    "https://cdn.botpress.cloud",
    "https://files.bpcontent.cloud",
  ]);
  assert.deepEqual(home.get("connect-src"), [
    ...strict.get("connect-src"),
    "https://webchat.botpress.cloud",
  ]);
  assert.deepEqual(home.get("style-src"), ["'self'", "https://fonts.googleapis.com"]);
  // The approved exception is scoped to style elements on the homepage only.
  assert.deepEqual(home.get("style-src-elem"), [
    "'self'",
    "'unsafe-inline'",
    "https://fonts.googleapis.com",
  ]);
  assert.deepEqual(home.get("font-src"), ["'self'", "https://fonts.gstatic.com"]);

  for (const [name, sources] of strict) {
    if (["script-src", "connect-src", "style-src", "font-src"].includes(name)) continue;
    assert.deepEqual(home.get(name), sources, `${name} must stay as in the strict policy`);
  }
  assert.deepEqual(
    [...home.keys()].filter((name) => !strict.has(name)),
    ["style-src-elem"],
    "style-src-elem is the only new directive",
  );
  const csp = cspOf(cspEntries[1]);
  assert.doesNotMatch(csp, /unsafe-eval|\*/);
  assert.equal(csp.match(/unsafe-inline/g).length, 1, "unsafe-inline appears exactly once");
});

const INJECT = '<script src="https://cdn.botpress.cloud/webchat/v3.7/inject.js" defer></script>';
const CONFIG =
  '<script src="https://files.bpcontent.cloud/2025/08/20/22/20250820224742-U4AVK59V.js" defer></script>';

test("homepage embeds the Botpress webchat after the footer partial", () => {
  const html = read("./index.html");
  assert.equal(html.split(INJECT).length - 1, 1);
  assert.equal(html.split(CONFIG).length - 1, 1);
  assert.ok(html.indexOf("@@SITE_FOOTER@@") < html.indexOf(INJECT));
  assert.ok(html.indexOf(INJECT) < html.indexOf(CONFIG));
  assert.ok(html.indexOf(CONFIG) < html.indexOf("</body>"));
});

test("no other page or shared partial embeds Botpress", () => {
  for (const relative of [
    "./404.html",
    "./pilot/index.html",
    "./proof/index.html",
    "./compare/index.html",
    "./try/index.html",
    "./demo-key/index.html",
    "./concept/index.html",
    "./partials/footer.html",
    "./partials/nav.html",
  ]) {
    assert.doesNotMatch(read(relative), /botpress|bpcontent/i, relative);
  }
});
