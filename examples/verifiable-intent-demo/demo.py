"""AMW in front of a VI authorized simulated merchant checkout.

Flow:
1. A user issues a compact Verifiable Intent mandate (merchant allowlist and
   max amount) signed with a throwaway ES256 key generated at runtime.
2. An agent presents that intent while calling a simulated checkout tool
   through an in process Agent Middleware gateway.
3. The VI gated tool verifies the intent signature and constraints before the
   merchant stub runs. AMW still enforces the permit, policy, and at most one
   dispatch per request key. Distinct request keys get a signed receipt; a
   retry with the same request key reuses the original receipt.

Run from the repository root:

    bash examples/verifiable-intent-demo/run.sh
"""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import os
import secrets
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_DIR = Path(__file__).resolve().parent
TOOL = "demo.checkout.complete"


def _output_dir() -> Path:
    override = os.environ.get("VI_DEMO_OUTPUT_DIR", "").strip()
    if override:
        return Path(override)
    candidate = EXAMPLE_DIR / "output"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        probe = candidate / ".write_probe"
        probe.write_text("ok\n", encoding="utf-8")
        probe.unlink()
        return candidate
    except OSError:
        return Path(tempfile.mkdtemp(prefix="vi-demo-output-"))


def _state_parent() -> str | None:
    override = os.environ.get("VI_DEMO_STATE_DIR", "").strip()
    return override or None


# Local merchant identifiers use RFC 5737 documentation addresses.
ALLOWED_MERCHANT = {
    "id": "192.0.2.10",
    "name": "192.0.2.10",
    "website": "https://192.0.2.10/",
}
OTHER_MERCHANT = {
    "id": "192.0.2.11",
    "name": "192.0.2.11",
    "website": "https://192.0.2.11/",
}

sys.path.insert(0, str(EXAMPLE_DIR))
sys.path.insert(0, str(ROOT / "gateway"))
sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))

from vi.compact import (
    Fulfillment,
    SignedIntent,
    check_constraints,
    issue_intent,
)


