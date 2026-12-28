# Break report: gateway HTTP idempotency

Summary: 6 breaks found, 6 fixed and tested, 0 fixed but failing, 0 blocked.

Local SQLite tests only. No production calls, no migrations, no deploy.

The new tests were run on the old code first: 8 failed, 5 passed in 2.56s. After the fix the same file is 14 passed after the governance test. The five that already passed are the cases that should stay: a missing header charges twice, identical repeated header lines collapse to one charge, an old transfer row still replays, a charge replay matches the first JSON, and an agent-wallet replay matches the first JSON.

## High: a blank Idempotency-Key still charged or minted

What broke: Sending `Idempotency-Key` with an empty value was treated as "no key". Each retry of a charge debited again. The same empty header on API key create minted a live key (HTTP 201). A whitespace-only header is the same class of unusable key: the billing routes now refuse it before any debit or mint. The pre-fix run stopped on the empty value, so the whitespace case was not the assertion that failed. The passing test covers both.

How to reproduce: POST `/v1/billing/charge` twice with `Idempotency-Key: ` (empty) for the same wallet and units. Old result: HTTP 200 and a new debit each time. POST `/v1/api-keys` with the same empty header. Old result: HTTP 201 and a new key.

Root cause: `gateway/app/routers/http_idempotency.py:69` (old) returned a no-op guard when `not idempotency_key`. Charge had the same check at `gateway/app/routers/billing.py:647` (old). An empty string is falsy, so the side effect ran with no replay row.

Fix: Billing charge, transfer, agent-wallet create, and API key create/rotate now pass every `Idempotency-Key` line into `resolve_optional_http_idempotency_key`. A missing header is still opt-in. A present unusable key raises HTTP 400 `invalid_idempotency_key` before `begin()` and before the side effect. Charge uses that helper instead of its own copy.

Tests: `test_blank_idempotency_key_does_not_charge` and `test_blank_key_does_not_mint_api_key_or_agent_wallet` failed before the edit (200 charge, 201 key). Both pass after it. Debit count stays 0, the key list stays empty, and the sponsor balance stays 1000.

## High: two different Idempotency-Key lines charged under the first line

What broke: If one request carried two `Idempotency-Key` lines with different values, the gateway kept the first and ignored the second. A retry that put the other value first was a second charge, not a replay and not a conflict.

How to reproduce: POST `/v1/billing/charge` with two header lines, `key-a` then `key-b`. Old result: HTTP 200 and a debit. A second POST with `key-b` then `key-a` was another debit.

Root cause: `Header(str | None)` on charge (`gateway/app/routers/billing.py:603`, old), transfer (`:1021`), agent-wallet create, and both API key routes. Starlette returns only the first line.

Fix: Those parameters are `list[str] | None`. Disagreeing lines become HTTP 400 `idempotency_key_conflict` and do not debit. Identical repeated lines still collapse to one key and replay. This matches the rule already used by agent HTTP governance.

Tests: `test_disagreeing_idempotency_key_headers_do_not_charge` failed before the edit (HTTP 200 and a debit). It passes after it, with debit count 0. `test_repeated_identical_header_replays_one_charge` passed before and after: one debit, same JSON.

## High: a transfer retry with a different correlation id looked successful

What broke: The same `Idempotency-Key` with a different `correlation_id` returned HTTP 200 and the first transfer body, including the first correlation id as `transfer_id`. Credits did not move a second time. The response claimed the new correlation had been applied.

How to reproduce: POST `/v1/billing/transfer` with key `xfer-corr-1` and `correlation_id=job-1`. Repeat with `correlation_id=job-2`. Old result: HTTP 200, `transfer_id` `job-1`, balances already moved once (5000 to 4900, 0 to 100).

Root cause: `gateway/app/routers/billing.py:1040` (old) hashed from, to, amount, and description, and left `correlation_id` out. The wallet engine still stores `correlation_id` on both ledger rows and uses it as `transfer_id` when it is set.

Fix: New transfer rows include `correlation_id` in the hash, so a different correlation is HTTP 409 `idempotency_key_reused` and does not move money. The previous four-field hash is passed only as a compatible payload for rows already stored. A brand-new key is not saved under the old hash. Rows written before this change still replay when the four old fields match, even if a later retry adds a correlation id. That is deliberate so a deploy does not turn an old retry into a second transfer.

Tests: `test_transfer_reused_key_with_different_correlation_conflicts` failed before the edit (second call HTTP 200). It passes after it: HTTP 409, balances 4900 and 100. `test_transfer_recorded_before_correlation_is_part_of_the_hash_still_replays` passed before and after: a product-created transfer with its hash adjusted to the old shape replays and balances stay 4975 and 25.

## Medium: a keyed transfer to an unknown source wallet returned 500

What broke: Transfer with an `Idempotency-Key` and a source wallet that does not exist raised a foreign-key error from `idempotency_records` and answered 500. The same call without a key answered 404.

How to reproduce: POST `/v1/billing/transfer` with `from_wallet_id=wlt-missing-source` and any `Idempotency-Key`. Old result: `sqlite3.IntegrityError: FOREIGN KEY constraint failed` inside `begin()`.

Root cause: `gateway/app/routers/billing.py:1036` (old) opened the idempotency row before checking that the source wallet exists. `begin()` treats every integrity error as a lost insert race, looks up the row, finds none, and re-raises.

Fix: The route loads the source wallet after access control and before `begin()`. A miss is HTTP 404 `Wallet not found: {id}`, the same text the unkeyed path already used. Destination misses still go through the transfer error path, because the source row exists and the 404 can be stored.

Tests: `test_transfer_unknown_source_with_key_is_404` failed before the edit with the foreign-key error. It passes after it: both calls are 404, the bodies match, and the detail names the missing id.

## Medium: a successful transfer retry did not match the first JSON

What broke: The first transfer response sent numeric amounts and balances. The stored replay turned those Decimals into strings (`"1000.0"`, `"4000.00000000"`). A client that compared the retry to the original saw a different body for the same transfer.

How to reproduce: POST `/v1/billing/transfer` with an `Idempotency-Key`, then POST the same request again. Old result: HTTP 200 both times, one money movement, but `amount` and the two balances were strings on the retry and numbers on the first response.

Root cause: `gateway/app/services/idempotency.py:799` (old) stored `json.dumps(response_json, default=str)`. `str(Decimal)` is a JSON string. FastAPI's own encoder turns an integral Decimal into a number and other Decimals into floats, which is what the first response used.

Fix: `complete()` now stores `json.dumps(jsonable_encoder(response_json), default=str)` when the body is non-empty. An empty dict is still stored as no body, same as before. This is the shared writer, so every replay path uses the same encoder the live response uses.

Tests: `test_transfer_replay_returns_the_original_json` failed before the edit on `amount` and both balances. It passes after it, and the balances are 4000 and 1000. Charge and agent-wallet full-body equality passed before and after.

## Medium: a failed transfer retry did not match the first error body

What broke: The first 402, 404, or 400 from transfer wrapped the error under `detail`. The stored replay returned the inner object at the top level, or a different object than the live body. A retry looked like a different error.

How to reproduce: With one `Idempotency-Key`, transfer more than the balance (402), transfer to a missing destination (404), or transfer a wallet to itself (400). Repeat each call. Old 402 replay was `{error, wallet_id, shortfall}` while the first body was `{"detail": {those fields}}`.

Root cause: `gateway/app/routers/billing.py:1088`, `:1108`, and `:1153` (old) stored a body that was not the `HTTPException.detail` the client received. The expired-wallet 403 path already stored `{"detail": ...}` and was left as it was.

Fix: Those three completes now store `{"detail": <the same value passed to HTTPException>}`.

Tests: `test_transfer_error_replays_keep_the_original_body` failed before the edit on the 402 body. It passes after it. Each replay equals the first body, the only top-level key is `detail`, and the sender balance stays 50.

## Tests run

Pre-fix, from `gateway/`:

`~/metacode/fleet/heavy .venv/bin/pytest -q tests/test_http_idempotency_breaks.py --tb=line`

Result: `8 failed, 5 passed in 2.56s`. Failures: `test_blank_idempotency_key_does_not_charge`, `test_overlong_and_control_keys_do_not_charge`, `test_disagreeing_idempotency_key_headers_do_not_charge`, `test_blank_key_does_not_mint_api_key_or_agent_wallet`, `test_transfer_reused_key_with_different_correlation_conflicts`, `test_transfer_replay_returns_the_original_json`, `test_transfer_error_replays_keep_the_original_body`, `test_transfer_unknown_source_with_key_is_404`.

After the fix, same command: `14 passed` after the governance test.

Related suites, from `gateway/`:

`~/metacode/fleet/heavy .venv/bin/pytest -q tests/test_http_idempotency_breaks.py tests/test_billing.py tests/test_api_keys.py tests/test_transfers.py tests/test_wallet_status_enforcement.py tests/test_idempotency.py tests/test_idempotency_completion_contention.py tests/test_mcp_idempotency_key_validation.py tests/test_quickstart_invalid_idempotency_key.py --tb=line -x`

