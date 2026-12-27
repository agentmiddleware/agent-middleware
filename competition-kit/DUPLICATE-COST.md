# The duplicate cost problem

## The story

An agent calls a paid tool, for example a refund. The tool does the work, but
the response is lost: a timeout, a dropped connection, a crashed worker. The
agent cannot tell "it failed" from "it worked and I never heard back", so it
retries. Without idempotency, the action could run twice: two refunds, two
payouts, two deploys, and two charges for the tool call.

AMW sits between the agent and the tool. Each call carries a request key (the
`Idempotency-Key` header). The gateway's behavior, as stated in the
[repository README](../README.md):

- a retry with the same key returns the original receipt instead of
  dispatching again;
- a new key is a new request;
- reusing a key with a different request fails with a conflict before
  dispatch;
- a `delivery_uncertain` receipt means no trustworthy answer came back. The
  debit is kept, and the operator must reconcile with the downstream tool. The
  gateway does not resend automatically.

The last point is the honest middle case. If the timeout happens after the
gateway has dispatched, the gateway cannot know whether the remote action
happened. It says so in a signed receipt rather than guessing or resending.

## What AMW does not do here

- The gateway limits dispatch and debit per key. Whether a remote effect
  happens once depends on the tool honoring the forwarded key.
- A receipt signs hashes of the request and response, not raw tool content,
  and cannot prove a remote effect happened.
- This is not exactly-once delivery.

Payment APIs such as Stripe already support idempotency keys themselves. A
correctly built direct integration that persists its key across the retry is
already protected against a duplicate refund. The
[failure lab](../gateway/docs/failure-lab.md) includes that native baseline and
reports that it handles the lost response fault. What AMW adds in front of such
a tool is a permit that bounds what the agent may call and spend, one gateway
debit per key, conflict refusal for a changed request under the same key, and a
signed receipt a third party can verify offline. For tools that have no native
idempotency, the gateway still limits its own dispatch per key, but cannot make
the remote side effect idempotent.

## What exists today

These run locally with stubs. No money moves and no provider is called.

- [examples/retry-safe-refund/](../examples/retry-safe-refund/): a payout
  against an in-memory stub. The response is dropped, the retry with the same
  key returns the original receipt, and the script asserts one simulated
  local dispatch of the stub function and rejection of a changed payout under the same key.
- `make failure-lab` in `gateway/`: the lost response scenario across three
  integrations of a simulated payment rail. See
  [failure-lab.md](../gateway/docs/failure-lab.md) and
  [failure-lab-suite.md](../gateway/docs/failure-lab-suite.md).
- The local quickstart retry in [DEMO-SCRIPT.md](DEMO-SCRIPT.md), step 4.

This kit does not quote results from these runs. Run them and read the output.

## Stripe test mode refund example

[The example](../examples/permit_stripe_refund_retry.py) runs a local gateway
and uses Stripe test mode for a USD 1.00 refund. It requires a Stripe test
credential supplied through the environment and rejects live credentials.
The gateway forwards the request key in MCP metadata to the example's local
refund wrapper, which forwards it to Stripe under a prefixed idempotency key.

With the same request key, the example checks for the original receipt, one
gateway debit in credits, one call to the refund tool's Stripe API, and one
new refund in Stripe test mode. Optional outcome-proof modes check provider
readback, including when the tool's reply is dropped after the refund.
These are the example's assertions, not results from a reported run. The
kit does not claim production payment or settlement behavior.
