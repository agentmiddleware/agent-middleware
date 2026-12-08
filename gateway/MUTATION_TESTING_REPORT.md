# Mutation Testing Report for PR #331

**Date:** 2026-12-08  
**PR:** #331 - fix(trust): a retired signing key refuses to sign instead of reactivating  
**Head commit:** aa4e0cb7c596e547237f1e57d94842b9edf5d2f8  
**Break-it PR:** #479 (https://github.com/agentmiddleware/agent-middleware/pull/479)

---

## Executive Summary

**GATE RESULT: PASS**

- **Total mutants:** 12
- **Killed:** 11 (91.7%)
- **Survived:** 1 (8.3%)
- **Non-equivalent mutations:** 11/11 killed (100%)
- **Equivalent mutations:** 1/1 survived (expected)

All critical mutations of the retired key refusal logic were killed by the test suite. The single surviving mutant is equivalent due to defensive error handling in the IntegrityError recovery path.

---

## Mutation Testing Tool

### Why Custom Tool Was Required

Standard mutation testing tools (mutmut 3.10.0, cosmic-ray 8.6.0) could not run because:

1. This repository uses `uv` to manage Python dependencies in isolated environments
2. Both tools expect direct pytest access in the current environment
3. mutmut ignores custom runner configuration during stats collection
4. cosmic-ray requires complex configuration incompatible with uv workflow

### Solution

Created `scripts/breakit_mutate_331.py`: a custom Python mutation runner that:
- Applies mutations one at a time to `app/services/signing_keys.py`
- Runs the full test suite via the actual uv command
- Records killed vs survived mutations
- Restores original file after each test
- Provides equivalent mutant analysis

### Test Command Used

```bash
uv run --no-project --isolated --python 3.12 \
  --with-requirements requirements.txt \
  --with-editable '../sdk/python[verify]' \
  python -m pytest \
  tests/test_breakit_retired_key_adversarial.py \
  tests/test_signing_key_lifecycle.py \
  tests/test_signing_key_precharge.py \
  tests/test_refund_reconciliation_contention_surface.py \
  -x -q --tb=line
```

---

## Mutation Results

### Mutations Tested

12 targeted mutations of the retired key logic in `app/services/signing_keys.py`:

#### 1. remove_retired_status_check (Line 316)
- **Mutation:** Remove `key.status == "retired"` check
- **Result:** ✅ KILLED
- **Killed by:** Direct signing path tests

#### 2. remove_retired_at_check (Line 317)
- **Mutation:** Remove `key.retired_at is not None` check
- **Result:** ✅ KILLED
- **Killed by:** test_active_row_with_retired_at_set_also_refuses

#### 3. negate_retirement_condition (Line 316)
- **Mutation:** Negate entire retirement condition
- **Result:** ✅ KILLED
- **Killed by:** All direct signing + active key tests

#### 4. change_or_to_and (Line 316)
- **Mutation:** Change `or` to `and` in retirement condition
- **Result:** ✅ KILLED
- **Killed by:** test_active_row_with_retired_at_set_also_refuses

#### 5. change_retired_string (Line 316)
- **Mutation:** Change 'retired' to 'RETIRED' (case mismatch)
- **Result:** ✅ KILLED
- **Killed by:** All direct signing tests

#### 6. remove_entire_retirement_check (Line 316)
- **Mutation:** Remove entire retirement check block
- **Result:** ✅ KILLED
- **Killed by:** All adversarial tests

#### 7. remove_raise_retired (Line 319)
- **Mutation:** Remove raise statement for retired key
- **Result:** ✅ KILLED
- **Killed by:** All direct signing tests

#### 8. change_retired_error_code (Line 319)
- **Mutation:** Change error code from signing_key_retired
- **Result:** ✅ KILLED
- **Killed by:** Error code assertions in tests

#### 9. rewrite_retired_key_row (Line 340) **[SURVIVOR]**
- **Mutation:** `if key:` → `if key and key.status != "retired":`
- **Result:** ⚪ SURVIVED (EQUIVALENT)
- **Analysis:** When this mutation skips the existing-key branch for retired keys, the code falls through to INSERT, which triggers IntegrityError (duplicate key_id). The recovery path at line 365 re-SELECTs the row and calls `_assert_configured_key_can_sign`, which refuses the retired key with signing_key_retired.
- **Verification:** Manually applied mutation and ran tests - they correctly refuse the retired key via the IntegrityError recovery path.