Result: `242 passed in 12.85s`.

Encoder spot check, from `gateway/`:

`~/metacode/fleet/heavy .venv/bin/pytest -q tests/test_awi_http_governance.py tests/test_x402.py::test_x402_settle_conflicting_replay_is_409 tests/test_mcp_upstream_governed.py::test_governed_upstream_success_replays_without_second_debit_or_dispatch --tb=line -x`

Result: `23 passed in 3.09s`.

Lint, from `gateway/`: `.venv/bin/ruff check` on the four source files and the new test. Result: `All checks passed!` (`gateway/ruff.toml` selects F only).

## Open questions

Permits (`gateway/app/routers/permits.py:103`) and x402 settle (`gateway/app/routers/x402.py:152`) still take a required string header. They do not run the shared unusable-key check. An empty string can be stored as a real key. Two disagreeing lines still follow the first line. An overlong key can fail inside the database insert on Postgres. Not changed here. No failing test was added for those routes.

Billing and API key routes do not reinterpret header bytes as UTF-8. MCP and agent HTTP governance do. Changing the billing identity now would make a retry miss an old row and charge again. Left as the latin-1 string the app already stored.

A missing header is still unprotected on purpose. `test_charge_without_header_is_a_separate_operation` locks that: two calls, two debits.

A transfer row written before `correlation_id` was part of the hash still replays if only the correlation id changes. New rows conflict.

Clients that already succeeded with a whitespace-only key, a control character, or a key longer than 128 characters (SQLite accepts the long key; Postgres rejected the insert before the charge) will get HTTP 400 on retry. They should not switch to a fresh key for that same operation, or the gateway will treat it as a new charge or mint.

`begin()` still treats a non-unique integrity error as a lost race. A source wallet deleted after the new pre-check and before the insert can still 500.

`complete()` now runs every stored body through FastAPI's JSON encoder. The suites above passed. The full MCP upstream file was not run. A body that the encoder cannot handle would now fail the response write after the side effect, where `default=str` used to store a string.

Reading every header line changes the OpenAPI type of `Idempotency-Key` on these routes from a string to an array of strings. One header on the wire behaves as before. Agent HTTP governance already published the array form. Direct top-up stays 410 and still ignores the header.

---

# Break report: gateway idempotency on billing and permit callers

Summary: 5 breaks found, 5 fixed and tested, 0 fixed but failing, 0 blocked.

Local gateway tests only. Nothing was deployed, and no production database or URL was used.

## High: a second Idempotency-Key line was ignored, then charged

What broke: Charge, transfer, agent-wallet create, permit create, action-permit create, permit-request create, and x402 settle read Idempotency-Key as one string. A request with two different lines was stored under the first line only. A later call that sent only the second line was a new charge, transfer, permit, or settlement. The same routes also stored a blank key, a key longer than 128 characters, and a key with a control character. MCP and AWI already refuse those.

How to reproduce: POST `/v1/billing/charge` with two `Idempotency-Key` headers, `charge-line-a` and `charge-line-b`. Before the fix the call returned 200 and wrote a debit. POST again with only `charge-line-b` and a second debit was written. The same pattern minted a permit, approved a simulated permit request, and settled x402. A key of 129 characters, a key of three spaces, and a key containing a newline were also accepted and charged.

Root cause: scalar `Header()` parameters in `gateway/app/routers/billing.py` (agent wallet, charge, transfer), `gateway/app/routers/permits.py` (`create_permit`, `issue_action_permit`), `gateway/app/routers/permit_requests.py` (`create_permit_request`), and `gateway/app/routers/x402.py` (`settle_payment_required`). Starlette returns the first line for a scalar header. Those handlers never called `resolve_client_idempotency_key`.

Fix: `resolve_idempotency_key_lines` in `gateway/app/routers/http_idempotency.py` (line 102). The routes above declare the header as `list[str]` so every line is visible, then refuse a bad or conflicting key with HTTP 400 `invalid_idempotency_key` before any debit, mint, or settlement. Identical lines still collapse to one key. A missing required header stays HTTP 422. API key issuance still uses `begin_http_idempotency` and was not changed.

Test results: the new cases failed before the fix (charge, transfer, agent wallet, permit, permit request, and x402 each returned success and performed the side effect). They pass after the fix. See the command log at the bottom.

## High: overlapping permit requests with one key and different terms both paged a human

What broke: Two creates with the same idempotency key and different `max_credits`, sent while the first Sentinel call was still in flight, both paged a human. The second request returned 202 for its own terms. With the same terms, Sentinel was called twice. A sequential retry was already safe.

How to reproduce: In real (non-simulated) mode, hold the first `create_approval` open, then POST `/v1/permit-requests` again with the same key and `max_credits` 500. Before the fix the second call returned 202. Releasing the first call left two Sentinel creates. The same-terms overlap left `len(created) == 2`.

Root cause: `PermitRequestService.create` in `gateway/app/services/permit_requests.py` called `_create_remote` before the unique insert. `_persist_new` (the `IntegrityError` branch) returned the winning row without comparing `request_hash`. In simulated mode the loser then ran `_decide` on that winner.

Fix: The unique row is inserted before Sentinel is called (create, around the `_persist_new` call now at line 418). A different hash raises `PermitRequestConflictError` and does not page or decide the winner. A same-hash loser that finds a pending row with no Sentinel id, younger than 120 seconds, returns that row and does not page again. If Sentinel fails, the unpaged claim is deleted, so the outage retry test still sees an empty table. A claim older than 120 seconds is paged on the next retry. The Sentinel key is still derived from the stored terms.

Test results: `test_concurrent_different_terms_conflict_without_a_second_page` returned 202 before the fix and 409 after it, with one Sentinel create for the original 20 credits. `test_concurrent_same_terms_page_the_human_once` saw 2 creates before the fix and 1 after it. The existing outage, sequential conflict, and single-page tests pass.

## High: a transfer correlation id was left out of the replay hash

What broke: The same idempotency key, wallets, and amount, with a different `correlation_id`, replayed 200. Money did not move twice. The second caller was shown the first transfer, including a `transfer_id` equal to the first correlation id. `correlation_id` is written on both ledger rows and becomes `transfer_id` when it is set (`wallet_engine.transfer`).

How to reproduce: POST `/v1/billing/transfer` with key `xfer-corr-1` and `correlation_id=corr-a`, then the same URL with `correlation_id=corr-b`. Before the fix the second call was 200 and the body was the first transfer with string amounts.

Root cause: `transfer_wallets` in `gateway/app/routers/billing.py` hashed `from_wallet_id`, `to_wallet_id`, `amount`, and `description` only.

Fix: When the caller sends `correlation_id`, it is included in the hashed payload (`billing.py` line 1057). Omitting it keeps the previous hash, so older retries that never sent one still match. A different id is HTTP 409 `idempotency_key_reused`. The same id replays.

Test results: the conflict case was 200 before the fix and 409 after it. Balances show one move of 1000. The same correlation id replays a body equal to the first response.

## Medium: a transfer replay body did not match the body the caller already got

What broke: The first successful transfer returned numeric amounts. The replay returned those amounts as strings (`"1000.0"`, `"4000.00000000"`). A 404 for a missing destination was stored as `{"error","message"}` and replayed that way, while the live response was `{"detail": "Wallet not found: ..."}`. A 402 was stored as the inner object and replayed without the `detail` wrapper the live response used. A client that rejects the replay and sends a new key can move the credits again.

How to reproduce: Transfer 1000 with one idempotency key and compare the two JSON bodies. Before the fix they differed on `amount`, `from_balance_after`, and `to_balance_after`. Repeat for a missing destination (404) and for an amount larger than the balance (402).

Root cause: `transfer_wallets` passed the engine dict, which contains `Decimal` values, to `IdempotencyService.complete`. `complete` in `gateway/app/services/idempotency.py` uses `json.dumps(..., default=str)`. Error branches stored a different object than `HTTPException` renders.

Fix: The success body is passed through `jsonable_encoder` and returned as that JSON (`billing.py` line 1094), and that same object is what `complete` stores. The 404, 402, and transfer `ValueError` branches store the `{"detail": ...}` object the live response uses.

Test results: success, 404, and 402 replays compared unequal before the fix and equal after it. Balances do not move on the error replays.

## Medium: a keyed transfer from an unknown wallet returned 500

What broke: POST `/v1/billing/transfer` with an idempotency key and a source wallet that does not exist raised `sqlite3.IntegrityError: FOREIGN KEY constraint failed` and surfaced as a server error. The idempotency row's `wallet_id` references `wallets`. The unkeyed path answers 404.

How to reproduce: POST `/v1/billing/transfer?from_wallet_id=wal-missing-source&to_wallet_id=wal-missing-dest&amount=1` with header `Idempotency-Key: xfer-missing-source`.

Root cause: `transfer_wallets` called `begin_http_idempotency` before checking that the source wallet exists. `begin_with_record` treats an `IntegrityError` as a lost race and re-raises when no row exists.

