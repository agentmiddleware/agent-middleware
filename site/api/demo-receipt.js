"use strict";

// Live staging demo endpoint for the AMW homepage.
//
// The homepage panel (live-demo.js) calls this function; this function is the
// only place the demo API key exists, and it reads it from server-side
// environment variables at request time:
//
//   AMW_STAGING_DEMO_API_KEY   wallet-scoped staging key for the demo permit
//   AMW_STAGING_DEMO_PERMIT_ID the tightly bounded staging permit to charge
//   AMW_STAGING_DEMO_WALLET_ID the demo permit's wallet (optional)
//   AMW_STAGING_GATEWAY_URL    staging gateway base URL (optional override)
//   AMW_DEMO_VISITOR_LIMIT     runs per visitor per day (default 3)
//   AMW_DEMO_TOTAL_LIMIT       total runs before the panel closes (default 10;
//                              keep at or below the permit's own credit cap,
//                              which the gateway enforces as the hard backstop)
//
// When the key or permit is not configured, when the caps are reached, or
// when staging does not answer, this endpoint reports the demo as
// unavailable. It never fabricates a receipt: the only receipt it can return
// is one the staging gateway actually issued for a partner.echo call.

const DEFAULT_GATEWAY = "https://api-service-staging-staging-fb2e.up.railway.app";
const TOOL = "partner.echo";
const VISITOR_COOKIE = "amw_demo_runs";
const GATEWAY_TIMEOUT_MS = 15000;

function intFromEnv(name, fallback) {
  const value = Number.parseInt(process.env[name] || "", 10);
  return Number.isFinite(value) && value > 0 ? value : fallback;
}

function config() {
  const apiKey = (process.env.AMW_STAGING_DEMO_API_KEY || "").trim();
  const permitId = (process.env.AMW_STAGING_DEMO_PERMIT_ID || "").trim();
  if (!apiKey || !permitId) return null;
  return {
    apiKey,
    permitId,
    walletId: (process.env.AMW_STAGING_DEMO_WALLET_ID || "").trim() || null,
    gateway: (process.env.AMW_STAGING_GATEWAY_URL || DEFAULT_GATEWAY).replace(/\/+$/, ""),
    visitorLimit: intFromEnv("AMW_DEMO_VISITOR_LIMIT", 3),
    totalLimit: intFromEnv("AMW_DEMO_TOTAL_LIMIT", 10),
  };
}

function parseCookies(header) {
  const out = {};
  if (typeof header !== "string") return out;
  for (const part of header.split(";")) {
    const eq = part.indexOf("=");
    if (eq < 0) continue;
    out[part.slice(0, eq).trim()] = part.slice(eq + 1).trim();
  }
  return out;
}

function visitorRuns(req) {
  const raw = parseCookies(req.headers && req.headers.cookie)[VISITOR_COOKIE];
  const n = Number.parseInt(raw || "0", 10);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

function sendJson(res, status, payload, extraHeaders) {
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    ...(extraHeaders || {}),
  });
  res.end(JSON.stringify(payload));
}

function unavailable(res, reason, message, status = 200) {
  sendJson(res, status, { available: false, reason, message });
}

async function gatewayFetch(cfg, path, options) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), GATEWAY_TIMEOUT_MS);
  try {
    return await fetch(cfg.gateway + path, {
      ...options,
      signal: controller.signal,
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": cfg.apiKey,
        ...((options && options.headers) || {}),
      },
    });
  } finally {
    clearTimeout(timer);
  }
}

// Best-effort read of how much of the permit is spent. The permit's own
// credit cap is enforced by the gateway at invoke time regardless of what
// this returns; an unreadable figure never blocks or fabricates a run.
async function permitSpent(cfg) {
  try {
    const resp = await gatewayFetch(cfg, `/v1/permits/${encodeURIComponent(cfg.permitId)}`, {
      method: "GET",
    });
    if (!resp.ok) return null;
    const data = await resp.json();
    for (const field of ["spent_credits", "credits_spent", "used_credits", "spent"]) {
      const value = data && data[field];
      if (typeof value === "number" && Number.isFinite(value)) return value;
    }
    return null;
  } catch {
    return null;
  }
}

async function statusPayload(cfg) {
  if (!cfg) {
    return {
      available: false,
      reason: "not_configured",
      message:
        "The live staging demo is not switched on right now. The chat demo and the published sample receipt still work.",
    };
  }
  const spent = await permitSpent(cfg);
  if (spent !== null && spent >= cfg.totalLimit) {
    return {
      available: false,
      reason: "cap_reached",
      message:
        "The live staging demo has reached its run limit for now. The published sample receipt still verifies offline.",
    };
  }
  return {
    available: true,
    staging: true,
    tool: TOOL,
    remaining: spent === null ? null : Math.max(0, cfg.totalLimit - spent),
  };
}

