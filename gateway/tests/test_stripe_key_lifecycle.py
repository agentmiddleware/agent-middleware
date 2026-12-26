"""SEL-1011: Stripe API key must not bind at import; rotation must reach calls.

Fails on main (module-level ``stripe.api_key = settings.STRIPE_SECRET_KEY``),
passes after call-time ``api_key=`` resolution in kyc_service and
stripe_integration.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import stripe

from app.core.config import get_settings
from app.services.agent_money import get_agent_money
from app.services.kyc_service import KYCService, KYCVerificationError
from app.services.stripe_integration import (
    PaymentsNotConfiguredError,
    StripeIntegration,
)

pytestmark = pytest.mark.anyio

_GATEWAY_ROOT = Path(__file__).resolve().parents[1]


def test_importing_kyc_and_stripe_modules_does_not_mutate_global_api_key() -> None:
    """A fresh process import must leave ``stripe.api_key`` untouched.

    Uses a subprocess so reload cannot replace ``StripeIntegration`` in this
    pytest process (which would break ACP stubs that patch the class).
    """
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_GATEWAY_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    env.setdefault("STATE_BACKEND", "memory")
    env.setdefault("ALLOW_METADATA_CREATE_ALL", "true")
    env.setdefault("VALID_API_KEYS", "test-key")
    env.setdefault("API_KEY_HASH_PEPPER", "lifecycle-test-pepper")
    env["STRIPE_SECRET_KEY"] = "sk_test_should_not_become_global"

    script = """
import stripe
sentinel = "sk_test_lifecycle_sentinel_not_from_settings"
stripe.api_key = sentinel
import app.services.kyc_service  # noqa: F401
assert stripe.api_key == sentinel, f"kyc_service mutated: {stripe.api_key!r}"
import app.services.stripe_integration  # noqa: F401
assert stripe.api_key == sentinel, f"stripe_integration mutated: {stripe.api_key!r}"
print("ok")
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(_GATEWAY_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ok" in proc.stdout


async def test_rotated_stripe_secret_key_is_passed_to_kyc_and_payments(
    clean_database, monkeypatch
) -> None:
    """After import, changing STRIPE_SECRET_KEY must update the next SDK call."""
    settings = get_settings()
    first_key = "sk_test_lifecycle_key_v1"
    second_key = "sk_test_lifecycle_key_v2"
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", first_key)

    sponsor = await get_agent_money().create_sponsor_wallet(
        sponsor_name="Stripe key lifecycle",
        email=f"stripe-key-lifecycle-{uuid.uuid4().hex[:12]}@test.com",
        require_kyc=True,
    )
    wallet_id = sponsor.wallet_id

    def _fake_session(_type=None, **_kwargs):
        fake = MagicMock()
        fake.id = f"vs_{uuid.uuid4().hex[:12]}"
        fake.url = "https://verify.stripe.test/lifecycle"
        return fake

    with patch(
        "app.services.kyc_service.stripe.identity.VerificationSession.create",
        side_effect=_fake_session,
    ) as mock_kyc_create:
        await KYCService().create_verification_session(
            wallet_id, "https://example.test/return"
        )
        assert mock_kyc_create.call_args.kwargs["api_key"] == first_key

        monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", second_key)
        await KYCService().create_verification_session(
            wallet_id, "https://example.test/return"
        )
        assert mock_kyc_create.call_args.kwargs["api_key"] == second_key

    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", first_key)
    with patch(
        "app.services.stripe_integration.stripe.PaymentIntent.create",
        return_value={
            "id": "pi_lifecycle_1",
            "status": "succeeded",
            "amount": 50,
            "currency": "usd",
        },
    ) as mock_pi_create:
        await StripeIntegration().charge_shared_payment_token(
            spt_token="tok_lifecycle",
            amount_minor=50,
            currency="usd",
            idempotency_key="lifecycle-charge-1",
        )
        assert mock_pi_create.call_args.kwargs["api_key"] == first_key

        monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", second_key)
        await StripeIntegration().charge_shared_payment_token(
            spt_token="tok_lifecycle",
            amount_minor=50,
            currency="usd",
            idempotency_key="lifecycle-charge-2",
        )
        assert mock_pi_create.call_args.kwargs["api_key"] == second_key


async def test_empty_stripe_secret_does_not_fall_back_to_global_api_key(
    clean_database, monkeypatch
) -> None:
    """An empty configured key must not reuse leftover process-global stripe.api_key."""
    leftover = "sk_test_leftover_from_health_probe"
    previous = stripe.api_key
    stripe.api_key = leftover
    monkeypatch.setattr(get_settings(), "STRIPE_SECRET_KEY", "")
    try:
        sponsor = await get_agent_money().create_sponsor_wallet(
            sponsor_name="Stripe key lifecycle empty",
            email=f"stripe-key-lifecycle-empty-{uuid.uuid4().hex[:12]}@test.com",
            require_kyc=True,
        )

        with patch(
            "app.services.kyc_service.stripe.identity.VerificationSession.create"
        ) as mock_kyc_create:
            with pytest.raises(KYCVerificationError, match="Stripe is not configured"):
                await KYCService().create_verification_session(
                    sponsor.wallet_id, "https://example.test/return"
                )
            mock_kyc_create.assert_not_called()

        with patch(
            "app.services.stripe_integration.stripe.PaymentIntent.create"
        ) as mock_pi_create:
            with pytest.raises(PaymentsNotConfiguredError):
                await StripeIntegration().charge_shared_payment_token(
                    spt_token="tok_lifecycle_empty",
                    amount_minor=50,
                    currency="usd",
                    idempotency_key="lifecycle-charge-empty",
                )
            mock_pi_create.assert_not_called()

        with patch(
            "app.services.stripe_integration.stripe.PaymentIntent.cancel"
        ) as mock_pi_cancel:
            with pytest.raises(PaymentsNotConfiguredError):
                await StripeIntegration().cancel_payment_intent("pi_lifecycle_empty")
            mock_pi_cancel.assert_not_called()

        with patch(
            "app.services.stripe_integration.stripe.PaymentIntent.retrieve"
        ) as mock_pi_retrieve:
            with pytest.raises(PaymentsNotConfiguredError):
                await StripeIntegration()._rehydrate_top_up_replay(
                    {"payment_intent_id": "pi_lifecycle_replay"}
                )
            mock_pi_retrieve.assert_not_called()
    finally:
        stripe.api_key = previous