Fix: If `money.get_wallet(from_wallet_id)` is missing, the handler returns 404 with `Wallet not found: ...` before opening a record (`billing.py` line 1041). A missing destination, when the source exists, is still the engine's 404 and is replayed.

Test results: the keyed missing-source call raised `IntegrityError` before the fix and returns 404 twice after it.

## Tests

Before any production edit, from `gateway/`:

```
~/metacode/fleet/heavy .venv/bin/python -m pytest -q tests/test_idempotency_billing_permit_breaks.py tests/test_permit_request_flow.py::test_concurrent_different_terms_conflict_without_a_second_page tests/test_permit_request_flow.py::test_concurrent_same_terms_page_the_human_once --tb=line
```

Result: `17 failed, 2 passed in 2.09s`. The two passes were identical repeated charge lines (already safe, because the first line equals the second) and a permit POST with no Idempotency-Key header (already 422). The 17 failures are the breaks above: success responses and side effects where the new tests require 400 or 409, replay bodies that differ, the foreign-key 500, and the two permit-request races.

After the fix, the decimal text sent to Sentinel was `20.00000000` because the row is saved before the page and the column keeps 8 decimal places. One existing test and the new race test failed on that string only (`2 failed, 70 passed`). The page now sends `format(amount.normalize(), "f")`, which is `20` for that ask.

Final run:

```
~/metacode/fleet/heavy .venv/bin/python -m pytest -q tests/test_permit_request_flow.py tests/test_idempotency_billing_permit_breaks.py --tb=line
```

Result: `62 passed in 2.81s`.

The run that still had the decimal-string failure also passed, before that one-line change: charge retry, charge payload conflict, transfer retry, both agent-wallet idempotency tests, the top-up OpenAPI check, x402 missing-key 422, x402 atomic settlement, x402 conflicting replay, and `test_sponsor_may_issue_permit_for_its_agent`.

Ruff, from `gateway/`:

```
~/metacode/fleet/heavy .venv/bin/ruff check app/routers/http_idempotency.py app/routers/billing.py app/routers/permits.py app/routers/permit_requests.py app/routers/x402.py app/services/permit_requests.py tests/test_idempotency_billing_permit_breaks.py tests/test_permit_request_flow.py tests/conftest.py
```

Result: `All checks passed!`
# Break report: gateway permits

Summary: 2 breaks found, 2 fixed and tested, 0 fixed but still failing, 0 blocked. Expiry on a live reservation and denied-receipt tampering were probed and held.

The two breaks are in `gateway/app/services/permits.py`. Local SQLite tests only. No migration. Postgres was not part of this run.

## 1. High: a bad credit amount can mint budget, wipe it, or crash the check

What broke. `authorize_and_reserve`, `reserve_budget`, and `POST /v1/permits/verify` accepted a negative `estimated_credits`. On a live permit, reserving `-1` lowered `spent_credits` and the call was reported as allowed, which hands budget back. `NaN` did not get that far: the budget comparison raised `decimal.InvalidOperation` (pre-fix line 867). `release_budget` with a negative amount raised `spent_credits`. `release_budget` with a non-storable amount (`1000000000000`) took the clamp and set `spent_credits` to 0, which clears the reservation. Zero is still a legal amount.

How to reproduce. Create a live permit, reserve 4, then call `authorize_and_reserve` with `Decimal("-1")`. Before the fix the verdict was allowed and spent fell. The same amount on `reserve_budget` and on `POST /v1/permits/verify` (`estimated_credits` of `"-1"`) was accepted. `Decimal("NaN")` crashed the comparison. `release_budget(Decimal("-1"))` grew spent. `release_budget(Decimal("1000000000000"))` after a reserve of 2 left spent at 0.

Root cause. `gateway/app/services/permits.py`, the budget comparison inside `_validate_model_for_action`, and the unguarded `spent_credits + amount` / `spent_credits - amount` writes in `authorize_and_reserve`, `reserve_budget`, and `release_budget`. Creation already rejected a non-storable cap. Reservation and release did not. Tool price registration already refused a negative price for this reason. The permit service was still the boundary.

Fix. `_storable_reservation_amount` (line 115) rejects anything that is not a `Decimal` or that fails `credit_amount_fits_storage` (negative, NaN, Infinity, above the storage limit, bad scale). The read path returns `permit_credits_invalid` before lifecycle checks (line 850), so verify and authorize share it. `reserve_budget` (line 1112) and `release_budget` (line 1268) raise `PermitError("permit_credits_invalid")` before any write. Zero still passes. A storable release larger than the current reservation still clamps to 0.

Tests. `tests/test_permit_break_it.py`: `test_negative_estimated_credits_cannot_mint_budget`, `test_non_finite_estimated_credits_cannot_reserve`, `test_verify_rejects_negative_estimated_credits`, `test_release_budget_rejects_amounts_that_grow_or_wipe_spend`. All four failed on the pre-fix run and pass now.

## 2. High: a released receipt stops counting against the aggregate cap

What broke. `aggregate_value_cap` is a bound on cumulative value. After a positive receipt, `release_budget` puts `spent_credits` back to 0 and leaves the receipt in place. The next reservation checked `max(spent, receipt total) + amount` but stored only `spent + amount`. Once spent numerically caught the old receipt, the floor dropped to 0 and further reservations were bounded by spent alone. Worked case: cap 5, receipt 2, spent released to 0. The first new reservation of 2 was stored as spent 2, not 4. The second reservation of 2 was allowed. Cumulative value was the historical 2 plus 4 of new authority, which is 6, over the cap of 5. Six parallel reservations of 2 admitted 2. The same hole is on `reserve_budget` (the AWI path). A separate case, max credits 3 and cap 100 with the same orphan of 2, allowed a new reservation of 2 because the write never tried to store the orphan.

How to reproduce. Create a permit with `aggregate_value_cap` 5 and `max_credits` 100. `reserve_budget` 2, write a receipt with `credits_charged` 2 and outcome `failed_unrefunded`, then `release_budget` 2. Spent is 0. Call `authorize_and_reserve` twice for 2. Before the fix both calls were allowed and the first left spent at 2. The concurrent form is six parallel reservations of 2: before the fix, 2 were allowed.

Root cause. `gateway/app/services/permits.py`, the reservation UPDATE in `authorize_and_reserve` and `reserve_budget`. The cap predicate added a Python floor constant. The SET clause was only `spent_credits + amount`, so a successful reservation did not keep the orphan in the counter. The service comment described that later check as the same arithmetic as a receipt that was never released. It was not: a never-released charge of 2 plus one new reservation of 2 leaves spent at 4 and denies the next 2.

Fix. `_reservation_charge_expr` (line 1056) puts the receipt sum inside the UPDATE. When a cap is set, the statement adds `max(receipt sum - spent, 0)` and uses that same total in the cap predicate and the `max_credits` predicate. A successful reservation of 2 on the example above stores 4. The next reservation of 2 is denied, reason `permit_aggregate_value_cap_exceeded`, and spent stays 4. The read path counts the same floor against both the cap and `max_credits`, so verify does not allow a call the write must refuse. After a 0-row update the floor is computed again from the refreshed row, so a denial is cap or budget rather than a retry loop. In-flight release with no receipt still frees the cap: the floor is 0 and the write matches the old `spent + amount` form. Alert thresholds on `reserve_budget`, when a cap is set, use the spent value observed before the write, because the new counter can rise by more than `amount`.

Tests. `tests/test_permit_break_it.py`: `test_released_receipt_history_is_absorbed_on_the_next_reservation`, `test_reserve_budget_absorbs_released_receipt_history`, `test_concurrent_reservations_cannot_refill_a_released_receipt`, `test_absorption_cannot_push_spent_past_max_credits`. All four failed on the pre-fix run (spent stayed 2, the second reserve was allowed, the race admitted 2, the tight max credits case was allowed). They pass now. `tests/test_permit_v2_constraints.py` had locked the loose result (a second reserve allowed, and the race allowed 1 or 2). Those two tests now expect one admission and spent 4. The no-receipt cap tests in that file were not loosened and still pass, including release-then-reserve and the parallel cap with no receipt history.

Production path checked, not changed. The MCP refund path that calls `release_budget` then signs a receipt uses `credits_charged` 0 (`_finalize_governed_denial`). The upstream refund release followed by that same denial receipt is also 0. Those paths do not leave a positive orphan. The service itself still accepts the state, and the cap tests build it with `release_budget` after a positive receipt. I did not find a current caller that does that in production code. The break is still in the permit service the cap claims to enforce.

## Probed, not a break: expired permit

`authorize_and_reserve` and `reserve_budget` already put `expires_at > now` on the reservation UPDATE and classify `permit_expired` before budget. `test_expired_permit_cannot_be_reserved` backdates `expires_at` by 5 minutes, leaves status `active`, and reserves 1. Both paths return `permit_expired` and spent stays 0. That part passed before the fix. The same test then sends `Decimal("-1")` on the expired permit. Before the fix the reason was `permit_expired` and spent did not move (the deadline check returned before the write). After the fix the reason is `permit_credits_invalid`, and spent still does not move. Replay access still ignores expiry, revocation, and remaining budget on purpose. That was not changed.

