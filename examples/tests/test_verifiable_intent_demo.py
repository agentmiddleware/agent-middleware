"""Tests for the Verifiable Intent + AMW checkout demo.

Covers compact VI allow/block constraint checks and the end to end demo
script (allow, block over limit, block wrong merchant, retry once).
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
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


def test_vi_allows_exact_max_amount() -> None:
    signed = _intent()
    fulfillment = vi_compact.Fulfillment(
        merchant=ALLOWED,
        payment_amount={"amount": 5000, "currency": "USD"},
    )
    result = vi_compact.check_constraints(signed, fulfillment)
    assert result.satisfied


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
    signed.mandate_payload["payment_constraints"][0]["max"] = 99999
    result = vi_compact.verify_signed_intent(signed)
    assert not result.satisfied
    assert any("digest mismatch" in item for item in result.violations)


def test_vi_enforces_constraints_from_signed_payload_not_mutable_mandate() -> None:
    """Mutating only the in-memory mandate must not widen the signed allowlist."""
    merchants = [dict(ALLOWED)]
    signed, _key = vi_compact.issue_intent(
        prompt_summary="Frozen merchant list",
        allowed_merchants=merchants,
        currency="USD",
        min_amount=100,
        max_amount=5000,
    )
    merchants[0] = dict(OTHER)
    signed.mandate.checkout_constraints[0]["allowed"] = [dict(OTHER)]
    fulfillment = vi_compact.Fulfillment(
        merchant=OTHER,
        payment_amount={"amount": 1999, "currency": "USD"},
    )
    result = vi_compact.check_constraints(signed, fulfillment)
    assert not result.satisfied
    assert any("not in allowed merchants" in item for item in result.violations)

    still_allowed = vi_compact.Fulfillment(
        merchant=ALLOWED,
        payment_amount={"amount": 1999, "currency": "USD"},
    )
    assert vi_compact.check_constraints(signed, still_allowed).satisfied


def test_vi_rejects_mandate_with_extra_field() -> None:
    signed = _intent()
    raw = signed.to_dict()
    raw["mandate"]["extra_claim"] = "injected"
    try:
        vi_compact.SignedIntent.from_dict(raw)
        raise AssertionError("expected unknown field rejection")
    except ValueError as exc:
        assert "unknown fields" in str(exc)

    # Even if construction bypasses from_dict, the received payload must fail.
    bypassed = vi_compact.SignedIntent(
        mandate=signed.mandate,
        holder_jwk=signed.holder_jwk,
        alg=signed.alg,
        signature=signed.signature,
        signing_input_sha256=signed.signing_input_sha256,
        mandate_payload=raw["mandate"],
    )
    result = vi_compact.verify_signed_intent(bypassed)
    assert not result.satisfied
    assert any("digest mismatch" in item for item in result.violations)


def test_vi_rejects_mandate_with_missing_field() -> None:
    signed = _intent()
    raw = signed.to_dict()
    del raw["mandate"]["vct_checkout"]
    try:
        vi_compact.SignedIntent.from_dict(raw)
        raise AssertionError("expected missing field rejection")
    except ValueError as exc:
        assert "missing fields" in str(exc)


def test_vi_rejects_changed_timestamp_format() -> None:
    signed = _intent()
    raw = signed.to_dict()
    raw["mandate"]["iat"] = str(raw["mandate"]["iat"])
    try:
        vi_compact.SignedIntent.from_dict(raw)
        raise AssertionError("expected timestamp type rejection")
    except TypeError as exc:
        assert "iat must be an integer" in str(exc)

    bypassed = vi_compact.SignedIntent(
        mandate=signed.mandate,
        holder_jwk=signed.holder_jwk,
        alg=signed.alg,
        signature=signed.signature,
        signing_input_sha256=signed.signing_input_sha256,
        mandate_payload=raw["mandate"],
    )
    result = vi_compact.verify_signed_intent(bypassed)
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


def test_vi_rejects_missing_currency() -> None:
    signed = _intent()
    fulfillment = vi_compact.Fulfillment(
        merchant=ALLOWED,
        payment_amount={"amount": 2999},
    )
    result = vi_compact.check_constraints(signed, fulfillment)
    assert not result.satisfied
    assert any("Missing currency" in item for item in result.violations)


def test_vi_rejects_malformed_signature_encoding() -> None:
    signed = _intent()
    broken = copy.deepcopy(signed)
    broken.signature = "%%%not-base64%%%"
    result = vi_compact.verify_signed_intent(broken)
    assert not result.satisfied
    assert any("ES256 signature invalid" in item for item in result.violations)


def test_vi_rejects_wrong_es256_signature() -> None:
    signed = _intent()
    other, _key = vi_compact.issue_intent(
        prompt_summary="Other intent",
        allowed_merchants=[ALLOWED],
        currency="USD",
        min_amount=100,
        max_amount=5000,
    )
    swapped = vi_compact.SignedIntent(
        mandate=signed.mandate,
        holder_jwk=signed.holder_jwk,
        alg=signed.alg,
        signature=other.signature,
        signing_input_sha256=signed.signing_input_sha256,
        mandate_payload=copy.deepcopy(signed.mandate_payload),
    )
    result = vi_compact.verify_signed_intent(swapped)
    assert not result.satisfied
    assert any("ES256 signature invalid" in item for item in result.violations)


def test_vi_rejects_truncated_es256_signature() -> None:
    signed = _intent()
    truncated = copy.deepcopy(signed)
    truncated.signature = signed.signature[:8]
    result = vi_compact.verify_signed_intent(truncated)
    assert not result.satisfied
    assert any("ES256 signature invalid" in item for item in result.violations)


def test_vi_rejects_non_canonical_base64url_signature() -> None:
    signed = _intent()
    padded = copy.deepcopy(signed)
    padded.signature = signed.signature + "="
    result = vi_compact.verify_signed_intent(padded)
    assert not result.satisfied
    assert any("ES256 signature invalid" in item for item in result.violations)

    # Standard base64 alphabet (+/) must not verify either.
    raw = vi_compact._b64url_decode(signed.signature)
    std = __import__("base64").b64encode(raw).decode("ascii").rstrip("=")
    if "+" in std or "/" in std:
        standard = copy.deepcopy(signed)
        standard.signature = std
        result = vi_compact.verify_signed_intent(standard)
        assert not result.satisfied
        assert any("ES256 signature invalid" in item for item in result.violations)


def test_verifiable_intent_demo_runs_without_network() -> None:
    """Run the real demo in isolation and reject any attempted socket connection."""
    script = _DEMO_DIR / "demo.py"
    with tempfile.TemporaryDirectory(prefix="vi-demo-test-") as tmp:
        output_dir = Path(tmp) / "artifacts"
        runner = r"""
