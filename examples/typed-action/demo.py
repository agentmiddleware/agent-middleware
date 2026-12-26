"""Run the typed-action path against a temporary, in-process fixture gateway."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import sys
import tempfile
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
for source in (ROOT / "gateway", ROOT / "sdk" / "python" / "src"):
    sys.path.insert(0, str(source))

TOOL = "fixture.messages.append"
ORIGIN = "https://192.0.2.1"
SCHEMA = {
    "type": "object",
    "properties": {
        "recipient": {"type": "string"},
        "text": {"type": "string"},
    },
    "required": ["recipient", "text"],
    "additionalProperties": False,
}


def configure_fixture(database: Path) -> str:
    """Generate temporary authentication material before importing the gateway."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    signing_seed = Ed25519PrivateKey.generate().private_bytes_raw()
    admin_key = secrets.token_urlsafe(32)
    os.environ.update(
        {
            "DATABASE_URL": f"sqlite+aiosqlite:///{database}",
            "STATE_BACKEND": "memory",
            "REDIS_URL": "",
            "ENVIRONMENT": "local",
            "PUBLIC_URL": "http://192.0.2.1",
            "VALID_API_KEYS": admin_key,
            "API_KEY_HASH_PEPPER": secrets.token_urlsafe(32),
            "TRUST_MODE_ENABLED": "true",
            "ALLOW_LEGACY_UNPERMITTED_MCP": "false",
            "ENABLE_PROOF_SURFACES": "false",
            "ENABLE_DEMO_TENANT": "false",
            "MCP_UPSTREAM_ENABLED": "false",
            "TRUST_SIGNING_KEY_ID": secrets.token_hex(16),
            "TRUST_SIGNING_PRIVATE_KEY_B64": base64.b64encode(signing_seed).decode(),
            "STRIPE_SECRET_KEY": "",
            "RESEND_API_KEY": "",
            "SLACK_WEBHOOK_URL": "",
            "RATE_LIMIT_PER_MINUTE": "1000000",
        }
    )
    return admin_key