## Probed, not a break: denied receipt signing

`test_denied_receipt_signature_rejects_outcome_and_charge_tamper` signs a denial with `credits_charged` 0, `credits_authorized` 1.10, and reason `permit_expired`. Verify returns valid. Flipping the stored outcome to `success` makes verify return `receipt_signature_invalid`. Restoring the outcome and setting `credits_charged` to 5 does the same. This passed before any code change. Existing coverage in `tests/test_receipts.py` already checks reason-code tamper. `_finalize_governed_denial` in `gateway/app/routers/mcp.py` still omits `constraints_evaluated` on denial receipts. That is an evidence gap, not a signature that accepts a rewritten outcome. MCP was not edited.

## Tests run

Pre-fix, before any edit to `permits.py`:

```
cd gateway && ~/metacode/fleet/heavy .venv/bin/pytest -q tests/test_permit_break_it.py --tb=line
```

9 failed, 2 passed in 1.44s. The two that passed were the zero-credit reservation and the denied-receipt tamper. The nine failures are the breaks above, plus the expired-permit test's negative amount (it wanted `permit_credits_invalid` and got `permit_expired`).

After the fix, final tree:

```
cd gateway && ~/metacode/fleet/heavy .venv/bin/pytest -q tests/test_permit_break_it.py tests/test_permit_v2_constraints.py tests/test_permit_budget_integrity.py --tb=line
```

40 passed in 3.04s.

```
cd gateway && ~/metacode/fleet/heavy bash -c '.venv/bin/ruff check app/services/permits.py tests/test_permit_break_it.py tests/test_permit_v2_constraints.py && .venv/bin/pytest -q tests/test_permits.py tests/test_denial_details_and_self_service.py tests/test_receipts.py tests/test_permit_budget_drift_visibility.py tests/test_permit_verification_sessions.py tests/test_quickstart_path.py --tb=line -x'
```

Ruff: all checks passed. Pytest: 74 passed in 10.42s.

The full gateway suite was not run.

## Open questions

- Charge replay bodies were not changed. A charge `LedgerEntry` includes a timestamp, and a strict compare can fail on timestamp text even when the debit is the same. The new charge tests compare `entry_id` and the debit count.
- Closed: a crash after `money.charge` commits and before `complete` no longer strands a keyed `POST /v1/billing/charge`. The charge passes the idempotency record id as `operation_key`, so the debit and the record's ledger link commit together. A retry of the same key, or `reconcile_stuck_records`, stores the reply from that ledger entry. A new key is still a new charge. A row left in progress by a crash before the debit is still 409 on retry, with no money moved. Rows written before this change have no ledger link and are not repaired.
- Closed: `IdempotencyService.complete` keeps the first stored body. A later writer writes nothing. This holds for the ACP checkout branch too.
- A permit-request worker that dies after the insert and before the Sentinel id is saved leaves a pending row. A retry younger than 120 seconds returns that row and does not page. A poll in that window is 503, because `advance` still requires a Sentinel id. After 120 seconds the next create pages. Real Sentinel dedupes that page by the derived key. The test double does not.
- A transfer that was stored before this change, and that included a `correlation_id`, will 409 on retry because the old hash did not contain it. Money does not move on that 409. A client that then picks a new key would transfer again. Retries that never sent a correlation id still match.
- These headers are now `list[str]` in the route signature, so generated OpenAPI may describe Idempotency-Key as an array. One header value still works. The top-up route was not given this parameter.
- API key create and rotate were left on the scalar header path.
- Should a denial receipt from `_finalize_governed_denial` include `constraints_evaluated` the way success receipts do? Verify still holds without it. Left unchanged.
- Is any caller outside MCP, x402, and AWI releasing a reservation after a receipt with a positive `credits_charged`? Those three paths that were read write 0 on the refund receipt, or they do not release once a receipt exists. The service fix covers the state anyway.
- Postgres was not used. The suite here is SQLite. The new cap write is a correlated sum inside the UPDATE. On SQLite that sum is a float. Amounts in these tests were integers and matched. A sum of many fractional credits could disagree with the Decimal read and surface as `permit_write_contended` instead of a clean cap denial. Not reproduced here.
- Zero-credit authorize still succeeds and does not change spent. A free call can still consume a `max_calls_per_tool` slot.
- A storable `release_budget` larger than current spent still clamps to 0. That is the existing drift behavior for a real refund amount.

---

# Break Report: gateway/failure_lab (Oct 8, 2026)

## Summary

Probed the fail-closed surfaces of `gateway/failure_lab` with 8 adversarial
probes (bad observation counts, mismatched observations, malformed operation
identifiers, oversized bodies, type coercions). Found 5 breaks. Fixed 4 with
root-cause patches plus regression tests, all passing. Fixed but failing: 0.
Blocked / left open: 1 (observation binding without identifiers, needs a
contract decision, see finding 5).

All work is local only. No production config, secrets, migrations, or network
calls were involved. No database needed: every fix is in pure functions
covered by unit tests.

## Findings (by severity)

### 1. High: a boolean `True` observation established downstream execution

What broke: `verify()` with
`downstream_observation={"executions": True, ...}` reported
`DOWNSTREAM_EXECUTION_ESTABLISHED`. In Python `bool` is a subclass of `int`,
so the `isinstance(executions, int)` guard accepted it and `True > 0`
counted as one execution.

How to reproduce: sign any receipt, call
`verify(bundle, keys, downstream_observation={"executions": True, ...})`,
read the downstream claim.

Root cause: `gateway/failure_lab/verifier.py`, `_downstream_claim`
(execution-count validation, formerly around line 378).

Fix: reject booleans explicitly (`isinstance(executions, bool)` fails the
observation as unusable, status NOT_ESTABLISHED). Same for any non-int type.

Test results: new test `test_a_boolean_is_not_an_execution_count`
(parametrized True/False) in
`gateway/tests/test_failure_lab_verifier.py`. Confirmed it fails on pre-fix
code (old code returned ESTABLISHED for True) via a read-only
`git show HEAD:` comparison script. Passes on fixed code.

### 2. Medium: an impossible negative execution count was reported as consistent

What broke: `{"executions": -4}` with a non-success outcome returned
NOT_ESTABLISHED with reason text calling the observation "consistent with"
the outcome. Minus four executions cannot happen, so blessing it as
consistent is a false clean bill for the instrument.

How to reproduce: `verify()` with `executions=-4`, outcome
`failed_refunded` or `delivery_uncertain`, read the reason string.

Root cause: same function as finding 1, no lower-bound validation.

Fix: negative counts return NOT_ESTABLISHED with reason "the supplied
observation reported an impossible execution count". An impossible reading
is an instrument error, not evidence for or against execution.

Test results: new test
`test_a_negative_count_is_an_unusable_observation_not_consistency`.
Confirmed old code emitted "consistent" wording; passes on fixed code.

### 3. Medium: an observation naming a different receipt established execution

What broke: `verify()` never compared any identifier between the
observation and the signed payload, so an observation collected for receipt
B (with executions > 0) marked receipt A as executed.

How to reproduce: verify receipt A with an observation carrying
`receipt_id` of receipt B and `executions=1`. Old result: ESTABLISHED.

Root cause: same function; the documented observation shape carries
`operation_id` but the signed payload has no operation field to compare, so
nothing was ever cross-checked.

Fix: when the observation carries a non-empty string `receipt_id` and the
signed payload names a different one, the claim FAILS with a reason naming
both receipts. Matching or absent identifiers behave exactly as before, so
no existing caller (including scenario T10, whose observation carries no
receipt_id) changes status. The `verify()` docstring now documents the
binding rule and recommends callers always bind observations.

Test results: new tests `test_an_observation_of_another_receipt_fails_the_claim`
and `test_an_observation_bound_to_this_receipt_still_establishes`.
Confirmed old code returned ESTABLISHED for the mismatch; both pass fixed.

### 4. Medium: non-string operation ids were coerced into plausible identifiers

What broke: `classify_request()` applied `str()` to whatever the request
carried as `operation_id`, so a dict, number, or bool became a
plausible-looking string (for example `"{'nested': True}"`). That value
matches no fault plan, so an injected fault would silently never fire while
the crossing record reads as normally observed.

How to reproduce: feed a `tools/call` (or `/refunds`) body with
`"operation_id": {"nested": true}` to `classify_request`. Old result:
`(kind, "{'nested': True}")`.

Root cause: `gateway/failure_lab/faults.py`, `classify_request`, both the
MCP and REST branches.

Fix: accept the value only when it is already a string, else record `None`
(visibly unidentified). The real gateway only ever sends strings
(`StrictStr` in the refund tool), so no legitimate traffic changes.

Test results: new `gateway/tests/test_failure_lab_failclosed.py` with
parametrized bad-type cases for both paths plus a positive control.
Confirmed old code coerced; passes fixed.

