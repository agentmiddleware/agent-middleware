"""Tests for the Verifiable Intent + AMW checkout demo.

Covers compact VI allow/block constraint checks and the end to end demo
script (allow, block over limit, block wrong merchant, retry once).
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEMO_DIR = _REPO_ROOT / "examples" / "verifiable-intent-demo"
_VI_PATH = _DEMO_DIR / "vi" / "compact.py"

_spec = importlib.util.spec_from_file_location("vi_compact_demo", _VI_PATH)
assert _spec is not None and _spec.loader is not None
vi_compact = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = vi_compact
_spec.loader.exec_module(vi_compact)

ALLOWED = {
    "id": "192.0.2.10",
    "name": "192.0.2.10",
    "website": "https://192.0.2.10/",
}
OTHER = {
    "id": "192.0.2.11",
    "name": "192.0.2.11",
    "website": "https://192.0.2.11/",
}


def _intent():
    signed, _key = vi_compact.issue_intent(
        prompt_summary="Demo intent",
        allowed_merchants=[ALLOWED],
        currency="USD",
        min_amount=100,
        max_amount=5000,
    )
    return signed


def test_vi_allows_amount_within_limit() -> None:
    signed = _intent()
    fulfillment = vi_compact.Fulfillment(
        merchant=ALLOWED,
        payment_amount={"amount": 2999, "currency": "USD"},
    )
    result = vi_compact.check_constraints(signed, fulfillment)
    assert result.satisfied
    assert "mandate.payment.amount_range" in result.checked
    assert "mandate.checkout.allowed_merchants" in result.checked


def test_vi_blocks_amount_over_limit() -> None:
    signed = _intent()
    fulfillment = vi_compact.Fulfillment(
        merchant=ALLOWED,
        payment_amount={"amount": 7500, "currency": "USD"},
    )
    result = vi_compact.check_constraints(signed, fulfillment)
    assert not result.satisfied
    assert any("exceeds maximum" in item for item in result.violations)


def test_vi_blocks_wrong_merchant() -> None:
    signed = _intent()
    fulfillment = vi_compact.Fulfillment(
        merchant=OTHER,
        payment_amount={"amount": 1999, "currency": "USD"},
    )
    result = vi_compact.check_constraints(signed, fulfillment)
    assert not result.satisfied
    assert any("not in allowed merchants" in item for item in result.violations)


def test_vi_rejects_tampered_mandate() -> None:
    signed = _intent()
    signed.mandate.payment_constraints[0]["max"] = 99999
    result = vi_compact.verify_signed_intent(signed)
    assert not result.satisfied
    assert any("digest mismatch" in item for item in result.violations)


def test_vi_rejects_replacement_signed_with_untrusted_key() -> None:
    trusted = _intent()
    forged, _key = vi_compact.issue_intent(
        prompt_summary="Forged broader intent",
        allowed_merchants=[OTHER],
        currency="USD",
        min_amount=100,
        max_amount=99999,
    )
    fulfillment = vi_compact.Fulfillment(
        merchant=OTHER,
        payment_amount={"amount": 90000, "currency": "USD"},
    )
    result = vi_compact.check_constraints(
        forged,
        fulfillment,
        trusted_holder_jwk=trusted.holder_jwk,
    )
    assert not result.satisfied
    assert any("trusted user key" in item for item in result.violations)


def test_vi_rejects_empty_merchant_id_when_allowlist_has_ids() -> None:
    signed = _intent()
    fulfillment = vi_compact.Fulfillment(
        merchant={"id": "", "name": ALLOWED["name"], "website": ALLOWED["website"]},
        payment_amount={"amount": 2999, "currency": "USD"},
    )
    result = vi_compact.check_constraints(signed, fulfillment)
    assert not result.satisfied
    assert any("not in allowed merchants" in item for item in result.violations)


def test_vi_rejects_non_integer_amount() -> None:
    signed = _intent()
    fulfillment = vi_compact.Fulfillment(
        merchant=ALLOWED,
        payment_amount={"amount": 2999.9, "currency": "USD"},  # type: ignore[dict-item]
    )
    result = vi_compact.check_constraints(signed, fulfillment)
    assert not result.satisfied
    assert any("must be an integer" in item for item in result.violations)


def test_verifiable_intent_demo_runs_without_network() -> None:
    """Run the real demo in isolation and reject any attempted socket connection."""
    script = _DEMO_DIR / "demo.py"
    runner = """
import runpy
import socket
import sys

def reject_network(*args, **kwargs):
    raise AssertionError("verifiable intent demo attempted network access")

socket.create_connection = reject_network
socket.socket.connect = reject_network
socket.socket.connect_ex = reject_network
runpy.run_path(sys.argv[1], run_name="__main__")
"""
    completed = subprocess.run(
        [sys.executable, "-c", runner, str(script)],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    out = completed.stdout
    assert "Verifiable Intent + Agent Middleware checkout demo" in out
    assert "Merchant stub dispatches: 1" in out
    assert "Offline Ed25519 receipt verification: verified" in out
    assert "outcome: success" in out
    assert "outcome: failed_refunded" in out
    assert "ALLOW  ORD-1001" in out
    assert "BLOCK  ORD-1002" in out
    assert "BLOCK  ORD-1003" in out

    decisions = json.loads(
        (_DEMO_DIR / "output" / "decisions.json").read_text(encoding="utf-8")
    )
    assert len(decisions) == 3
    assert decisions[0]["vi_satisfied"] is True
    assert decisions[0]["merchant_dispatched"] is True
    assert decisions[1]["vi_satisfied"] is False
    assert decisions[1]["merchant_dispatched"] is False
    assert decisions[2]["vi_satisfied"] is False
    assert decisions[2]["merchant_dispatched"] is False
