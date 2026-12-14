import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (relative) => readFileSync(new URL(relative, import.meta.url), "utf8");

const config = JSON.parse(read("./vercel.json"));
const csp = config.headers
  .flatMap((entry) => entry.headers)
  .find((entry) => entry.key === "Content-Security-Policy").value;
const connectSources = csp
  .split("; ")
  .find((directive) => directive.startsWith("connect-src "))
  .split(" ")
  .slice(1);

// Mocked fetch tests cannot see the browser's CSP, so check the header itself.
for (const relative of ["./demo-client.js", "./home-key.js", "./demo-key/demo-key.js", "./try/try.js"]) {
  test(`CSP connect-src permits every origin ${relative} fetches`, () => {
    const origins = [...read(relative).matchAll(/fetch\(\s*["'`](https?:\/\/[^"'`]+)/g)]
      .map((match) => new URL(match[1]));
    const issuance = origins.filter((url) => url.pathname === "/v1/demo/keys");
    assert.equal(issuance.length, relative === "./demo-client.js" ? 1 : 0, "only the shared client issues keys");
    for (const url of origins) {
      assert.ok(
        connectSources.includes(url.origin),
        `${url.origin} is fetched by ${relative} but missing from connect-src`,
      );
    }
  });
}

for (const [page, script] of [["index.html", "home-key.js"], ["demo-key/index.html", "demo-key/demo-key.js"], ["try/index.html", "try/try.js"]]) {
  test(`${page} loads the shared demo client before the UI`, () => {
    const html = read(page);
    const client = html.indexOf('defer src="/demo-client.js');
    assert.ok(client >= 0 && client < html.indexOf('defer src="/' + script));
  });
}