### 5. Low (open, needs a decision): observations without identifiers are taken on trust

What did not break but is weak by design: an observation carrying no
`receipt_id` (the documented shape has only executions, operation_id,
source) is assumed to describe the receipt being verified. Finding 3 closes
the case where binding info is present but ignored; it cannot close the
case where no binding info exists, because the signed payload carries no
operation identifier to compare against (only receipt_id, request_hash, and
dispatch linkage). Closing it fully means adding `receipt_id` (or
`request_hash`) to the observation contract and threading it through every
scenario that builds one, starting with T10.

No code changed for this. Left as an open question for C.Lee below.

### 6. Low: oversized fault-layer bodies raised instead of refusing cleanly

What broke: a POST body over the 1 MiB buffer raised raw `ValueError` out
of `FaultInjectionMiddleware`, surfacing to the gateway as an
unclassifiable transport error instead of a clean refusal. The tool was
never touched (fail-closed in effect), but the failure mode was a crash,
not a refusal, and nothing recorded the refusal.

How to reproduce: POST more than `_MAX_BODY_BYTES` to `/mcp` through
`FaultInjectionMiddleware`. Old behavior: `ValueError` propagates.

Root cause: `gateway/failure_lab/faults.py`,
`FaultInjectionMiddleware.__call__` called `_read_body` unguarded.

Fix: catch `ValueError`, record a crossing (`fault="oversized_body_rejected"`,
`reached_tool=False`, `delivered=True`, kind `unclassified` so it never
pollutes dispatch counts), and answer 413 with a JSON error. This mirrors
the diagnostic server, which already refuses oversized submissions with 413
(see `test_an_oversized_submission_is_refused`).

Test results: new test
`test_oversized_body_is_refused_as_413_without_reaching_the_tool` in the new
file. Confirmed old code raised `ValueError`; passes fixed.

## What was probed and held

- Float (`1.0`) and string (`"1"`) execution counts: already rejected.
- `False` count on a success receipt: already FAILED the claim correctly.
- Unsigned envelope edits: still verify, and are reported as disagreements.
- Envelope `kid` relabelling: cannot steer key selection (signed bytes win).
- Unknown signed `kid`, disabled keys, key-length checks: all fail closed.
- Redaction and secret plumbing (`secret_values` carries admin key, bearer,
  control token plus environment secrets): complete, no change needed.
- Retired signing keys staying published: deliberate (historical receipts
  stay verifiable), not a bug.
- Scenario verdict logic (T02, T09, T10): guards against empty probe loops
  and ledger reconciliation already present, no change needed.

## Test summary

Commands run from `gateway/` through the slot queue:

- `python -m pytest tests/test_failure_lab_verifier.py tests/test_failure_lab_failclosed.py -q`: 27 passed
- `python -m pytest ...verifier ...failclosed ...evidence ...report ...claims ...harness ...portable_keys -q`: 90 passed
- `python -m pytest ...verifier ...failclosed ...scenarios -q`: 86 passed
- `ruff check failure_lab/ tests/test_failure_lab_failclosed.py tests/test_failure_lab_verifier.py`: all checks passed
- `ruff format` applied to `failure_lab/faults.py`; all touched files format-clean
- No-fix confirmation: new assertions executed against pre-fix modules
  extracted read-only via `git show HEAD:`; all 5 failed there and pass
  with the fix.

Full gateway suite was not run (time and shared-machine load); scenario
integration runs needing the app and databases were not run beyond the
`test_failure_lab_scenarios` file, which passed.

## Open questions

1. Should the downstream-observation contract require `receipt_id`
   (finding 5), with T10 and any other builders updated to supply it?
   Recommend yes, as a follow-up task.
2. No migration, no config, no API changes in this work. Nothing needs a
   decision to land it.

---

# Audit chain break report

4 breaks found. 4 fixed and tested. 0 fixed but failing. 0 blocked.

Middle-link deletion was already rejected (`audit_previous_hash_mismatch`). That case is covered by a test and is not counted above.

Local SQLite tests only. No production calls.

## High: a time window hid a deleted tail

What broke: delete the last audit event for a wallet, then verify with any time window that still covers the survivors (a start date in the past, an end date in the future, or both). The answer was valid. The same deletion with no time window was already reported as `audit_chain_truncated`.

How to reproduce: record three events, delete the last row, call `verify_audit_chain` with `created_after=2000-01-01` or `created_before=2099-01-01`.

Root cause: `gateway/app/services/audit_chain.py` loaded the chain head only when both time filters were absent. A window skipped the anchor that detects a missing tail. The head is now loaded on every verify (snapshot at `audit_chain.py:508`, tail check at `audit_chain.py:667`).

Fix: one snapshot loads every event and the head. Time filters choose which links get a hash walk. The tail is still compared to the head.

Test: `test_time_window_does_not_hide_a_deleted_tail` (three windows). Before the fix each window returned `valid=True` with 2 events. After the fix, `audit_chain_truncated`.

## High: sequence holes and duplicate sequence numbers verified as valid

What broke: `seq` is not part of the signature. Renumber the tail from 3 to 4 and set the head's `last_seq` to 4. Hash order and the head hash still match, so verify returned valid for a chain whose sequences are 1, 2, 4. Collapsing the tail onto the previous sequence (1, 2, 2) and pointing the head at that sequence also returned valid.

How to reproduce: record three events, update the last row's `seq` and the head's `last_seq` as above, call `verify_audit_chain`.

Root cause: `gateway/app/services/audit_chain.py` compared only the last event's seq and chain hash to the head. It never required the sequences to be 1, 2, 3, and so on up to that head. The check is `_first_sequence_break` at `audit_chain.py:70`, applied at `audit_chain.py:679`.

Fix: after the hash walk, if the head row exists, reject the chain unless the stored sequences are exactly 1 through `last_seq`. Reason: `audit_sequence_gap`. A time window does not skip this check.

Test: `test_renumbered_sequence_gap_is_rejected` and `test_duplicate_sequence_is_rejected`. Before the fix both returned `valid=True`. After the fix, `audit_sequence_gap`. The windowed form of the gap test fails the same way.

## High: a missing head looked like a complete chain, and the next append split it

What broke: delete the `audit_chain_heads` row and leave the events. Verify returned valid. The following append treated the wallet as empty, signed the new event as a genesis (no previous hash, seq 1), and stored a new head. The older links then failed verification.

How to reproduce: record two events, delete the head row, call `verify_audit_chain`, then `record_audit_event` again.

Root cause: `gateway/app/services/audit_chain.py` ran the tail check only when a head row was present, and `append_chained_audit_event` inserted a new head whenever the select found none (`audit_chain.py:317`).

Fix: a modern chain (any seq other than 0) with events and no head fails verify with `audit_chain_head_missing` (`audit_chain.py:654`). Append raises `AuditChainHeadMissingError` with that same message and does not insert a row (`audit_chain.py:328`). Chains whose rows are still the old default seq 0, and which have no head, still verify.

Test: `test_missing_head_on_a_modern_chain_is_rejected` and `test_append_refuses_to_start_a_new_genesis_when_the_head_is_gone`. Before the fix, verify returned `valid=True` and the append did not raise. After the fix, verify returns `audit_chain_head_missing`, the append raises `AuditChainHeadMissingError`, and the event count stays 2.

## High: a blank wallet id split the wallet-less chain

What broke: an event with `wallet_id=""` and an event with `wallet_id=None` share one head key (`""`). Verify walked them as two chains. Global verify then reported `audit_chain_truncated` and counted one event.

How to reproduce: `record_audit_event(..., wallet_id=None)` then `record_audit_event(..., wallet_id="")`, then `verify_audit_chain(wallet_id=None)`.

Root cause: `append_chained_audit_event` uses `wallet_id or ""` as the head key, while verify filtered `wallet_id IS NULL` and `wallet_id == ""` separately. The shared filter is `_chain_wallet_filter` at `audit_chain.py:57`. Global wallet ids fold `""` into the null chain at `audit_chain.py:436`.

Fix: NULL and blank wallet ids are one chain on verify, including the predecessor link and the head. Stored wallet ids are unchanged.

Test: `test_blank_wallet_id_shares_the_wallet_less_chain`. Before the fix, global verify returned `valid=False`, reason `audit_chain_truncated`, `checked_events=1`. After the fix, global verify and `verify_audit_chain(wallet_id="")` both return valid with `checked_events=2`.

## Tests

New file: `gateway/tests/test_audit_chain_tamper.py`.

Before any source change:

```
cd gateway && ~/metacode/fleet/heavy .venv/bin/pytest -q tests/test_audit_chain_tamper.py --tb=line -p no:cacheprovider
```

Result: `8 failed, 3 passed in 1.74s`. Failures were the sequence gap, the duplicate sequence, all three time windows, the missing head, the append, and the blank wallet. The three passes were middle-link deletion (already rejected), an empty window on a healthy chain, and a seq 0 chain with no head.

After the fix:

```
cd gateway && ~/metacode/fleet/heavy .venv/bin/ruff check app/services/audit_chain.py tests/test_audit_chain_tamper.py
cd gateway && ~/metacode/fleet/heavy .venv/bin/pytest -q tests/test_audit_chain_tamper.py tests/test_audit_chain.py tests/test_audit_snapshot.py tests/test_audit_chain_contention_surface.py --tb=short -p no:cacheprovider
```

Ruff: `All checks passed!`

Pytest: `35 passed in 13.44s`.

A later run of `tests/test_audit_chain_tamper.py` alone, after the append test was pointed at `AuditChainHeadMissingError`, was `11 passed in 0.44s`.

## Open questions

Rewinding the head to an earlier contiguous prefix is still invisible. Delete the tail, set `last_seq` and `last_chain_hash` to the new last event, and leave sequences 1..k untouched. The rows look like the chain stopped there. Seeing that requires an anchor outside this database. This change does not add one.

A chain that is still all seq 0 and has no head still verifies. The next append on that chain now raises `AuditChainHeadMissingError` instead of signing a new genesis. If any deployment still has those rows, audit writes for that wallet stop until a head is repaired.

`AuditChainHeadMissingError` is not the contention error (`audit_chain_head_contention`). A request that hits it is not retried as a busy chain.

---

# Break report: gateway/app/trust and sandbox services

## Summary

Probed sandbox escape flags, mid-request trust downgrades, and behavioral
sandbox false allows using local code and test setups only. Found 5 real
breaks, fixed all 5, all covered by new regression tests in
`gateway/tests/test_break_trust_sandbox.py` (15 tests). 10 of the 15 fail on
the pre-fix code (the other 5 are positive controls that pass both ways).
Fixed and tested: 5. Fixed but failing: 0. Blocked: 0.

Severity order below: high first.

## Finding 1 (high): behavioral sandbox router leaked env owner wallet id

What broke: `GET /v1/sandbox/behavioral/environments/{id}`, `DELETE` on the
same path, and `POST /v1/sandbox/behavioral/execute` answered a foreign
tenant's environment with 403 including the owner's wallet id in the
response body. Any tenant with a valid key could probe env ids and learn who
owns them. The sibling puzzle-sandbox router already maps this case to 404.

How to reproduce: wallet A creates an `mcp_sandbox` environment; wallet B
requests its state. Pre-fix: 403 with `wallet-victim...` in the body.
Post-fix: 404 identical to a missing id.

Root cause: `gateway/app/routers/sandbox_behavioral.py`, the three handlers
called `auth.require_wallet_access(owner)` directly, which raises 403
echoing the owner id.

Fix: added `_load_owned_env_id` (`sandbox_behavioral.py:44`), which maps a
failed wallet check to 404 without echoing the owner, mirroring
`_load_owned_env` in the puzzle router. All three handlers use it now.

Test results: `test_foreign_environment_is_indistinguishable_from_missing`
fails pre-fix (403, owner id in body), passes post-fix. Owner read, execute,
and delete still return 200/204.

## Finding 2 (high): pattern puzzle accepted any transform word as correct

What broke: guessing `submit_transform` with the word "rotate" solved a
puzzle whose hidden rule was "mirror". Every easy and medium puzzle was
solvable with any of five words, so generalization scores were meaningless.

How to reproduce: create an easy pattern env with seed 1 (rule is mirror),
submit `{"type": "submit_transform", "value": "rotate"}`. Pre-fix: reward
10.0, done. Post-fix: reward -1.0, not done.

Root cause: `gateway/app/services/sandbox.py`, pattern branch of
`_evaluate_action` accepted a fixed keyword list without comparing it to the
environment's own hidden rules.

Fix: added `_expected_transform_keywords` (`sandbox.py:330`), derived from
the env's hidden rules, and the guess must name every transform the rule
hides (hard rules need rotate, invert, and shift). Correct guesses still
solve, including the "color swap" spelling for the color_swap rule.

Test results: wrong-guess and partial-hard-guess tests fail pre-fix, pass
post-fix; correct-guess test passes both ways.

## Finding 3 (medium): api_mock puzzle solvable with repeated bogus calls

What broke: calling `call_endpoint` with a nonexistent path 3 times solved
an easy api_mock environment. Repeating one valid path also solved it.

How to reproduce: create an easy api_mock env, submit
`{"type": "call_endpoint", "value": "/api/v1/does-not-exist"}` three times.
Pre-fix: solved with reward 10.0. Post-fix: never solved, unknown paths get
reward 0 with guidance to discover endpoints first.

Root cause: `gateway/app/services/sandbox.py`, api_mock branch counted every
`call_endpoint` action toward discovery without checking the path or
deduplicating.

Fix: validate the path against the environment's own `mock_api` endpoint
list and count each known path once (`sandbox.py`, api_mock branch). The
endpoint list is already visible in environment state, so this asks nothing
unfair of the agent. Schema-change cadence behavior is unchanged.

Test results: bogus-repeat and valid-repeat tests fail pre-fix, pass
post-fix; calling every real endpoint still solves on both versions.

## Finding 4 (medium): outbound-URL guard trusted platform DNS for ambiguous IPs

What broke: hosts like `http://0177.0.0.1/` (dotted octal for 127.0.0.1)
and `http://0x7f.0.0.1/` failed strict IP parsing and were sent to DNS. On
this Mac they resolve to a global address and were ALLOWED, while glibc and
some browser resolvers read the same strings as loopback. The guard's own
docstring says a headless browser may resolve names differently, so
depending on one platform's getaddrinfo for these forms is a gap in the SSRF
boundary used by the behavioral sandbox HTTP proxy mode.

How to reproduce: `await check_outbound_url("http://0177.0.0.1/")` returned
None (allowed) on this machine. Post-fix it returns
`private_address_blocked` without consulting DNS.

Root cause: `gateway/app/core/url_guard.py`, no fail-closed rule for
numeric-looking hosts that strict parsing rejects.

Fix: added `_is_ambiguous_numeric_literal` (`url_guard.py:61`): all-digit
dotted forms and 0x hex forms that `ipaddress` rejects are refused as
`private_address_blocked` before DNS. Ordinary hostnames (for example a
domain with a numeric label such as 007.com) still take the DNS path, and
all previously pinned verdicts are unchanged.

Test results: new parametrized tests fail pre-fix (DNS gets consulted),
pass post-fix; a control test proves normal hostnames still use DNS.

## Finding 5 (low): navigation accepted JSON true as node 1

What broke: `{"type": "move", "value": true}` moved the agent to node 1
because Python treats True as equal to 1. A mistyped client could wander the
graph without meaning to.

How to reproduce: easy navigation env with seed 0 (node 0 neighbors node
1), submit a boolean move. Pre-fix: moved to node 1 with reward 0.5.
Post-fix: rejected with -0.5 and no state change.

Root cause: `gateway/app/services/sandbox.py`, navigation branch compared
the raw value against integer neighbor ids with no type check.

Fix: non-integer and boolean move targets are rejected before the neighbor
check. Integer moves behave exactly as before.

Test results: boolean-move test fails pre-fix, passes post-fix; integer-move
test passes both ways.

## Investigated but not broken

Sandbox escape flags: `BEHAVIORAL_SANDBOX_PYTHON_BACKEND` values
`unsafe_host` and `host` are both refused at boot in production-like
environments, near-miss spellings (for example `unsafe-host`) fall through
to the disabled path rather than to host execution, Docker failures report
`docker_unavailable` without host fallback, and `ALLOW_PRIVATE_NETWORK_TARGETS`
still blocks non-http schemes. Mid-request downgrade: backend and flag reads
come from the cached settings object per execution with no per-request
override path, and environment ownership has no update path between the
router check and engine use. The 403 versus 404 inconsistency between the
two sandbox routers (Finding 1) was the closest real instance of a trust
boundary downgrade.

## Open questions

1. Should the puzzle-sandbox `_safe_state` also stop exposing the full
   `mock_api` endpoint list, now that scoring depends on it? It is the only
   discovery mechanism today, so I left it.
2. `gateway/.venv` was already untracked in this worktree before I started;
   the runner should avoid committing it.
3. No Postgres-backed concurrency tests were run (SQLite only in this
   environment); the durable-state last-write-wins behavior under two
   writers was not probed.

---

# Break report: gateway permits

Summary: 2 breaks found, 2 fixed and tested, 0 fixed but still failing, 0 blocked. Expiry on a live reservation and denied-receipt tampering were probed and held.

The two breaks are in `gateway/app/services/permits.py`. Local SQLite tests only. No migration. Postgres was not part of this run.

## 1. High: a bad credit amount can mint budget, wipe it, or crash the check

What broke. `authorize_and_reserve`, `reserve_budget`, and `POST /v1/permits/verify` accepted a negative `estimated_credits`. On a live permit, reserving `-1` lowered `spent_credits` and the call was reported as allowed, which hands budget back. `NaN` did not get that far: the budget comparison raised `decimal.InvalidOperation` (pre-fix line 867). `release_budget` with a negative amount raised `spent_credits`. `release_budget` with a non-storable amount (`1000000000000`) took the clamp and set `spent_credits` to 0, which clears the reservation. Zero is still a legal amount.

