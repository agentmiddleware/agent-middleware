"""Generated conformance, isolation and malformed-input tests against real code.

Run with AMW_HYPOTHESIS_MAX_EXAMPLES=2000 for a longer fuzz pass (default 200).
Malformed JCS inputs must reject deterministically; they must never yield a
forwarded key. Accepted fuzz inputs must canonicalize and derive without error.
"""

from __future__ import annotations

import hashlib
import json
import os
import selectors
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest
from hypothesis import assume, example, given, strategies as st

from app.services.jcs import CanonicalizationError
from tests.idempotency_key_adapter import (
    canonical_payload,
    canonical_payload_hash,
    derive_forwarded_key,
    derive_from_request_hash,
    hash_forwarded_key,
    reference_canonical_key_json,
    reference_forwarded_key,
)
from tests.idempotency_key_strategies import (
    CALLER_RAW_KEYS,
    JSON_PAYLOADS,
    JSON_VALUES,
    NONBLANK_TEXT,
)

ROOT = Path(__file__).resolve().parents[2]
VECTORS = json.loads((ROOT / "spec/forwarded-key-v1/vectors.json").read_text())[
    "vectors"
]


@given(
    wallet=NONBLANK_TEXT,
    tool=NONBLANK_TEXT,
    raw_key=CALLER_RAW_KEYS,
    request_hash=st.binary(min_size=32, max_size=32).map(bytes.hex),
)
def test_real_derivation_equals_independent_spec_model(
    wallet: str, tool: str, raw_key: str, request_hash: str
) -> None:
    key = derive_from_request_hash(wallet, tool, request_hash, raw_key)
    assert key == reference_forwarded_key(
        wallet_id=wallet,
        endpoint=tool,
        idempotency_key=raw_key,
        request_hash=request_hash,
    )
    assert len(key) == 69
    assert key.startswith("fwd1-")
    assert set(key[5:]) <= set("0123456789abcdef")
    assert hash_forwarded_key(key) == hashlib.sha256(key.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("vector", VECTORS, ids=lambda vector: vector["name"])
def test_real_and_reference_agree_with_every_spec_vector(
    vector: dict[str, Any],
) -> None:
    inputs = vector["inputs"]
    assert reference_canonical_key_json(**inputs) == vector["canonical_json"]
    assert reference_forwarded_key(**inputs) == vector["expected_key"]
    key = derive_from_request_hash(
        inputs["wallet_id"],
        inputs["endpoint"],
        inputs["request_hash"],
        inputs["idempotency_key"],
    )
    assert key == vector["expected_key"]
    assert hash_forwarded_key(key) == vector["expected_key_hash"]

    # Exercise the real request canonicalizer wherever the vector includes
    # payload preimages, not only the already-computed request_hash input.
    derivation = vector.get("request_hash_derivation", {})
    pairs = {
        "before": "before_request_hash",
        "after": "after_request_hash",
        "tool_a": "tool_a_request_hash",
        "tool_b": "tool_b_request_hash",
        "ordering_a": "request_hash_a",
        "ordering_b": "request_hash_b",
    }
    for payload_name, hash_name in pairs.items():
        if payload_name in derivation:
            assert (
                canonical_payload_hash(derivation[payload_name])
                == derivation[hash_name]
            )


@pytest.fixture(scope="module")
def independent_interpreters():
    """Two clean processes with different hash seeds, reused for each example.

    Module scope avoids per-example interpreter startup and any mutable
    function-scoped fixture state. Each line calls the real pure derivation.
    """
    with ExitStack() as stack:
        processes = []
        for seed in ("1", "987654321"):
            process = stack.enter_context(
                subprocess.Popen(
                    [sys.executable, "-u", "-m", "tests.idempotency_key_adapter"],
                    cwd=ROOT / "gateway",
                    env={**os.environ, "PYTHONHASHSEED": seed},
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
            processes.append(process)
        try:
            yield processes
        finally:
            for process in processes:
                process.terminate()
            for process in processes:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


@given(
    wallet=NONBLANK_TEXT,
    tool=NONBLANK_TEXT,
    payload=JSON_PAYLOADS,
    raw_key=CALLER_RAW_KEYS,
)
def test_stable_across_calls_and_independent_processes(
    independent_interpreters,
    wallet: str,
    tool: str,
    payload: dict[str, Any],
    raw_key: str,
) -> None:
    inputs = dict(wallet_id=wallet, tool=tool, payload=payload, caller_raw_key=raw_key)
    expected = derive_forwarded_key(**inputs)
    assert derive_forwarded_key(**inputs) == expected
    assert expected == reference_forwarded_key(
        wallet_id=wallet,
        endpoint=tool,
        idempotency_key=raw_key,
        request_hash=hashlib.sha256(
            canonical_payload(payload).encode("utf-8")
        ).hexdigest(),
    )
    for process in independent_interpreters:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(json.dumps(inputs) + "\n")
        process.stdin.flush()
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            assert selector.select(timeout=15), "derivation subprocess did not respond"
        line = process.stdout.readline()
        assert line, f"derivation subprocess exited with {process.poll()}"
        assert json.loads(line) == expected


@given(
    wallet=NONBLANK_TEXT,
    tool=NONBLANK_TEXT,
    payload=JSON_PAYLOADS,
    changed_payload=JSON_PAYLOADS,
    raw_key=CALLER_RAW_KEYS,
)
def test_each_binding_is_sensitive_to_changes(
    wallet: str,
    tool: str,
    payload: dict[str, Any],
    changed_payload: dict[str, Any],
    raw_key: str,
) -> None:
    # Sensitivity is to canonical content, not Python equality (1 and True
    # compare equal in Python but are distinct JSON values).
    assume(canonical_payload(payload) != canonical_payload(changed_payload))
    key = derive_forwarded_key(wallet, tool, payload, raw_key)
    changed_keys = [
        derive_forwarded_key(wallet + "x", tool, payload, raw_key),
        derive_forwarded_key(wallet, tool + "x", payload, raw_key),
        derive_forwarded_key(wallet, tool, changed_payload, raw_key),
        derive_forwarded_key(wallet, tool, payload, raw_key + "x"),
    ]
    assert key not in changed_keys
    assert len(set(changed_keys)) == len(changed_keys)


def _reverse_objects(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _reverse_objects(item) for key, item in reversed(value.items())}
    if isinstance(value, list):
        return [_reverse_objects(item) for item in value]
    return value


@given(
    wallet=NONBLANK_TEXT,
    tool=NONBLANK_TEXT,
    payload=JSON_PAYLOADS,
    raw_key=CALLER_RAW_KEYS,
)
def test_json_order_and_insignificant_whitespace_do_not_change_key(
    wallet: str, tool: str, payload: dict[str, Any], raw_key: str
) -> None:
    # Keep at least two keys at two levels even when Hypothesis draws {}.
    wrapped = {"arguments": payload, "nested": {"first": payload, "last": None}}
    compact = json.dumps(wrapped, ensure_ascii=False, separators=(",", ":"))
    pretty = json.dumps(_reverse_objects(wrapped), ensure_ascii=True, indent=3)
    assert compact != pretty
    first, second = json.loads(compact), json.loads(" \n\t" + pretty + "\r\n ")
    assert canonical_payload(first) == canonical_payload(second)
    assert derive_forwarded_key(wallet, tool, first, raw_key) == derive_forwarded_key(
        wallet, tool, second, raw_key
    )


@given(
    wallets=st.sets(NONBLANK_TEXT, min_size=2, max_size=32),
    tool=NONBLANK_TEXT,
    payload=JSON_PAYLOADS,
    raw_key=CALLER_RAW_KEYS,
)
def test_generated_wallet_set_has_no_cross_wallet_collisions(
    wallets: set[str], tool: str, payload: dict[str, Any], raw_key: str
) -> None:
    keys = {derive_forwarded_key(wallet, tool, payload, raw_key) for wallet in wallets}
    assert len(keys) == len(wallets)


@given(value=JSON_VALUES, depth=st.integers(min_value=0, max_value=64))
@example(value={"😀": "e\u0301", "～": "é", "null": "NaN"}, depth=96)
@example(
    value=["NaN", "-NaN", "Infinity", "-Infinity", "1e9999", str(10**400)], depth=64
)
@example(value=2**200, depth=1)  # Exactly representable large ints remain valid JCS.
@example(value=3.248679993973293e16, depth=1)
def test_fuzz_accepted_payloads_are_deterministic(value: Any, depth: int) -> None:
    for index in range(depth):
        value = [value] if index % 2 else {"nested": value}
    payload = {"arguments": value}
    canonical = canonical_payload(payload)
    key = derive_forwarded_key(
        "fuzz-wallet-input", "fuzz-endpoint", payload, "fuzz-key"
    )
    assert canonical_payload(payload) == canonical
    assert (
        derive_forwarded_key("fuzz-wallet-input", "fuzz-endpoint", payload, "fuzz-key")
        == key
    )


@given(
    malformed=st.one_of(
        st.integers(min_value=54, max_value=2048).map(lambda power: 2**power + 1),
        st.sampled_from([float("nan"), float("inf"), float("-inf")]),
        st.binary(max_size=32),
        st.integers(min_value=0xD800, max_value=0xDFFF).map(chr),
    ),
    depth=st.integers(min_value=0, max_value=32),
)
@example(malformed=10**400, depth=32)
def test_fuzz_malformed_payloads_reject_deterministically(
    malformed: Any, depth: int
) -> None:
    for _ in range(depth):
        malformed = {"nested": malformed}
    payload = {"arguments": malformed}
    messages = []
    for _ in range(2):
        with pytest.raises(CanonicalizationError) as error:
            derive_forwarded_key(
                "fuzz-wallet-input", "fuzz-endpoint", payload, "fuzz-key"
            )
        messages.append(str(error.value))
    assert messages[0] == messages[1]


@pytest.mark.xfail(
    strict=True,
    raises=UnicodeEncodeError,
    reason=(
        "app.services.jcs.dump sorts object keys with utf-16be before the "
        "string validator, so a lone surrogate key raises UnicodeEncodeError. "
        "Malformed input must raise CanonicalizationError."
    ),
)
@given(surrogate=st.integers(min_value=0xD800, max_value=0xDFFF).map(chr))
def test_malformed_object_key_rejection_is_deterministic(surrogate: str) -> None:
    messages = []
    for _ in range(2):
        with pytest.raises(CanonicalizationError) as error:
            derive_forwarded_key(
                "fuzz-wallet-input", "fuzz-endpoint", {surrogate: 0}, "key"
            )
        messages.append(str(error.value))
    assert messages[0] == messages[1]