class FixtureOutbox:
    """Write only to a temporary local file; never send an outbound message."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.forwarded_keys: list[str] = []

    async def call_tool(
        self,
        arguments: dict[str, Any],
        *,
        invocation_id: str,
        idempotency_key: str,
        before_dispatch: Callable[[], Awaitable[None]],
        before_send: Callable[[], Awaitable[None]] | None = None,
    ) -> Any:
        from app.services.upstream_mcp import UpstreamMcpResult

        await before_dispatch()
        if before_send is not None:
            await before_send()
        self.forwarded_keys.append(idempotency_key)
        with self.path.open("a", encoding="utf-8") as outbox:
            outbox.write(json.dumps(arguments, sort_keys=True) + "\n")
        # The fixture tool derives its response from the bytes it actually wrote.
        payload = {
            "content": [
                {
                    "type": "text",
                    "text": hashlib.sha256(self.path.read_bytes()).hexdigest(),
                }
            ],
            "isError": False,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return UpstreamMcpResult(
            payload=payload,
            canonical_json=canonical,
            response_hash=hashlib.sha256(canonical.encode()).hexdigest(),
            size_bytes=len(canonical.encode()),
            is_error=False,
        )


async def run(admin_key: str, state: Path) -> dict[str, Any]:
    import httpx
    from amw import (
        ActionPermitRequest,
        ActionToolBinding,
        AgentMiddlewareClient,
        APIError,
        action_payload_hash,
    )
    from app.db.database import close_db, init_db
    from app.main import app
    from app.routers.permits import action_router
    from app.schemas.billing import ServiceCategory
    from app.services.action_permits import (
        ActionToolBinding as GatewayBinding,
    )
    from app.services.action_permits import (
        upstream_action_binding_hash,
    )
    from app.services.service_registry import get_service_registry

    binding = GatewayBinding(
        deployment_authority="typed-action-fixture",
        public_tool_id=TOOL,
        upstream_binding_hash=upstream_action_binding_hash(
            deployment_authority="typed-action-fixture",
            public_tool_id=TOOL,
            upstream_origin=ORIGIN,
            upstream_tool_name="append",
            schema_id=TOOL,
            schema_version="1",
            input_schema=SCHEMA,
        ),
        schema_id=TOOL,
        schema_version="1",
        input_schema=SCHEMA,
    )
    sdk_binding = ActionToolBinding(**vars(binding))
    outbox = FixtureOutbox(state / "outbox.jsonl")
    await init_db()
    registered = get_service_registry().register_upstream(
        service_id=TOOL,
        name=TOOL,
        description="Append supplied arguments to a temporary local outbox",
        category=ServiceCategory.AGENT_COMMS,
        executor=outbox,
        input_schema=SCHEMA,
        output_schema=None,
        credits_per_unit=1,
        upstream_tool_name="append",
        upstream_origin=ORIGIN,
        action_binding=binding,
    )

    # Only this fixture process mounts issuance. Normal gateway startup stays frozen.
    original_routes = list(app.router.routes)
    app.include_router(action_router)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://192.0.2.1"
        ) as setup:
            admin_headers = {"X-API-Key": admin_key}
            response = await setup.post(
                "/v1/billing/wallets/sponsor",
                headers=admin_headers,
                json={
                    "sponsor_name": secrets.token_hex(16),
                    "email": f"{secrets.token_hex(16)}@{secrets.token_hex(16)}",
                    "initial_credits": 1,
                    "require_kyc": False,
                },
            )
            response.raise_for_status()
            wallet = response.json()
            budget = Decimal(str(wallet["balance"]))
            wallet_id = wallet["wallet_id"]
            response = await setup.post(
                "/v1/api-keys",
                headers=admin_headers,
                json={"wallet_id": wallet_id},
            )
            response.raise_for_status()
            credentials = response.json()

        arguments = {"recipient": "192.0.2.1", "text": "typed action fixture"}
        async with AgentMiddlewareClient(
            admin_key,
            base_url="http://192.0.2.1",
            transport=httpx.ASGITransport(app=app),
        ) as issuer:
            permit = await issuer.create_action_permit(
                ActionPermitRequest(
                    issuer_wallet_id=wallet_id,
                    subject_wallet_id=wallet_id,
                    subject_key_id=credentials["key_id"],
                    max_credits=budget,
                    expires_at=datetime.now(UTC) + timedelta(minutes=5),
                    tool_name=TOOL,
                    arguments=arguments,
                ),
                idempotency_key="typed-action-issue",
            )
        digest = action_payload_hash(sdk_binding, wallet_id, arguments)
        assert permit.raw["action_payload_hash"] == digest

        async with AgentMiddlewareClient(
            credentials["api_key"],
            base_url="http://192.0.2.1",
            transport=httpx.ASGITransport(app=app),
        ) as client:
            changed = {**arguments, "text": "changed typed action fixture"}
            try:
                await client.invoke_action(
                    sdk_binding,
                    changed,
                    wallet_id=wallet_id,
                    permit=permit,
                    idempotency_key="typed-action-changed",
                )
            except ValueError as exc:
                assert str(exc) == "action_payload_mismatch"
            else:
                raise AssertionError("SDK accepted a changed payload")

            # Use the lower-level call to demonstrate the independent server check.
            try:
                await client.invoke_tool(
                    TOOL,
                    changed,
                    wallet_id=wallet_id,
                    permit_id=permit.permit_id,
                    idempotency_key="typed-action-changed",
                )
            except APIError as exc:
                assert exc.detail == "action_payload_mismatch"
            else:
                raise AssertionError("gateway accepted a changed payload")
            assert not outbox.path.exists()

            first = await client.invoke_action(
                sdk_binding,
                arguments,
                wallet_id=wallet_id,
                permit=permit,
                idempotency_key="typed-action-call",
            )
            replay = await client.invoke_action(
                sdk_binding,
                arguments,
                wallet_id=wallet_id,
                permit=permit,
                idempotency_key="typed-action-call",
            )
            assert first.receipt.receipt_id == replay.receipt.receipt_id
            assert first.receipt.raw == replay.receipt.raw
            assert first.receipt.raw["action_payload_hash"] == digest
            configured_cost = Decimal(str(registered["credits_per_unit"]))
            assert first.receipt.credits_charged == configured_cost
            assert first.receipt.outcome == "success"
            assert len(outbox.forwarded_keys) == 1
            assert json.loads(outbox.path.read_text()) == arguments
            return {
                "permit_id": permit.permit_id,
                "action_payload_hash": digest,
                "receipt_id": first.receipt.receipt_id,
                "retry_receipt_id": replay.receipt.receipt_id,
                "sdk_refusal": "action_payload_mismatch",
                "gateway_refusal": "action_payload_mismatch",
                "dispatch_count": len(outbox.forwarded_keys),
                "credits_charged": str(first.receipt.credits_charged),
                "configured_cost": str(configured_cost),
            }
    finally:
        app.router.routes[:] = original_routes
        app.openapi_schema = None
        await close_db()


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="amw-typed-action-") as directory:
        state = Path(directory)
        admin_key = configure_fixture(state / "gateway.db")
        result = await run(admin_key, state)
        print(
            "FIXTURE: in-process gateway, local outbox, no network or real money movement"
        )
        print(f"Receipt ID: {result['receipt_id']}")
        print(f"Retry receipt ID: {result['retry_receipt_id']}")
        print(f"SDK pre-flight: {result['sdk_refusal']}")
        print(f"Gateway call-time refusal: {result['gateway_refusal']}")
        print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