How to reproduce. Create a live permit, reserve 4, then call `authorize_and_reserve` with `Decimal("-1")`. Before the fix the verdict was allowed and spent fell. The same amount on `reserve_budget` and on `POST /v1/permits/verify` (`estimated_credits` of `"-1"`) was accepted. `Decimal("NaN")` crashed the comparison. `release_budget(Decimal("-1"))` grew spent. `release_budget(Decimal("1000000000000"))` after a reserve of 2 left spent at 0.

Root cause. `gateway/app/services/permits.py`, the budget comparison inside `_validate_model_for_action`, and the unguarded `spent_credits + amount` / `spent_credits - amount` writes in `authorize_and_reserve`, `reserve_budget`, and `release_budget`. Creation already rejected a non-storable cap. Reservation and release did not. Tool price registration already refused a negative price for this reason. The permit service was still the boundary.

Fix. `_storable_reservation_amount` (line 115) rejects anything that is not a `Decimal` or that fails `credit_amount_fits_storage` (negative, NaN, Infinity, above the storage limit, bad scale). The read path returns `permit_credits_invalid` before lifecycle checks (line 850), so verify and authorize share it. `reserve_budget` (line 1112) and `release_budget` (line 1268) raise `PermitError("permit_credits_invalid")` before any write. Zero still passes. A storable release larger than the current reservation still clamps to 0.

Tests. `tests/test_permit_break_it.py`: `test_negative_estimated_credits_cannot_mint_budget`, `test_non_finite_estimated_credits_cannot_reserve`, `test_verify_rejects_negative_estimated_credits`, `test_release_budget_rejects_amounts_that_grow_or_wipe_spend`. All four failed on the pre-fix run and pass now.

## 2. High: a released receipt stops counting against the aggregate cap

What broke. `aggregate_value_cap` is a bound on cumulative value. After a positive receipt, `release_budget` puts `spent_credits` back to 0 and leaves the receipt in place. The next reservation checked `max(spent, receipt total) + amount` but stored only `spent + amount`. Once spent numerically caught the old receipt, the floor dropped to 0 and further reservations were bounded by spent alone. Worked case: cap 5, receipt 2, spent released to 0. The first new reservation of 2 was stored as spent 2, not 4. The second reservation of 2 was allowed. Cumulative value was the historical 2 plus 4 of new authority, which is 6, over the cap of 5. Six parallel reservations of 2 admitted 2. The same hole is on `reserve_budget` (the AWI path). A separate case, max credits 3 and cap 100 with the same orphan of 2, allowed a new reservation of 2 because the write never tried to store the orphan.

How to reproduce. Create a permit with `aggregate_value_cap` 5 and `max_credits` 100. `reserve_budget` 2, write a receipt with `credits_charged` 2 and outcome `failed_unrefunded`, then `release_budget` 2. Spent is 0. Call `authorize_and_reserve` twice for 2. Before the fix both calls were allowed and the first left spent at 2. The concurrent form is six parallel reservations of 2: before the fix, 2 were allowed.

Root cause. `gateway/app/services/permits.py`, the reservation UPDATE in `authorize_and_reserve` and `reserve_budget`. The cap predicate added a Python floor constant. The SET clause was only `spent_credits + amount`, so a successful reservation did not keep the orphan in the counter. The service comment described that later check as the same arithmetic as a receipt that was never released. It was not: a never-released charge of 2 plus one new reservation of 2 leaves spent at 4 and denies the next 2.

Fix. `_reservation_charge_expr` (line 1056) puts the receipt sum inside the UPDATE. When a cap is set, the statement adds `max(receipt sum - spent, 0)` and uses that same total in the cap predicate and the `max_credits` predicate. A successful reservation of 2 on the example above stores 4. The next reservation of 2 is denied, reason `permit_aggregate_value_cap_exceeded`, and spent stays 4. The read path counts the same floor against both the cap and `max_credits`, so verify does not allow a call the write must refuse. After a 0-row update the floor is computed again from the refreshed row, so a denial is cap or budget rather than a retry loop. In-flight release with no receipt still frees the cap: the floor is 0 and the write matches the old `spent + amount` form. Alert thresholds on `reserve_budget`, when a cap is set, use the spent value observed before the write, because the new counter can rise by more than `amount`.

Tests. `tests/test_permit_break_it.py`: `test_released_receipt_history_is_absorbed_on_the_next_reservation`, `test_reserve_budget_absorbs_released_receipt_history`, `test_concurrent_reservations_cannot_refill_a_released_receipt`, `test_absorption_cannot_push_spent_past_max_credits`. All four failed on the pre-fix run (spent stayed 2, the second reserve was allowed, the race admitted 2, the tight max credits case was allowed). They pass now. `tests/test_permit_v2_constraints.py` had locked the loose result (a second reserve allowed, and the race allowed 1 or 2). Those two tests now expect one admission and spent 4. The no-receipt cap tests in that file were not loosened and still pass, including release-then-reserve and the parallel cap with no receipt history.

Production path checked, not changed. The MCP refund path that calls `release_budget` then signs a receipt uses `credits_charged` 0 (`_finalize_governed_denial`). The upstream refund release followed by that same denial receipt is also 0. Those paths do not leave a positive orphan. The service itself still accepts the state, and the cap tests build it with `release_budget` after a positive receipt. I did not find a current caller that does that in production code. The break is still in the permit service the cap claims to enforce.

## Probed, not a break: expired permit

`authorize_and_reserve` and `reserve_budget` already put `expires_at > now` on the reservation UPDATE and classify `permit_expired` before budget. `test_expired_permit_cannot_be_reserved` backdates `expires_at` by 5 minutes, leaves status `active`, and reserves 1. Both paths return `permit_expired` and spent stays 0. That part passed before the fix. The same test then sends `Decimal("-1")` on the expired permit. Before the fix the reason was `permit_expired` and spent did not move (the deadline check returned before the write). After the fix the reason is `permit_credits_invalid`, and spent still does not move. Replay access still ignores expiry, revocation, and remaining budget on purpose. That was not changed.

## Probed, not a break: denied receipt signing

`test_denied_receipt_signature_rejects_outcome_and_charge_tamper` signs a denial with `credits_charged` 0, `credits_authorized` 1.10, and reason `permit_expired`. Verify returns valid. Flipping the stored outcome to `success` makes verify return `receipt_signature_invalid`. Restoring the outcome and setting `credits_charged` to 5 does the same. This passed before any code change. Existing coverage in `tests/test_receipts.py` already checks reason-code tamper. `_finalize_governed_denial` in `gateway/app/routers/mcp.py` still omits `constraints_evaluated` on denial receipts. That is an evidence gap, not a signature that accepts a rewritten outcome. MCP was not edited.

## Tests run

Pre-fix, before any edit to `permits.py`:

```
cd gateway && ~/metacode/fleet/heavy .venv/bin/pytest -q tests/test_permit_break_it.py --tb=line
```

9 failed, 2 passed in 1.44s. The two that passed were the zero-credit reservation and the denied-receipt tamper. The nine failures are the breaks above, plus the expired-permit test's negative amount (it wanted `permit_credits_invalid` and got `permit_expired`).

After the fix, final tree:

```
cd gateway && ~/metacode/fleet/heavy .venv/bin/pytest -q tests/test_permit_break_it.py tests/test_permit_v2_constraints.py tests/test_permit_budget_integrity.py --tb=line
```

40 passed in 3.04s.

```
cd gateway && ~/metacode/fleet/heavy bash -c '.venv/bin/ruff check app/services/permits.py tests/test_permit_break_it.py tests/test_permit_v2_constraints.py && .venv/bin/pytest -q tests/test_permits.py tests/test_denial_details_and_self_service.py tests/test_receipts.py tests/test_permit_budget_drift_visibility.py tests/test_permit_verification_sessions.py tests/test_quickstart_path.py --tb=line -x'
```

Ruff: all checks passed. Pytest: 74 passed in 10.42s.

The full gateway suite was not run.

## Open questions

- Should a denial receipt from `_finalize_governed_denial` include `constraints_evaluated` the way success receipts do? Verify still holds without it. Left unchanged.
- Is any caller outside MCP, x402, and AWI releasing a reservation after a receipt with a positive `credits_charged`? Those three paths that were read write 0 on the refund receipt, or they do not release once a receipt exists. The service fix covers the state anyway.
- Postgres was not used. The suite here is SQLite. The new cap write is a correlated sum inside the UPDATE. On SQLite that sum is a float. Amounts in these tests were integers and matched. A sum of many fractional credits could disagree with the Decimal read and surface as `permit_write_contended` instead of a clean cap denial. Not reproduced here.
- Zero-credit authorize still succeeds and does not change spent. A free call can still consume a `max_calls_per_tool` slot.
- A storable `release_budget` larger than current spent still clamps to 0. That is the existing drift behavior for a real refund amount.

