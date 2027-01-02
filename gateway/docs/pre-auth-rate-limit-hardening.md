# Pre-auth rate-limit hardening

Decision record for
[issue #276](https://github.com/agentmiddleware/agent-middleware/issues/276).
This document is not a normative protocol change. It records what landed on
`main`, what was deliberately not shipped, and what remains a maintainer
decision.

## Current state on `main`

| Piece | Status | Where |
| --- | --- | --- |
| Per-client anonymous buckets plus anonymous backstop | Shipped (#273) | `rate_limiter.py`, `SECURITY_LIMITATIONS.md` |
| `/health/ready` per-client and route-wide budgets | Shipped (#273) | `route:health-ready:*` |
| Forwarded address contract (`FORWARDED_ALLOW_IPS`) | Docs only (#297) | `SECURITY_LIMITATIONS.md`, `deployment-configuration.md` |
| Skip per-address pre-auth for `VALID_API_KEYS` (part b) | Dropped (2026-11-04) | See below |
| Deployment-wide ceiling on unaccepted credentials (part c, option i) | Shipped (#485) | `RATE_LIMIT_REJECTED_GLOBAL_MULTIPLIER`, deferred rejection |
| Refuse boot without trusted proxy / `REDIS_URL` | Open | [#288](https://github.com/agentmiddleware/agent-middleware/issues/288) and below |

Counters named "deployment-wide" or "route-wide" are shared across workers and
replicas only when `REDIS_URL` is set. Without it every process keeps its own
copy, so the effective ceiling is the stated ceiling times the process count.
See `rate_limits.counter_scope` in discovery (`shared_redis` or `per_process`).

## Why part (b) stays dropped

Part (b) would have skipped the per-address pre-auth reservation for keys that
match configured `VALID_API_KEYS` (constant-time compare, no cache, no DB).

It was dropped on the maintainer's instruction of 2026-11-04 (recorded on
PR #297) because:

1. It turns the per-address `429` into an unbounded exact-match validity
   oracle for bootstrap admin keys. On a real uvicorn that is about 700 to
   750 guesses per second from one address, against a hard cap of 1,200
   evaluated guesses per minute on `main`.
2. Nothing enforces key strength at boot; only entropy defends.
3. It helps only bootstrap env keys. Database keys, JWTs, and enterprise
   bearers (the common agent traffic) stay affected by a shared address.
4. A correct forwarded address setup (part a) removes the shared-address
   cause for every key class without creating the oracle.

Do not reintroduce a pre-auth skip, positive accepted-key cache, or any design
that serves a credential on an exhausted address without an explicit
maintainer decision that accepts the oracle trade-off and states the
key-entropy requirement below.

## Part (c): options for a deployment-wide invalid-credential ceiling

Problem that option sketches had to solve: once invalid keys exhaust a
deployment-wide ceiling, a design that charges before auth and refuses when
the ceiling is spent also refuses a valid database key that has not yet been
authenticated. That locks out every database-key user, not one address.

### Option (i): deferred rejection (shipped)

- Over-ceiling requests still reach authentication.
- Accepted credentials are served and their reservations are refunded.
- Only credentials that authentication rejects are answered `429` (instead of
  `401` / `403 invalid_api_key`) once the deployment-wide ceiling is spent.
- Exact semantics: reserve before the request; never take a reservation when
  the ceiling is already spent (so the counter keeps meaning "held"); refund
  exactly when `CredentialAcceptance.accepted` is true; keep the reservation
  for refused credentials; do not refund a request that raised before a
  response.
- Counts are shared only with Redis.

Pros: never locks out a valid user; adds no cache or revocation surface.

Cons: does not cap the work. Every over-ceiling request still pays for key
lookup and scrypt. It caps refusals and log noise, not CPU.

### Option (ii): charge before auth plus positive accepted-digest cache

- Cache hits skip the charge, so known valid keys keep working under a flood
  and unknown keys are refused before scrypt.
- Costs a new security surface: digest-only, bounded size, short TTL. A
  revoked key keeps bypassing until expiry unless revocation deletes the
  entry. Without Redis each worker has its own cache. A cold valid key is
  refused during a flood until the window resets.

Pros: caps CPU under a distributed flood.

Cons: revocation window, cache coherence, cold-key lockout, and the same
oracle trade-off for any path that answers differently for a valid key on an
exhausted bucket.

### Option (iii): concurrent authentication semaphore

- Cap concurrent key verification attempts rather than requests.
- Valid and invalid callers compete for the same slots.

Pros: bounds CPU without a per-request ceiling and without a cache.

Cons: a flood still slows valid callers (queueing, not lockout). Needs a
queue-depth policy.

### Recommendation and decision

Ship option (i) now (done in #485). Keep the per-address pre-auth bucket as
it is. Leave a CPU bound to the edge limiter or to option (iii) later. Choose
option (ii) only if the maintainer wants the gateway itself to cap scrypt work
under a distributed flood and accepts the revocation window above.

## Key-entropy requirement

The deployment-wide ceiling does not change how many guesses a caller can
make across addresses. Distributed guessing is defended by key strength, not
by this ceiling.

- Issued API keys (`b2a_` + 43 URL-safe characters) carry about 184 secret
  bits after the non-secret lookup id. See [api-key-hashing.md](api-key-hashing.md).
- Operators who set `VALID_API_KEYS` must use the same class of high-entropy
  secrets. Short or guessable bootstrap keys are not safe against a
  distributed validity probe, and part (b) was dropped for that reason.
- The gateway does not currently refuse to boot on short `VALID_API_KEYS`
  values. Adding that check is a separate, announced decision (it can break
  existing boots that use short lab keys).

## Boot-guardrail options (not shipped)

These remain maintainer decisions. Implementing either is a breaking change
for some existing boots, so they must not land silently.

### Trusted-proxy setting

Today the gateway boots without `FORWARDED_ALLOW_IPS`. Behind a non-loopback
proxy, every caller shares the proxy address and the per-address buckets
become one shared bucket. Options:

1. Keep today's boot; require operators to set `FORWARDED_ALLOW_IPS` (current
   docs).
2. Refuse production-like boots that have neither `RAILWAY_ENVIRONMENT_ID` nor
   an explicit trusted-proxy setting. Needs an announced migration and likely
   an explicit opt-out for single-process lab deploys.

### `REDIS_URL` at boot

Tracked as [#288](https://github.com/agentmiddleware/agent-middleware/issues/288).
Today a production-like deployment without `REDIS_URL` boots, counts in
process memory, and reports `runtime_degradation` with reason
`rate_limiter_redis_not_configured`. Refusing to boot would make the shared
fail-closed limiter true for every production-like deploy, and would also hit
staging or demo names that `is_production_like_environment` treats as
production-like. Any refusal needs an explicit opt-out or a narrower
production predicate.

## Tests that pin this record

In `gateway/tests/test_rate_limit_threshold.py`:

- Route-wide readiness: `test_readiness_route_wide_budget_limits_a_distributed_flood`
  (limit 3/min, 31 distinct clients: first 30 are 200, 31st is 429).
- Deployment-wide invalid-key flood, valid key unaffected, refund and
  non-refund semantics, shared Redis across workers, memory fallback that
  keeps the ceiling: the `test_*deployment*` / deferred-rejection block
  under "Deployment-wide ceiling on unaccepted credentials".

## Related docs

- [SECURITY_LIMITATIONS.md](../SECURITY_LIMITATIONS.md) (Rate Limit Posture)
- [deployment-configuration.md](deployment-configuration.md) (`FORWARDED_ALLOW_IPS`)
- [api-key-hashing.md](api-key-hashing.md)