import asyncio
import os
import runpy
import socket
import sys

attempts = []

def reject_network(*args, **kwargs):
    attempts.append(("connect", args, kwargs))
    raise OSError("verifiable intent demo attempted network access")

def reject_dns(*args, **kwargs):
    attempts.append(("dns", args, kwargs))
    raise OSError("verifiable intent demo attempted DNS lookup")

socket.create_connection = reject_network
socket.socket.connect = reject_network
socket.socket.connect_ex = reject_network
socket.getaddrinfo = reject_dns
os.environ["VI_DEMO_OUTPUT_DIR"] = sys.argv[2]
# Hostile host env: outbound channels and tight velocity that would freeze.
os.environ["POSTHOG_API_KEY"] = "phc_should_not_leak"
os.environ["TYPESAFE_API_KEY"] = "ts_should_not_leak"
os.environ["JEV_RISK_GUARD"] = "enforce"
os.environ["SLACK_WEBHOOK_URL"] = "https://hooks.slack.example/services/fake"
os.environ["RESEND_API_KEY"] = "re_should_not_leak"
os.environ["ALERT_FROM_EMAIL"] = "alerts@example.com"
os.environ["SENTINEL_API_URL"] = "https://sentinel.example"
os.environ["SENTINEL_API_KEY"] = "sentinel_should_not_leak"
os.environ["VELOCITY_HOURLY_LIMIT"] = "0.0001"
os.environ["VELOCITY_DAILY_LIMIT"] = "0.0001"
os.environ["VELOCITY_FREEZE_THRESHOLD"] = "1"
os.environ["RECEIPT_ISSUER"] = "https://evil.example"
try:
    try:
        runpy.run_path(sys.argv[1], run_name="__main__")
    except SystemExit as exc:
        if exc.code not in (0, None):
            raise
    # Exercise the freeze notification path under the cleared sandbox config.
    # demo.py exits via SystemExit(0); continue in this process afterward.
    sys.path.insert(0, "gateway")
    from app.services.notifications import NotificationService

    svc = NotificationService()
    if svc._slack_webhook_url or svc._resend_api_key:
        raise SystemExit("sandbox left outbound notification channels enabled")
    asyncio.run(
        svc.send_wallet_frozen_alert(
            wallet_id="w-demo-isolation",
            reason="anomalous_spend",
            sponsor_email="sponsor@example.com",
        )
    )
    print("FREEZE_NOTIFICATION_EXERCISED=1")
finally:
    print(f"OUTBOUND_ATTEMPTS={len(attempts)}")
    if attempts:
        raise SystemExit(f"outbound attempts were recorded: {attempts!r}")
"""
        completed = subprocess.run(
            [sys.executable, "-c", runner, str(script), str(output_dir)],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env=os.environ.copy(),
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
        out = completed.stdout
        assert "OUTBOUND_ATTEMPTS=0" in out
        assert "FREEZE_NOTIFICATION_EXERCISED=1" in out
        assert "Verifiable Intent + Agent Middleware checkout demo" in out
        assert "Merchant stub dispatches: 1" in out
        assert "Offline Ed25519 receipt verification: verified" in out
        assert "outcome: success" in out
        assert "outcome: failed_refunded" in out
        assert "ALLOW  ORD-1001" in out
        assert "BLOCK  ORD-1002" in out
        assert "BLOCK  ORD-1003" in out
        assert "at most 5000 USD cents" in out

        decisions = json.loads(
            (output_dir / "decisions.json").read_text(encoding="utf-8")
        )
        assert len(decisions) == 3
        assert decisions[0]["vi_satisfied"] is True
        assert decisions[0]["merchant_dispatched"] is True
        assert decisions[1]["vi_satisfied"] is False
        assert decisions[1]["merchant_dispatched"] is False
        assert decisions[2]["vi_satisfied"] is False
        assert decisions[2]["merchant_dispatched"] is False