---

# Break Report: gateway/failure_lab (Oct 8, 2026)

## Summary

Probed the fail-closed surfaces of `gateway/failure_lab` with 8 adversarial
probes (bad observation counts, mismatched observations, malformed operation
identifiers, oversized bodies, type coercions). Found 5 breaks. Fixed 4 with
root-cause patches plus regression tests, all passing. Fixed but failing: 0.
Blocked / left open: 1 (observation binding without identifiers, needs a
contract decision, see finding 5).

All work is local only. No production config, secrets, migrations, or network
calls were involved. No database needed: every fix is in pure functions
covered by unit tests.

## Findings (by severity)

### 1. High: a boolean `True` observation established downstream execution

What broke: `verify()` with
`downstream_observation={"executions": True, ...}` reported
`DOWNSTREAM_EXECUTION_ESTABLISHED`. In Python `bool` is a subclass of `int`,
so the `isinstance(executions, int)` guard accepted it and `True > 0`
counted as one execution.

How to reproduce: sign any receipt, call
`verify(bundle, keys, downstream_observation={"executions": True, ...})`,
read the downstream claim.

Root cause: `gateway/failure_lab/verifier.py`, `_downstream_claim`
(execution-count validation, formerly around line 378).

Fix: reject booleans explicitly (`isinstance(executions, bool)` fails the
observation as unusable, status NOT_ESTABLISHED). Same for any non-int type.

Test results: new test `test_a_boolean_is_not_an_execution_count`
(parametrized True/False) in
`gateway/tests/test_failure_lab_verifier.py`. Confirmed it fails on pre-fix
code (old code returned ESTABLISHED for True) via a read-only
`git show HEAD:` comparison script. Passes on fixed code.

### 2. Medium: an impossible negative execution count was reported as consistent

What broke: `{"executions": -4}` with a non-success outcome returned
NOT_ESTABLISHED with reason text calling the observation "consistent with"
the outcome. Minus four executions cannot happen, so blessing it as
consistent is a false clean bill for the instrument.

How to reproduce: `verify()` with `executions=-4`, outcome
`failed_refunded` or `delivery_uncertain`, read the reason string.

Root cause: same function as finding 1, no lower-bound validation.

Fix: negative counts return NOT_ESTABLISHED with reason "the supplied
observation reported an impossible execution count". An impossible reading
is an instrument error, not evidence for or against execution.

Test results: new test
`test_a_negative_count_is_an_unusable_observation_not_consistency`.
Confirmed old code emitted "consistent" wording; passes on fixed code.

### 3. Medium: an observation naming a different receipt established execution

What broke: `verify()` never compared any identifier between the
observation and the signed payload, so an observation collected for receipt
B (with executions > 0) marked receipt A as executed.

How to reproduce: verify receipt A with an observation carrying
`receipt_id` of receipt B and `executions=1`. Old result: ESTABLISHED.

Root cause: same function; the documented observation shape carries
`operation_id` but the signed payload has no operation field to compare, so
nothing was ever cross-checked.

Fix: when the observation carries a non-empty string `receipt_id` and the
signed payload names a different one, the claim FAILS with a reason naming
both receipts. Matching or absent identifiers behave exactly as before, so
no existing caller (including scenario T10, whose observation carries no
receipt_id) changes status. The `verify()` docstring now documents the
binding rule and recommends callers always bind observations.

Test results: new tests `test_an_observation_of_another_receipt_fails_the_claim`
and `test_an_observation_bound_to_this_receipt_still_establishes`.
Confirmed old code returned ESTABLISHED for the mismatch; both pass fixed.

### 4. Medium: non-string operation ids were coerced into plausible identifiers

What broke: `classify_request()` applied `str()` to whatever the request
carried as `operation_id`, so a dict, number, or bool became a
plausible-looking string (for example `"{'nested': True}"`). That value
matches no fault plan, so an injected fault would silently never fire while
the crossing record reads as normally observed.

How to reproduce: feed a `tools/call` (or `/refunds`) body with
`"operation_id": {"nested": true}` to `classify_request`. Old result:
`(kind, "{'nested': True}")`.

Root cause: `gateway/failure_lab/faults.py`, `classify_request`, both the
MCP and REST branches.

Fix: accept the value only when it is already a string, else record `None`
(visibly unidentified). The real gateway only ever sends strings
(`StrictStr` in the refund tool), so no legitimate traffic changes.

Test results: new `gateway/tests/test_failure_lab_failclosed.py` with
parametrized bad-type cases for both paths plus a positive control.
Confirmed old code coerced; passes fixed.

### 5. Low (open, needs a decision): observations without identifiers are taken on trust

What did not break but is weak by design: an observation carrying no
`receipt_id` (the documented shape has only executions, operation_id,
source) is assumed to describe the receipt being verified. Finding 3 closes
the case where binding info is present but ignored; it cannot close the
case where no binding info exists, because the signed payload carries no
operation identifier to compare against (only receipt_id, request_hash, and
dispatch linkage). Closing it fully means adding `receipt_id` (or
`request_hash`) to the observation contract and threading it through every
scenario that builds one, starting with T10.

No code changed for this. Left as an open question for C.Lee below.

### 6. Low: oversized fault-layer bodies raised instead of refusing cleanly

What broke: a POST body over the 1 MiB buffer raised raw `ValueError` out
of `FaultInjectionMiddleware`, surfacing to the gateway as an
unclassifiable transport error instead of a clean refusal. The tool was
never touched (fail-closed in effect), but the failure mode was a crash,
not a refusal, and nothing recorded the refusal.

How to reproduce: POST more than `_MAX_BODY_BYTES` to `/mcp` through
`FaultInjectionMiddleware`. Old behavior: `ValueError` propagates.

Root cause: `gateway/failure_lab/faults.py`,
`FaultInjectionMiddleware.__call__` called `_read_body` unguarded.

Fix: catch `ValueError`, record a crossing (`fault="oversized_body_rejected"`,
`reached_tool=False`, `delivered=True`, kind `unclassified` so it never
pollutes dispatch counts), and answer 413 with a JSON error. This mirrors
the diagnostic server, which already refuses oversized submissions with 413
(see `test_an_oversized_submission_is_refused`).

Test results: new test
`test_oversized_body_is_refused_as_413_without_reaching_the_tool` in the new
file. Confirmed old code raised `ValueError`; passes fixed.

## What was probed and held

- Float (`1.0`) and string (`"1"`) execution counts: already rejected.
- `False` count on a success receipt: already FAILED the claim correctly.
- Unsigned envelope edits: still verify, and are reported as disagreements.
- Envelope `kid` relabelling: cannot steer key selection (signed bytes win).
- Unknown signed `kid`, disabled keys, key-length checks: all fail closed.
- Redaction and secret plumbing (`secret_values` carries admin key, bearer,
  control token plus environment secrets): complete, no change needed.
- Retired signing keys staying published: deliberate (historical receipts
  stay verifiable), not a bug.
- Scenario verdict logic (T02, T09, T10): guards against empty probe loops
  and ledger reconciliation already present, no change needed.

## Test summary

Commands run from `gateway/` through the slot queue:

- `python -m pytest tests/test_failure_lab_verifier.py tests/test_failure_lab_failclosed.py -q`: 27 passed
- `python -m pytest ...verifier ...failclosed ...evidence ...report ...claims ...harness ...portable_keys -q`: 90 passed
- `python -m pytest ...verifier ...failclosed ...scenarios -q`: 86 passed
- `ruff check failure_lab/ tests/test_failure_lab_failclosed.py tests/test_failure_lab_verifier.py`: all checks passed
- `ruff format` applied to `failure_lab/faults.py`; all touched files format-clean
- No-fix confirmation: new assertions executed against pre-fix modules
  extracted read-only via `git show HEAD:`; all 5 failed there and pass
  with the fix.

Full gateway suite was not run (time and shared-machine load); scenario
integration runs needing the app and databases were not run beyond the
`test_failure_lab_scenarios` file, which passed.

## Open questions

1. Should the downstream-observation contract require `receipt_id`
   (finding 5), with T10 and any other builders updated to supply it?
   Recommend yes, as a follow-up task.
2. No migration, no config, no API changes in this work. Nothing needs a
   decision to land it.


## PR 32 review follow-up

Historical API-key create and rotate rows keyed by FastAPI's latin-1 header
text are checked before opening a UTF-8 identity. Existing rows are read only:
completed rows replay, and in-progress rows refuse another mint. New rows
continue to use the decoded UTF-8 identity. Four regression cases cover both
routes and both row states, using product-created records.

The historical transfer test now creates a real transfer and changes only its
stored request hash to the historical shape. Its retry returns the original
body and leaves balances at 4975 and 25.

Review follow-up validation: `test_http_idempotency_breaks.py` has 18 passing
cases (14 existing plus four API-key compatibility cases). Together with
`test_api_keys.py` and `test_rotate_api_keys.py`, 96 tests pass.