async function runDemo(cfg, req, res) {
  if (visitorRuns(req) >= cfg.visitorLimit) {
    return unavailable(
      res,
      "visitor_limit",
      "You have used your live demo runs for today. The published sample receipt still verifies offline.",
    );
  }
  const spent = await permitSpent(cfg);
  if (spent !== null && spent >= cfg.totalLimit) {
    return unavailable(
      res,
      "cap_reached",
      "The live staging demo has reached its run limit for now. The published sample receipt still verifies offline.",
    );
  }
  const idempotencyKey =
    "homepage-demo-" + Date.now().toString(36) + "-" + Math.random().toString(16).slice(2, 10);
  let resp;
  try {
    resp = await gatewayFetch(cfg, `/mcp/tools/${TOOL}/invoke`, {
      method: "POST",
      body: JSON.stringify({
        name: TOOL,
        arguments: { message: "Hello from the agentmiddleware.dev live staging demo." },
        mcp_context: {
          permit_id: cfg.permitId,
          ...(cfg.walletId ? { wallet_id: cfg.walletId } : {}),
          idempotency_key: idempotencyKey,
        },
      }),
    });
  } catch {
    return unavailable(
      res,
      "staging_unreachable",
      "The staging gateway did not answer, so no receipt was issued. Nothing here is simulated — please try again later.",
      502,
    );
  }
  if (!resp.ok) {
    // Includes permit exhaustion and scope errors: the gateway refused, so
    // there is no receipt to show. Never invent one.
    return unavailable(
      res,
      "gateway_refused",
      "The staging gateway refused that run (the demo permit may be used up), so no receipt was issued. Nothing here is simulated.",
      502,
    );
  }
  const data = await resp.json().catch(() => null);
  const receipt = data && typeof data === "object" ? data.receipt : null;
  const receiptId =
    receipt && typeof receipt.receipt_id === "string"
      ? receipt.receipt_id
      : receipt && typeof receipt.id === "string"
        ? receipt.id
        : null;
  if (!receiptId) {
    return unavailable(
      res,
      "no_receipt",
      "The staging gateway answered without a receipt, so there is nothing verified to show. Nothing here is simulated.",
      502,
    );
  }
  const firstContent =
    Array.isArray(data.content) && data.content.length > 0 ? data.content[0] : null;
  const echo =
    firstContent && typeof firstContent.text === "string" ? firstContent.text.slice(0, 300) : null;
  const credits =
    receipt && typeof receipt.credits_charged === "number" ? receipt.credits_charged : null;
  const runs = visitorRuns(req) + 1;
  sendJson(
    res,
    200,
    {
      available: true,
      staging: true,
      receipt: { receipt_id: receiptId, tool: TOOL, credits_charged: credits },
      echo,
    },
    {
      "Set-Cookie": `${VISITOR_COOKIE}=${runs}; Max-Age=86400; Path=/; HttpOnly; SameSite=Lax; Secure`,
    },
  );
}

async function verifyReceipt(cfg, receiptId, res) {
  if (typeof receiptId !== "string" || !/^rcpt-[A-Za-z0-9-]+$/.test(receiptId)) {
    return sendJson(res, 400, { valid: false, reason: "That receipt id is not one this demo issued." });
  }
  let resp;
  try {
    resp = await gatewayFetch(cfg, "/v1/receipts/verify", {
      method: "POST",
      body: JSON.stringify({ receipt_id: receiptId }),
    });
  } catch {
    return sendJson(res, 502, { valid: false, reason: "The staging gateway did not answer." });
  }
  if (!resp.ok) {
    return sendJson(res, 502, { valid: false, reason: "The staging gateway could not verify that receipt." });
  }
  const data = await resp.json().catch(() => null);
  return sendJson(res, 200, {
    valid: Boolean(data && data.valid),
    reason: data && typeof data.reason === "string" ? data.reason : null,
  });
}

async function handler(req, res) {
  const cfg = config();
  if (req.method === "GET") {
    return sendJson(res, 200, await statusPayload(cfg));
  }
  if (req.method !== "POST") {
    return sendJson(res, 405, { available: false, reason: "method_not_allowed", message: "Method not allowed." });
  }
  let body = "";
  for await (const chunk of req) body += chunk;
  let parsed = {};
  try {
    parsed = body ? JSON.parse(body) : {};
  } catch {
    return sendJson(res, 400, { available: false, reason: "bad_json", message: "Unreadable request." });
  }
  if (!cfg) {
    const status = await statusPayload(cfg);
    return sendJson(res, 200, status);
  }
  if (parsed.action === "run") return runDemo(cfg, req, res);
  if (parsed.action === "verify") return verifyReceipt(cfg, parsed.receipt_id, res);
  return sendJson(res, 400, { available: false, reason: "bad_action", message: "Unknown action." });
}

module.exports = handler;
module.exports.config = config;
module.exports._internal = { parseCookies, visitorRuns, statusPayload };
