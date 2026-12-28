# AMW (agentmiddleware.dev)

[![SPONSORED BY E2B FOR STARTUPS](https://img.shields.io/badge/SPONSORED%20BY-E2B%20FOR%20STARTUPS-ff3001?style=for-the-badge&labelColor=black)](https://e2b.dev/startups)

**AMW is a gateway that sits in front of an MCP tool.** It is not the middleware feature in LangChain or Microsoft Agent Framework.

Also called Agent Middleware and Agent Middleware API.

AMW requires a signed permit for risky agent tool calls. For each accepted request key, the gateway dispatches a configured upstream call at most once and debits at most once. Anyone can check a finalized receipt offline.

- **Permit:** a signed grant that limits an agent to specified tools, a budget, and an expiry.
- **Request key:** the Idempotency-Key header that identifies a request for retry handling. The caller picks it and keeps it across retries.
- **Retry:** after finalization, retrying with the same key and payload returns the original receipt without another gateway dispatch. A new key is a new request.
- **Receipt:** a signed record of a call's outcome and hashes of its request and response, verifiable offline.

**Good fit:** one internal MCP tool where a duplicate call costs real money, or where someone outside engineering needs to check what ran.
**Not a fit:** governance across every tool and framework at once; tools that are cheap and already idempotent; certified compliance reporting.

**Limits:** AMW is not exactly once. The upstream tool must honor the forwarded key. A delivery_uncertain outcome needs reconciliation.

**Status:** Preview, pre release, solo maintained. There are no
production deployments to point to. We are looking for design
partners with one real consequential tool.
Site and docs: https://www.agentmiddleware.dev · Python SDK: https://pypi.org/project/amw-sdk/

Install the gateway from source. The [Python SDK](sdk/python/README.md) is available on [PyPI](https://pypi.org/project/amw-sdk/) as `amw-sdk`.

## Try it in 3 minutes

The [hosted demo](https://github.com/agentmiddleware/amw-demo) requires Python 3.10 or newer and an available `partner.echo` tool. If the tool is unavailable or [demo key issuance](https://www.agentmiddleware.dev/demo-key/) returns HTTP 503, [verify a published sample offline](https://www.agentmiddleware.dev/proof/) or [run locally](QUICKSTART.md). Neither path needs a hosted key.

On success, save the demo key and its wallet ID together. If a call was interrupted, [check its outcome](https://www.agentmiddleware.dev/demo-key/#check-call) before retrying. A replacement key creates a separate wallet.

For a hosted demo call to `https://api.agentmiddleware.dev/mcp`, send the demo key in the `X-API-Key` header.

```bash
git clone https://github.com/agentmiddleware/amw-demo.git
cd amw-demo
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
export AMW_API_KEY='<your key>'
export AMW_WALLET_ID='<your wallet id>'
python examples/permit_echo_retry.py
```

The example creates a permit, calls the reference echo tool, retries with the same key, and checks the receipt offline.

## Run it locally

Use the gateway Makefile to start a local gateway. [QUICKSTART.md](QUICKSTART.md) has the full walk through.

```bash
git clone https://github.com/agentmiddleware/agent-middleware
cd agent-middleware/gateway
make quickstart
```

## Concepts

- **Permit:** A signed grant that limits an agent to specified tools, a budget, and an expiry.
- **Call:** A governed MCP tool invocation under a permit.
- **Request key:** The `Idempotency-Key` header that identifies a request for retry handling.
- **Receipt:** A signed record of a call's outcome and hashes of its request and response, with a debit link when applicable.
- **Credits:** Internal metering units, not money.

## Guarantees and limits

- After finalization, retrying with the same key and payload returns the original receipt without another gateway dispatch.
- a new key is a new request
- Reusing a key with a different request fails with a conflict before dispatch.
- A `delivery_uncertain` receipt means no trustworthy answer came back. The debit is kept, and the operator must reconcile with the downstream tool. The gateway does not resend automatically.
- The gateway limits dispatch and debit per key, but remote effects depend on the tool honoring the forwarded key. A receipt signs request and response hashes, not raw tool content, and cannot prove a remote effect happened. This is not exactly once.

Read [Security Limitations](gateway/SECURITY_LIMITATIONS.md) before relying on the gateway for a consequential action.

The [staging pilot guide](gateway/docs/innovation-pilot.md) covers opt-in
retries after effect-free refusals, independent outcome checks, wallet log
verification and signed intent across wallets. It also explains how to
preview a governed call and reconcile a receipt with its ledger entry.

## Repo map

This repository holds the reference gateway, protocol spec, SDKs,
integrations, and design-partner pilot loop (start with
[QUICKSTART.md](QUICKSTART.md)). The separate `agent-middleware-api`
repository is outside this checkout; partner evaluation guidance is here.

| Path | What it contains |
| --- | --- |
| [gateway/](gateway/) | Gateway implementation and local Makefile |
| [sdk/](sdk/) | Python and TypeScript client and verification code |
| [verifier/](verifier/) | Offline verification guide and vector checker |
| [spec/](spec/) | Draft permit, receipt, and key formats |
| [integrations/](integrations/) | Framework wrappers and adapters |
| [examples/](examples/) | Runnable examples and MCP client config |
| [amw-demo](https://github.com/agentmiddleware/amw-demo) | Hosted demo client and receipt verifier |
| [amw-paypal-agent-demo](https://github.com/agentmiddleware/amw-paypal-agent-demo) | PayPal agent demo |

## Failure lab on E2B

AMW Preview can run each registered `failure_lab` scenario in its own E2B
sandbox. The suite covers timeouts, same-key retries, crashes during dispatch
and signed refund recovery.
See [scripts/e2b/README.md](scripts/e2b/README.md).

```bash
./scripts/e2b/run_failure_tests --dry-run
export E2B_API_KEY='…'
uv run --with 'e2b>=2.0.0,<3' python scripts/e2b/run_failure_tests
```

The GitHub Action `.github/workflows/e2b-failure-lab.yml` is manual only
(`workflow_dispatch`). It uses `secrets.E2B_API_KEY` and skips when that secret
is missing. A full E2B run is usually well under one dollar of sandbox time on
the default template; keep it manual so credits last.

Apache 2.0 (gateway is Fair Source, FSL-1.1)
