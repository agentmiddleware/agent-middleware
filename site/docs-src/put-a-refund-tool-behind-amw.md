---
title: Put a refund tool behind AMW
section: Guides
order: 1
description: Configure one refund MCP tool as the governed upstream.
---

# Put a refund tool behind AMW

Start with a refund tool that your team owns and exposes through Streamable HTTP MCP. AMW connects to one exact upstream tool and exposes it under a public tool ID. The `partner.refund` tool in this gateway checkout is a synthetic staging fixture, not a refund processor.

If an agent already refunded a customer twice after a timeout, read [Prevent a double refund after timeout](/guides/agent-refunded-twice-after-timeout/) before you configure the gateway. To show finance or an auditor what ran, see [Prove an agent refund ran](/guides/prove-ai-agent-refund-ran/).

## Configure the gateway

Set these values on the gateway deployment. Keep the upstream bearer token in the deployment secret store.

```bash
export MCP_UPSTREAM_ENABLED=true
export MCP_UPSTREAM_URL='https://YOUR_REFUND_HOST/mcp'
export MCP_UPSTREAM_TOOL_NAME='YOUR_UPSTREAM_TOOL_NAME'
export MCP_UPSTREAM_PUBLIC_TOOL_ID='YOUR_REFUND_TOOL_ID'
export MCP_UPSTREAM_BEARER_TOKEN='YOUR_UPSTREAM_BEARER_TOKEN'
export MCP_UPSTREAM_CREDITS_PER_CALL='YOUR_CREDITS_PER_CALL'
```

At startup, AMW initializes the upstream, lists its tools, and checks for the exact configured name. Read `GET /mcp/tools.json` to confirm the public ID. Then issue a Permit for `YOUR_REFUND_TOOL_ID` with scopes `tool:YOUR_REFUND_TOOL_ID:invoke` and `billing:charge`. Follow the [partner tool runbook](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/partner-first-tool-runbook.md) for the wallet, Permit, Call, and Receipt sequence.

## Recover a lost reply

Keep the request body and Request key unchanged. For a finalized Call, a matching retry returns the original Receipt without another dispatch. By default, a new key starts a separate request. For upstream MCP tools, an optional [intent ID](/docs/calls-and-request-keys/#optional-intent-id) can link matching requests across keys within the same wallet and Permit.

If the outcome is `delivery_uncertain`, AMW has charged the Call and will not redispatch it. Check the provider’s records before taking further action. If you cannot confirm the refund, leave it unresolved. Never send a new key to check status.

The upstream must honor the forwarded key to prevent duplicate downstream effects. Read [Limits](/docs/limits/) before using this path for real refunds.

## Test a Stripe refund

The [December 20, 2026 test report](https://github.com/agentmiddleware/agent-middleware/pull/579) covers two Stripe sandbox refunds on [revision fc5579a](https://github.com/agentmiddleware/agent-middleware/tree/fc5579a86048393ccecbff11df582417f5db2716). Each case used an isolated local gateway, one $1 test payment and one refund. The report records one AMW debit per refund key and no further Stripe call on replay. These observations cover those two runs only.

**Start locally.** From the [repository](https://github.com/agentmiddleware/agent-middleware) root, use `uv` to exercise the gateway with a simulated Stripe response. Both the success and lost-reply tests run without Stripe credentials or provider calls.

```bash
uv run --no-project --isolated --python 3.12 \
  --with-requirements gateway/requirements.txt \
  --with-editable './sdk/python[verify,mcp]' \
  python -m pytest examples/tests/test_permit_stripe_refund_retry.py -q
```

**Stripe test mode only.** The [refund example](https://github.com/agentmiddleware/agent-middleware/blob/main/examples/permit_stripe_refund_retry.py) contacts Stripe. Have your secret manager supply `STRIPE_SECRET_KEY` with test access to create and read PaymentIntents and refunds. Leave `STRIPE_TEST_PAYMENT_INTENT` unset. Each run creates a fresh $1 test payment, requests a $1 refund and retries the same request internally.

```bash
AMW_STRIPE_OUTCOME_PROOF=success \
  uv run --no-project --isolated --python 3.12 \
  --with-requirements gateway/requirements.txt \
  --with-editable './sdk/python[verify,mcp]' \
  python examples/permit_stripe_refund_retry.py
```

For a separate test, replace `success` with `drop` to discard the MCP reply after the refund. If a run fails, check Stripe’s records before taking further action. Restarting the script starts a new operation.

- Compare the two refund receipt IDs. They should match. Ignore the separate echo call.
- Look for one debit for the refund key, one Stripe refund call and one new refund on the payment.
- Expect a separate `confirmed_success` read-back in both modes. In `drop` mode the original receipt stays `delivery_uncertain`.

In the [staging checklist](/pilot/#staging-check), leave gateway counts unchecked until you confirm the gateway dispatch count separately. The SDK checks both signatures against keys from the temporary gateway. Leave offline verification unchecked until you verify the original receipt with an independently trusted key.
