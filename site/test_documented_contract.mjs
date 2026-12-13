import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");

test("discovery, redirects and demo issuance use the public API origin", () => {
  const manifest = JSON.parse(read("./.well-known/agent.json"));
  const { redirects } = JSON.parse(read("./vercel.json"));
  const api = manifest.canonical_api;
  assert.equal(api, "https://api.agentmiddleware.dev");
  for (const link of [...Object.values(manifest.discovery), ...manifest.bootstrap_sequence,
    manifest.simulation_and_dependency_truth]) {
    assert.equal(new URL(link).origin, api, link);
  }
  for (const route of ["/mcp/tools.json", "/v1/discover", "/openapi.json", "/health/dependencies"]) {
    assert.equal(redirects.find(({ source }) => source === route)?.destination, api + route);
  }
  for (const file of ["./demo-client.js", "./index.html", "./demo-key/index.html"]) {
    assert.ok(read(file).includes(api + "/v1/demo/keys"), file);
  }
  for (const file of ["./partials/footer.html", "./.well-known/security.txt"]) {
    assert.ok(read(file).includes(api + "/SECURITY_LIMITATIONS.md"), file);
  }
  assert.equal(manifest.try_it.command, "make -C gateway prove-trust-plane");
  assert.match(read("../gateway/Makefile"), /^prove-trust-plane:/m);
});

test("request key guides distinguish argument conflicts from permit creation conflicts", () => {
  // These two cases are exercised end to end in gateway/tests/test_mcp_streamable.py.
  const errors = read("./docs-src/errors.md");
  const rows = errors.split("\n").filter((line) => line.startsWith("| `POST "));
  const response = (route, change) => {
    const candidates = rows.map((row) => row.split("|").map((cell) => cell.trim()))
      .filter(([, endpoint, cause]) => endpoint === route && change.test(cause));
    assert.equal(candidates.length, 1, route + " " + change);
    return candidates[0][3];
  };
  assert.equal(response("`POST /mcp`", /same tool/i), "JSON-RPC `-32603`");
  assert.equal(response("`POST /mcp`", /automatic Permit/i), "JSON-RPC `-32003`");
  assert.equal(response("`POST /mcp/messages`", /same tool/i), "JSON-RPC `-32603`");
  assert.equal(response("`POST /mcp/tools/{id}/invoke`", /same tool/i),
    'HTTP 409 with `{"detail":{"error":"idempotency_key_reused"}}`');
  assert.match(errors, /`error\.message`/);
  assert.match(errors, /`idempotency_key_reused`/);
  for (const path of ["./docs-src/calls-and-request-keys.md", "../gateway/docs/concepts/request-keys.md"]) {
    const guide = read(path).replace(/\s+/g, " ");
    assert.match(guide, /arguments for the same tool[^.]*`-32603`/i, path);
    assert.match(guide, /automatic Permit creation.{0,64}`-32003`/i, path);
    assert.match(guide, /`idempotency_key_reused`/, path);
  }
});

test("the HTTP API example sends an explicit permit on standard MCP", () => {
  const api = read("./docs-src/http-api.md");
  assert.match(api, /-X POST "\$API_URL\/mcp"/);
  assert.match(api, /Accept: application\/json, text\/event-stream/);
  assert.match(api, /Idempotency-Key: YOUR_REQUEST_KEY/);
  const call = JSON.parse(api.match(/-d '([^']+)'/)[1]);
  assert.equal(call.method, "tools/call");
  assert.equal(call.params._meta["io.agentmiddleware/permit_id"], "YOUR_PERMIT_ID");
  assert.ok(!("mcpContext" in call.params));
  const setup = read("./docs-src/mcp-client-setup.md");
  assert.match(setup, /`POST \/mcp` is enabled by default/);
  assert.match(setup, /ENABLE_STANDARD_MCP_ENDPOINT=false/);
});

function project(path) {
  return JSON.parse(execFileSync("python3", ["-c",
    'import json, sys, tomllib; print(json.dumps(tomllib.loads(sys.stdin.read())["project"]))',
  ], { input: read(path), encoding: "utf8" }));
}

test("installation examples follow the Python distribution and wrapper metadata", () => {
  const sdk = project("../sdk/python/pyproject.toml");
  const wrapper = project("../integrations/langchain-agent-middleware/pyproject.toml");
  const python = read("./docs-src/python-sdk.md");
  const langchain = read("./docs-src/langchain.md");
  assert.ok(python.includes("pip install '" + sdk.name + "[verify]'"));
  assert.match(python, /from amw import AgentMiddlewareClient/);
  assert.match(read("./docs-src/receipt-spec-v0-1.md"),
    /amw verify .*--expect-issuer "\$AMW_EXPECTED_ISSUER"/);
  assert.ok(langchain.includes("pip install " + sdk.name));
  assert.ok(langchain.includes("pip install -e ./integrations/" + wrapper.name));
  for (const [guide, metadata] of [[python, sdk], [langchain, wrapper]]) {
    const minimum = metadata["requires-python"].replace(/^>=/, "");
    assert.ok(guide.includes("Python " + minimum + " or later"));
  }
});

test("hosted quickstart names the demo tool and minimum Python version", () => {
  // Pin the public amw-demo contract without needing a second checkout in CI.
  const quickstart = read("./docs-src/three-minute-quickstart.md");
  assert.match(quickstart, /Python 3\.10 or later/);
  assert.match(quickstart, /`partner\.echo`/);
  assert.match(quickstart, /python examples\/permit_echo_retry\.py/);
});