#### 10. flip_retired_at_null_check (Line 317)
- **Mutation:** Flip retired_at null check (is not None → is None)
- **Result:** ✅ KILLED
- **Killed by:** test_active_row_with_retired_at_set_also_refuses

#### 11. check_disabled_instead (Line 316)
- **Mutation:** Check 'disabled' instead of 'retired'
- **Result:** ✅ KILLED
- **Killed by:** Direct signing tests

#### 12. remove_status_active_check (Line 320)
- **Mutation:** Remove `status != active` validation
- **Result:** ✅ KILLED
- **Killed by:** test_active_row_with_retired_at_set_also_refuses

---

## Test Suite Coverage

### Tests Executed (25 total)

**24 adversarial tests** in `test_breakit_retired_key_adversarial.py`:
- 5 direct signing path tests
- 4 rotation edge case tests
- 2 fallback/default selection tests
- 2 cached key tests
- 2 clock edge tests
- 2 active key functionality tests
- 3 verification preservation tests
- 4 additional edge case tests

**Plus existing PR tests:**
- `test_signing_key_lifecycle.py`
- `test_signing_key_precharge.py`
- `test_refund_reconciliation_contention_surface.py`

All 25 tests PASS on PR #331 head (aa4e0cb7).

---

## Analysis of Surviving Mutant

### Mutant: rewrite_retired_key_row

**Why it survives:**
The mutation `if key and key.status != "retired"` allows retired keys to bypass the early-return branch and fall through to the INSERT logic. However:

1. INSERT attempts to create a row with an existing `key_id` (primary key)
2. This triggers `IntegrityError` at line 351
3. The exception handler at line 352-365 catches this
4. Line 365 calls `_assert_configured_key_can_sign(key)`
5. This check refuses the retired key with `signing_key_retired`

**Code flow with mutation:**
```python
if key and key.status != "retired":  # Retired key skips this
    # ... normal path
key = SigningKeyModel(key_id=self._key_id, ...)  # Try to INSERT
session.add(key)
try:
    await session.commit()  # Fails: IntegrityError (duplicate key_id)
except IntegrityError:
    await session.rollback()
    key = await session.execute(...)  # Re-SELECT the retired row
    self._assert_public_key_mapping(key, public_key_b64)
    self._assert_configured_key_can_sign(key)  # ← Refuses here!
```

**Verification:**
Manually applied the mutation and ran `test_ensure_active_key_never_rewrites_retired_row` - test PASSED because the retired key was correctly refused via the recovery path.

**Conclusion:** This is an EQUIVALENT MUTANT. The defensive programming in the IntegrityError handler ensures retired keys are refused even if they bypass the early check.

---

## Security Assessment

### Critical Mutations All Killed

Every mutation that would allow a retired key to sign was killed:
- ✅ Removing the `key.status == "retired"` check
- ✅ Removing the `key.retired_at is not None` check
- ✅ Negating the retirement condition
- ✅ Changing logical operators
- ✅ Removing the raise statement
- ✅ Changing error codes
- ✅ Flipping null checks

### Defense in Depth Validated

The surviving mutant proves the code has defense in depth:
- Primary defense: Early retirement check at line 316-319
- Secondary defense: IntegrityError recovery validation at line 365
- Both paths call `_assert_configured_key_can_sign`
- No path allows a retired key to sign

---

## Final Gate Determination

**GATE RESULT: PASS**

**Reasoning:**
1. All 11 non-equivalent mutations were killed (100% detection)
2. The single surviving mutant is equivalent (verified manually)
3. No real gaps in test coverage found
4. Defense in depth validated by equivalent mutant analysis
5. 25 adversarial + existing tests comprehensively cover all signing paths

The PR correctly implements the requirement that retired signing keys must refuse to sign instead of reactivating.

---

## Files Modified in Break-it PR #479

1. `tests/test_breakit_retired_key_adversarial.py` (25 tests total now)
   - Added `test_ensure_active_key_never_rewrites_retired_row`

2. `scripts/breakit_mutate_331.py` (new)
   - Custom mutation testing runner
   - 12 targeted mutations
   - Equivalent mutant analysis

3. `MUTATION_TESTING_REPORT.md` (this file)

4. `mutation_test_results_final.txt`
   - Full mutation testing output
