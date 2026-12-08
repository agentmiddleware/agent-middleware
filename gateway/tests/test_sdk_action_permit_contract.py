"""SDK compatibility checks for server-issued action authority."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
import base64
import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import httpx
import pytest

from app.services.permits import PermitService
from app.services.signing_keys import canonical_json
from b2a_sdk.client import AgentMiddlewareClient
from b2a_sdk.edge_client import LocalPermitValidator, GovernedEdgeSession
from tests.test_action_invocation import action_runtime as action_runtime


def signed_permit(action):
    now = datetime.now(timezone.utc)
    fields = dict(
        action_contract_version=None,
        action_payload_hash=None,
        action_schema_id=None,
        action_schema_version=None,
        action_public_tool_id=None,
        action_upstream_binding_hash=None,
    )
    if action:
        fields.update(
            action_contract_version=1,
            action_payload_hash="a" * 64,
            action_schema_id="partner.write",
            action_schema_version="1",
            action_public_tool_id="partner.write",
            action_upstream_binding_hash="b" * 64,
        )
    model = SimpleNamespace(
        permit_id="qa-permit",
        issuer_wallet_id="qa-wallet",
        subject_wallet_id="qa-wallet",
        subject_key_id=None,
        scopes_json=json.dumps(["tool:partner.write:invoke", "billing:charge"]),
        allowed_tools_json=json.dumps(["partner.write"]),
        max_credits=Decimal("1"),
        expires_at=now + timedelta(hours=1),
        issued_at=now,
        nonce="qa-nonce",
        requires_human_approval=False,
        max_calls_per_tool_json="{}",
        aggregate_value_cap=None,
        forbidden_fields_json="[]",
        recipient_domain=None,
        allow_identical_repeats=False,
        repeat_window_seconds=None,
        key_id="qa-signer",
        **fields,
    )
    payload = PermitService._verification_payload(model)
    encoded = canonical_json(payload).encode("utf-8")
    private = Ed25519PrivateKey.generate()
    signature = private.sign(encoded)
    # Independent crypto confirms server-reconstructed bytes are signed correctly.
    private.public_key().verify(signature, encoded)
    permit = json.loads(canonical_json(PermitService._unsigned_payload(model)))
    permit.update(
        signature=base64.b64encode(signature).decode(),
        key_id="qa-signer",
        spent_credits="0",
        **fields,
    )
    keys = {"qa-signer": private.public_key().public_bytes_raw()}
    return permit, keys


@pytest.mark.parametrize("action", [False, True])
def test_sdk_accepts_server_signed_permits(action):
    permit, keys = signed_permit(action)
    assert LocalPermitValidator(permit, keys).verify_permit() is True


@pytest.mark.asyncio
async def test_governed_session_opens_server_signed_action_permit():
    permit, keys = signed_permit(True)
    doc = {
        "keys": [
            {
                "kid": "qa-signer",
                "alg": "Ed25519",
                "status": "active",
                "public_key_b64": base64.b64encode(keys["qa-signer"]).decode(),
            }
        ]
    }
    seen = []

    def handler(request):
        seen.append(request.url.path)
        assert request.url.path == "/v1/permits/qa-permit"
        return httpx.Response(200, json=permit)

    async with AgentMiddlewareClient(
        "synthetic-qa-only",
        base_url="http://test",
        transport=httpx.MockTransport(handler),
    ) as client:
        await GovernedEdgeSession.open(
            client,
            permit_id="qa-permit",
            wallet_id="qa-wallet",
            trust_keys_document=doc,
        )
    assert seen == ["/v1/permits/qa-permit"]


@pytest.mark.anyio
async def test_sdk_action_digest_matches_gateway(clean_database, action_runtime):
    """Cross-check normalization and refusals with a product-created wallet."""
    from copy import deepcopy
    from dataclasses import asdict, replace

    from amw import ActionToolBinding, action_payload_hash
    from app.services.action_permits import action_payload_hash as gateway_hash
    from tests.test_action_permits import BINDING

    wallet_id = action_runtime[1]["agent_wallet_id"]
    schema = {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "minItems": 1,
                "maxItems": 2,
                "items": {
                    "type": "object",
                    "properties": {
                        "value": {"type": "number", "minimum": 0, "maximum": 5},
                        "label": {
                            "type": "string",
                            "default": "caf\u00e9",
                            "enum": ["caf\u00e9", "\u96ea"],
                        },
                    },
                    "required": ["value"],
                },
            },
            "enabled": {"type": "boolean", "const": True, "default": True},
            "empty": {"type": "null", "default": None},
        },
        "required": ["items"],
    }
    server_binding = replace(BINDING, input_schema=schema)
    sdk_binding = ActionToolBinding(**asdict(server_binding))
    for arguments in (
        {"items": [{"value": 1}]},
        {"items": [{"value": 1.0, "label": "\u96ea"}]},
        {"items": [{"value": -0.0}, {"value": 5}], "empty": None},
    ):
        before = deepcopy(arguments)
        assert action_payload_hash(sdk_binding, wallet_id, arguments) == gateway_hash(
            server_binding, wallet_id, arguments
        )
        assert arguments == before

    for arguments, reason in (
        ({"items": []}, "action_argument_constraint"),
        ({"items": [{"value": 6}]}, "action_argument_constraint"),
        ({"items": [{"value": True}]}, "action_argument_type_mismatch"),
        ({"items": [{"value": "1"}]}, "action_argument_type_mismatch"),
        ({"items": [{"value": 1, "label": "other"}]}, "action_argument_enum"),
        ({"items": [{"value": 1}], "enabled": False}, "action_argument_const"),
        ({"items": [{"value": 1, "extra": None}]}, "action_argument_unknown_property"),
        ({"items": [{}]}, "action_argument_required"),
        ({"items": [{"value": float("nan")}]}, "action_arguments_must_be_strict_json"),
        ({"items": [{"value": Decimal("1")}]}, "action_arguments_must_be_strict_json"),
        ({1: None}, "action_arguments_must_be_strict_json"),
    ):
        for function, binding in (
            (action_payload_hash, sdk_binding),
            (gateway_hash, server_binding),
        ):
            with pytest.raises(ValueError, match=f"^{reason}$"):
                function(binding, wallet_id, arguments)

    unsupported = {**schema, "oneOf": []}
    for function, binding in (
        (action_payload_hash, replace(sdk_binding, input_schema=unsupported)),
        (gateway_hash, replace(server_binding, input_schema=unsupported)),
    ):
        with pytest.raises(ValueError, match="^unsupported_action_schema$"):
            function(binding, wallet_id, {"items": [{"value": 1}]})


@pytest.mark.anyio
async def test_sdk_issued_action_preflight_server_refusal_and_replay(
    clean_database, action_runtime
):
    """Product-issued authority binds the digest through invocation and receipt."""
    from dataclasses import asdict

    from amw import (
        ActionPermitRequest,
        ActionToolBinding,
        APIError,
        action_payload_hash,
    )
    from app.main import app
    from tests.test_action_permits import BINDING
    from tests.test_trust_helpers import BOOTSTRAP_HEADERS

    _, wallets, _, executor = action_runtime
    wallet_id = wallets["agent_wallet_id"]
    arguments = {"amount_minor": 1, "recipient": "alice"}
    binding = ActionToolBinding(**asdict(BINDING))
    async with AgentMiddlewareClient(
        BOOTSTRAP_HEADERS["X-API-Key"],
        base_url="http://test",
        transport=httpx.ASGITransport(app=app),
    ) as issuer:
        request = ActionPermitRequest(
            issuer_wallet_id=wallets["sponsor_wallet_id"],
            subject_wallet_id=wallet_id,
            subject_key_id=wallets["key_id"],
            tool_name=binding.public_tool_id,
            arguments=arguments,
            max_credits=Decimal("2"),
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        permit = await issuer.create_action_permit(
            request, idempotency_key="sdk-action-issue"
        )
        replayed_permit = await issuer.create_action_permit(
            request, idempotency_key="sdk-action-issue"
        )
        assert replayed_permit.permit_id == permit.permit_id

    digest = action_payload_hash(binding, wallet_id, arguments)
    assert permit.action_payload_hash == digest
    assert permit.action_contract_version == 1
    assert permit.action_schema_id == binding.schema_id
    assert permit.action_schema_version == binding.schema_version
    assert permit.action_public_tool_id == binding.public_tool_id
    assert permit.action_upstream_binding_hash == binding.upstream_binding_hash

    class CountingTransport(httpx.ASGITransport):
        requests = 0

        async def handle_async_request(self, request):
            self.requests += 1
            return await super().handle_async_request(request)

    transport = CountingTransport(app=app)
    async with AgentMiddlewareClient(
        wallets["agent_headers"]["X-API-Key"],
        base_url="http://test",
        transport=transport,
    ) as client:
        changed = {**arguments, "amount_minor": 2}
        with pytest.raises(ValueError, match="^action_payload_mismatch$"):
            await client.invoke_action(
                binding,
                changed,
                wallet_id=wallet_id,
                permit=permit,
                idempotency_key="sdk-action-call",
            )
        assert transport.requests == 0
        assert executor.dispatch_count == 0

        with pytest.raises(APIError, match="action_payload_mismatch"):
            await client.invoke_tool(
                binding.public_tool_id,
                changed,
                wallet_id=wallet_id,
                permit_id=permit.permit_id,
                idempotency_key="sdk-action-call",
            )
        assert transport.requests == 1
        assert executor.dispatch_count == 0

        original = await client.invoke_action(
            binding,
            arguments,
            wallet_id=wallet_id,
            permit=permit,
            idempotency_key="sdk-action-call",
        )
        assert original.receipt.outcome == "success"
        assert original.receipt.raw["action_payload_hash"] == digest
        assert executor.dispatch_count == 1

        with pytest.raises(APIError, match="action_payload_mismatch"):
            await client.invoke_tool(
                binding.public_tool_id,
                changed,
                wallet_id=wallet_id,
                permit_id=permit.permit_id,
                idempotency_key="sdk-action-call",
            )
        replay = await client.invoke_action(
            binding,
            {**arguments, "currency": "USD"},
            wallet_id=wallet_id,
            permit=permit,
            idempotency_key="sdk-action-call",
        )
        assert replay.receipt.receipt_id == original.receipt.receipt_id
        assert replay.receipt.raw == original.receipt.raw
        assert executor.dispatch_count == 1
        assert (await client.verify_receipt(original.receipt.receipt_id)).valid