def configure_sandbox(database: Path) -> str:
    """Generate temporary auth and signing material before importing the gateway."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import (
        Encoding,
        NoEncryption,
        PrivateFormat,
    )

    signing_seed = Ed25519PrivateKey.generate().private_bytes(
        Encoding.Raw, PrivateFormat.Raw, NoEncryption()
    )
    admin_key = secrets.token_urlsafe(32)
    # Clear outbound integrations and pin local velocity/issuer settings so a
    # host env cannot freeze the demo wallet and post its id to Slack, Resend,
    # PostHog, TypeSafe, or Sentinel, and so offline receipt verification keeps
    # matching PUBLIC_URL.
    os.environ.update(
        {
            "DATABASE_URL": f"sqlite+aiosqlite:///{database}",
            "STATE_BACKEND": "memory",
            "REDIS_URL": "",
            "ENVIRONMENT": "local",
            "PUBLIC_URL": "http://sandbox",
            "RECEIPT_ISSUER": "http://sandbox",
            "VALID_API_KEYS": admin_key,
            "TRUST_MODE_ENABLED": "true",
            "ALLOW_LEGACY_UNPERMITTED_MCP": "false",
            "ENABLE_PROOF_SURFACES": "false",
            "ENABLE_DEMO_TENANT": "false",
            "MCP_UPSTREAM_ENABLED": "false",
            "TRUST_SIGNING_KEY_ID": "vi-demo-ed25519",
            "TRUST_SIGNING_PRIVATE_KEY_B64": base64.b64encode(signing_seed).decode(),
            "RATE_LIMIT_PER_MINUTE": "1000000",
            "POSTHOG_API_KEY": "",
            "POSTHOG_HOST": "",
            "JEV_RISK_GUARD": "off",
            "TYPESAFE_API_KEY": "",
            "SLACK_WEBHOOK_URL": "",
            "RESEND_API_KEY": "",
            "ALERT_FROM_EMAIL": "",
            "SENTINEL_API_URL": "",
            "SENTINEL_API_KEY": "",
            "VELOCITY_HOURLY_LIMIT": "1000000",
            "VELOCITY_DAILY_LIMIT": "10000000",
            "VELOCITY_ALERT_THRESHOLD": "1000000",
            "VELOCITY_FREEZE_THRESHOLD": "1000000",
            "API_KEY_HEADER": "X-API-Key",
        }
    )
    return admin_key


class ViAuthorizationError(RuntimeError):
    """Raised when the VI proof fails before the merchant stub runs."""


class CheckoutGate:
    """VI verification gate in front of a simulated merchant checkout stub."""

    def __init__(
        self,
        *,
        trusted_holder_jwk: dict[str, str],
        expected_intent_id: str,
    ) -> None:
        # Pin a private copy of the user key and intent id outside tool args.
        self.trusted_holder_jwk = copy.deepcopy(trusted_holder_jwk)
        self.expected_intent_id = expected_intent_id
        self.merchant_dispatches: list[dict[str, Any]] = []
        self.decisions: list[dict[str, Any]] = []

    def complete(
        self,
        *,
        merchant_id: str,
        merchant_name: str,
        merchant_website: str,
        amount_cents: int,
        currency: str,
        intent_id: str,
        vi_signed_intent: dict[str, Any],
        order_id: str,
    ) -> dict[str, Any]:
        decision = {
            "intent_id": intent_id,
            "order_id": order_id,
            "merchant_id": merchant_id,
            "amount_cents": amount_cents,
            "currency": currency,
            "vi_satisfied": False,
            "vi_checked": [],
            "vi_violations": [],
            "merchant_dispatched": False,
        }
        self.decisions.append(decision)
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
            decision["vi_violations"].append("amount_cents is not an integer")
            raise ViAuthorizationError("vi_amount_cents_not_integer")
        if amount_cents < 0:
            decision["vi_violations"].append("amount_cents must be nonnegative")
            raise ViAuthorizationError("vi_amount_cents_negative")
        if not merchant_id:
            decision["vi_violations"].append("merchant_id is required")
            raise ViAuthorizationError("vi_merchant_id_required")
        if not isinstance(currency, str) or not currency:
            decision["vi_violations"].append("currency is required")
            raise ViAuthorizationError("vi_currency_required")
        try:
            signed = SignedIntent.from_dict(copy.deepcopy(vi_signed_intent))
        except (TypeError, ValueError, KeyError) as exc:
            decision["vi_violations"].append(f"invalid signed intent: {exc}")
            raise ViAuthorizationError("vi_signed_intent_invalid") from exc
        fulfillment = Fulfillment(
            merchant={
                "id": merchant_id,
                "name": merchant_name,
                "website": merchant_website,
            },
            payment_amount={"amount": amount_cents, "currency": currency},
            payee={
                "id": merchant_id,
                "name": merchant_name,
                "website": merchant_website,
            },
        )
        check = check_constraints(
            signed,
            fulfillment,
            trusted_holder_jwk=copy.deepcopy(self.trusted_holder_jwk),
        )
        decision["vi_satisfied"] = check.satisfied
        decision["vi_checked"] = list(check.checked)
        decision["vi_violations"] = list(check.violations)
        if intent_id != self.expected_intent_id:
            decision["vi_satisfied"] = False
            decision["vi_violations"].append("intent_id does not match trusted intent")
            raise ViAuthorizationError("vi_intent_id_mismatch")
        if signed.mandate.intent_id != self.expected_intent_id:
            decision["vi_satisfied"] = False
            decision["vi_violations"].append(
                "mandate intent_id does not match trusted intent"
            )
            raise ViAuthorizationError("vi_intent_id_mismatch")
        if not check.satisfied:
            raise ViAuthorizationError(
                "vi_constraint_denied:" + ",".join(check.violations)
            )

        confirmation = f"SIM-{secrets.token_hex(4)}"
        self.merchant_dispatches.append(
            {
                "order_id": order_id,
                "merchant_id": merchant_id,
                "amount_cents": amount_cents,
                "confirmation": confirmation,
            }
        )
        decision["merchant_dispatched"] = True
        decision["confirmation"] = confirmation
        return {
            "status": "completed",
            "confirmation": confirmation,
            "intent_id": intent_id,
            "order_id": order_id,
            "merchant_id": merchant_id,
            "amount_cents": amount_cents,
            "currency": currency,
            "simulated": True,
        }


async def post(
    client: Any,
    path: str,
    body: dict[str, Any],
    headers: dict[str, str],
    expected_status: int,
) -> dict[str, Any]:
    response = await client.post(path, json=body, headers=headers)
    if response.status_code != expected_status:
        raise AssertionError(f"{path}: {response.status_code} {response.text}")
    return response.json()


def _checkout_body(
    *,
    wallet_id: str,
    permit_id: str,
    idempotency_key: str,
    merchant: dict[str, str],
    amount_cents: int,
    currency: str,
    intent: SignedIntent,
    order_id: str,
    call_id: str,
) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": call_id,
        "method": "tools/call",
        "params": {
            "name": TOOL,
            "arguments": {
                "merchant_id": merchant["id"],
                "merchant_name": merchant["name"],
                "merchant_website": merchant["website"],
                "amount_cents": amount_cents,
                "currency": currency,
                "intent_id": intent.mandate.intent_id,
                "vi_signed_intent": intent.to_dict(),
                "order_id": order_id,
            },
            "mcpContext": {
                "wallet_id": wallet_id,
                "permit_id": permit_id,
                "idempotency_key": idempotency_key,
            },
        },
    }


def _receipt_from_response(payload: dict[str, Any]) -> dict[str, Any]:
    if "result" in payload and isinstance(payload["result"], dict):
        receipt = payload["result"].get("receipt")
        if isinstance(receipt, dict):
            return receipt
    error = payload.get("error")
    if isinstance(error, dict):
        data = error.get("data")
        if isinstance(data, dict) and isinstance(data.get("receipt"), dict):
            return data["receipt"]
    raise AssertionError(f"response missing receipt: {payload}")


async def run(admin_key: str) -> dict[str, Any]:
    import httpx
    from amw import key_set_from_document, verify_bundle
    from app.db.database import close_db, init_db
    from app.main import app
    from app.schemas.billing import ServiceCategory
    from app.services.service_registry import get_service_registry

    signed_intent, _user_key = issue_intent(
        prompt_summary="Buy from merchant 192.0.2.10 at most 50.00 USD",
        allowed_merchants=[ALLOWED_MERCHANT],
        currency="USD",
        min_amount=100,
        max_amount=5000,
    )
    gate = CheckoutGate(
        trusted_holder_jwk=signed_intent.holder_jwk,
        expected_intent_id=signed_intent.mandate.intent_id,
    )

    await init_db()
    registry = get_service_registry()
    registry.register_local(
        service_id=TOOL,
        name="Demo VI checkout",
        description="Verify compact Verifiable Intent, then run a simulated checkout",
        category=ServiceCategory.AGENT_COMMS,
        func=gate.complete,
        credits_per_unit=1.0,
        require_permit=True,
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://sandbox"
        ) as client:
            admin_headers = {"X-API-Key": admin_key}
            run_id = secrets.token_hex(8)
            sponsor = await post(
                client,
                "/v1/billing/wallets/sponsor",
                {
                    "sponsor_name": run_id,
                    "email": f"{run_id}@example.com",
                    "initial_credits": 100,
                    "require_kyc": False,
                },
                admin_headers,
                201,
            )
            agent = await post(
                client,
                "/v1/billing/wallets/agent",
                {
                    "sponsor_wallet_id": sponsor["wallet_id"],
                    "agent_id": f"agent-{run_id}",
                    "budget_credits": 20,
                    "daily_limit": 20,
                },
                admin_headers,
                201,
            )
            wallet_id = agent["wallet_id"]
            key = await post(
                client,
                "/v1/api-keys",
                {
                    "wallet_id": wallet_id,
                    "key_name": f"key-{run_id}",
                    "expires_in_days": 1,
                },
                admin_headers,
                201,
            )
            agent_headers = {"X-API-Key": key["api_key"]}
            permit = await post(
                client,
                "/v1/permits",
                {
                    "issuer_wallet_id": wallet_id,
                    "subject_wallet_id": wallet_id,
                    "subject_key_id": key["key_id"],
                    "allowed_tools": [TOOL],
                    "scopes": [f"tool:{TOOL}:invoke", "billing:charge"],
                    "max_credits": 10,
                    "expires_at": (
                        datetime.now(UTC) + timedelta(minutes=10)
                    ).isoformat(),
                },
                {**admin_headers, "Idempotency-Key": "vi-demo-permit"},
                201,
            )
            permit_id = permit["permit_id"]

            allow_key = "vi-checkout-order-1001"
            allow_body = _checkout_body(
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key=allow_key,
                merchant=ALLOWED_MERCHANT,
                amount_cents=2999,
                currency="USD",
                intent=signed_intent,
                order_id="ORD-1001",
                call_id="allow",
            )
            allow_resp = await post(
                client, "/mcp/messages", allow_body, agent_headers, 200
            )
            if "error" in allow_resp:
                raise AssertionError(f"allowed checkout failed: {allow_resp}")
            allow_receipt = _receipt_from_response(allow_resp)
            if allow_receipt["outcome"] != "success":
                raise AssertionError(f"expected success, got {allow_receipt}")
            if len(gate.merchant_dispatches) != 1:
                raise AssertionError("allowed checkout did not dispatch once")

            retry_resp = await post(
                client, "/mcp/messages", allow_body, agent_headers, 200
            )
            retry_receipt = _receipt_from_response(retry_resp)
            if retry_receipt["receipt_id"] != allow_receipt["receipt_id"]:
                raise AssertionError("retry returned a different receipt")
            if len(gate.merchant_dispatches) != 1:
                raise AssertionError("retry dispatched the merchant again")

            over_body = _checkout_body(
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="vi-checkout-order-1002-over",
                merchant=ALLOWED_MERCHANT,
                amount_cents=7500,
                currency="USD",
                intent=signed_intent,
                order_id="ORD-1002",
                call_id="block-over",
            )
            over_resp = await post(
                client, "/mcp/messages", over_body, agent_headers, 200
            )
            if "error" not in over_resp:
                raise AssertionError("over limit checkout was not blocked")
            over_receipt = _receipt_from_response(over_resp)
            if over_receipt["outcome"] != "failed_refunded":
                raise AssertionError(f"unexpected over-limit outcome: {over_receipt}")
            if len(gate.merchant_dispatches) != 1:
                raise AssertionError("over limit call reached the merchant stub")

            wrong_body = _checkout_body(
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="vi-checkout-order-1003-wrong",
                merchant=OTHER_MERCHANT,
                amount_cents=1999,
                currency="USD",
                intent=signed_intent,
                order_id="ORD-1003",
                call_id="block-merchant",
            )
            wrong_resp = await post(
                client, "/mcp/messages", wrong_body, agent_headers, 200
            )
            if "error" not in wrong_resp:
                raise AssertionError("wrong merchant checkout was not blocked")
            wrong_receipt = _receipt_from_response(wrong_resp)
            if wrong_receipt["outcome"] != "failed_refunded":
                raise AssertionError(
                    f"unexpected wrong-merchant outcome: {wrong_receipt}"
                )
            if len(gate.merchant_dispatches) != 1:
                raise AssertionError("wrong merchant call reached the merchant stub")

            portable_response = await client.get(
                f"/v1/receipts/{allow_receipt['receipt_id']}/portable",
                headers=agent_headers,
            )
            if portable_response.status_code != 200:
                raise AssertionError("portable receipt request failed")
            keys_response = await client.get("/.well-known/trust-keys.json")
            if keys_response.status_code != 200:
                raise AssertionError("trust keys request failed")
            portable = portable_response.json()
            keys = keys_response.json()
            verification = verify_bundle(
                portable,
                key_set_from_document(keys),
                expected_issuer="http://sandbox",
            )
            if not verification.ok:
                raise AssertionError(verification.reason)

        return {
            "intent": signed_intent.to_dict(),
            "allow_receipt": allow_receipt,
            "retry_receipt": retry_receipt,
            "over_receipt": over_receipt,
            "wrong_receipt": wrong_receipt,
            "portable": portable,
            "keys": keys,
            "merchant_dispatch_count": len(gate.merchant_dispatches),
            "decisions": gate.decisions,
            "permit_id": permit_id,
            "request_key": allow_key,
        }
    finally:
        registry.unregister_local(TOOL)
        await close_db()


def _print_receipt(label: str, receipt: dict[str, Any], intent_id: str) -> None:
    print(f"{label}:")
    print(f"  receipt_id: {receipt['receipt_id']}")
    print(f"  intent_id: {intent_id}")
    print(f"  tool: {receipt['tool']}")
    print(f"  outcome: {receipt['outcome']}")
    print(f"  reason_code: {receipt.get('reason_code')}")
    print(f"  permit_id: {receipt['permit_id']}")
    print(f"  request_hash: {receipt['request_hash']}")
    print(f"  credits_charged: {receipt['credits_charged']}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="vi-demo-", dir=_state_parent()) as state:
        admin_key = configure_sandbox(Path(state) / "gateway.db")
        result = asyncio.run(run(admin_key))

    intent_id = result["intent"]["mandate"]["intent_id"]
    output_dir = _output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "intent.json").write_text(
        json.dumps(result["intent"], indent=2) + "\n"
    )
    (output_dir / "receipt-bundle.json").write_text(
        json.dumps(result["portable"], indent=2) + "\n"
    )
    (output_dir / "trust-keys.json").write_text(
        json.dumps(result["keys"], indent=2) + "\n"
    )
    (output_dir / "decisions.json").write_text(
        json.dumps(result["decisions"], indent=2) + "\n"
    )

    print("Verifiable Intent + Agent Middleware checkout demo")
    print("AMW status: Preview")
    print("Checkout: simulated local stub (no card data, no network payment calls)")
    print(
        f"User intent: {intent_id} allows merchant {ALLOWED_MERCHANT['id']} "
        "at most 5000 USD cents"
    )
    print()
    print("Cases:")
    print("  ALLOW  ORD-1001 amount=2999 cents merchant=192.0.2.10")
    print("  RETRY  same request key, merchant stub still dispatched once")
    print("  BLOCK  ORD-1002 amount=7500 cents (over intent max)")
    print("  BLOCK  ORD-1003 merchant=192.0.2.11 (not allowed)")
    print()
    _print_receipt("Allow receipt", result["allow_receipt"], intent_id)
    _print_receipt("Retry receipt", result["retry_receipt"], intent_id)
    _print_receipt("Over limit receipt", result["over_receipt"], intent_id)
    _print_receipt("Wrong merchant receipt", result["wrong_receipt"], intent_id)
    print()
    print(f"Merchant stub dispatches: {result['merchant_dispatch_count']}")
    print("Offline Ed25519 receipt verification: verified")
    print(f"Request key for allow/retry: {result['request_key']}")
    print(f"Artifacts: {output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
