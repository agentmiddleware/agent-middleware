"""Pure action inputs and transport fault checks without product records."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import httpx
import pytest

from amw import (
    ActionPermitRequest,
    ActionToolBinding,
    AgentMiddlewareClient,
    APIError,
    AuthorizationError,
    SyncAgentMiddlewareClient,
    action_payload_hash,
)


def binding(schema: dict[str, Any]) -> ActionToolBinding:
    return ActionToolBinding(
        deployment_authority="http://192.0.2.1",
        public_tool_id="fixture.action",
        upstream_binding_hash=hashlib.sha256(b"binding input").hexdigest(),
        schema_id="fixture.action",
        schema_version="1",
        input_schema=schema,
    )


def test_hash_defaults_order_utf8_and_numeric_spelling() -> None:
    tool = binding(
        {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "options": {
                    "type": "object",
                    "default": {},
                    "properties": {"enabled": {"type": "boolean", "default": True}},
                },
                "amount": {"type": "number"},
            },
            "required": ["title", "amount"],
        }
    )
    arguments = {"title": "é", "amount": 1.0}
    original_arguments, original_schema = deepcopy(arguments), deepcopy(tool.input_schema)
    digest = action_payload_hash(tool, "subject input", arguments)
    explicit = {"options": {"enabled": True}, "amount": 1.0, "title": "é"}
    assert digest == action_payload_hash(tool, "subject input", explicit)
    assert digest != action_payload_hash(tool, "subject input", {**explicit, "amount": 1})
    expected_payload = {
        "action_contract_version": 1,
        "canonicalization": "amw-action-json-v1",
        "subject_wallet_id": "subject input",
        "public_tool_id": tool.public_tool_id,
        "upstream_binding_hash": tool.upstream_binding_hash,
        "schema_id": tool.schema_id,
        "schema_version": tool.schema_version,
        "arguments": explicit,
    }
    expected_bytes = json.dumps(
        expected_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()
    assert digest == hashlib.sha256(expected_bytes).hexdigest()
    assert arguments == original_arguments
    assert tool.input_schema == original_schema


def test_hash_binds_each_metadata_field_and_wallet() -> None:
    tool = binding({"type": "object"})
    digest = action_payload_hash(tool, "subject input", {})
    for field in ("public_tool_id", "upstream_binding_hash", "schema_id", "schema_version"):
        changed: dict[str, Any] = {field: "changed"}
        assert action_payload_hash(replace(tool, **changed), "subject input", {}) != digest
    assert action_payload_hash(tool, "changed subject input", {}) != digest
    # Authority is bound through the configured upstream digest, matching v1.
    assert (
        action_payload_hash(
            replace(tool, deployment_authority="http://192.0.2.2"), "subject input", {}
        )
        == digest
    )


@pytest.mark.parametrize(
    ("schema", "arguments", "error"),
    [
        ({"type": "object"}, {"unknown": 1}, "action_argument_unknown_property"),
        (
            {"type": "object", "properties": {"count": {"type": "integer"}}, "required": ["count"]},
            {},
            "action_argument_required",
        ),
        (
            {"type": "object", "properties": {"count": {"type": "integer"}}},
            {"count": True},
            "action_argument_type_mismatch",
        ),
        (
            {"type": "object", "properties": {"count": {"type": "integer", "minimum": 1}}},
            {"count": 0},
            "action_argument_constraint",
        ),
        (
            {"type": "object", "properties": {"count": {"type": "number", "enum": [1]}}},
            {"count": 1.0},
            "action_argument_enum",
        ),
        (
            {"type": "object", "properties": {"count": {"type": "number", "const": 1}}},
            {"count": 1.0},
            "action_argument_const",
        ),
        ({"type": "object", "additionalProperties": {}}, {}, "unsupported_action_schema"),
        ({"type": "object", "$ref": "input"}, {}, "unsupported_action_schema"),
        ({"type": "object", "required": ["missing"]}, {}, "invalid_action_schema"),
        (
            {"type": "object", "properties": {"title": {"type": "string", "maxLength": True}}},
            {},
            "invalid_action_schema",
        ),
        (
            {"type": "object", "properties": {"count": {"type": "integer", "default": True}}},
            {},
            "action_argument_type_mismatch",
        ),
    ],
)
def test_rejects_invalid_profile_and_arguments(
    schema: dict[str, Any], arguments: dict[str, Any], error: str
) -> None:
    with pytest.raises(ValueError, match=f"^{error}$"):
        action_payload_hash(binding(schema), "subject input", arguments)


@pytest.mark.parametrize(
    "invalid", [float("nan"), float("inf"), float("-inf"), Decimal("1"), (1,), {1: "value"}]
)
def test_rejects_non_json_values(invalid: Any) -> None:
    tool = binding({"type": "object", "additionalProperties": True})
    with pytest.raises(ValueError, match="^action_arguments_must_be_strict_json$"):
        action_payload_hash(tool, "subject input", {"nested": [invalid]})


def test_array_constraints_nested_defaults_and_additional_properties() -> None:
    tool = binding(
        {
            "type": "object",
            "additionalProperties": True,
            "properties": {
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 2,
                    "items": {
                        "type": "object",
                        "properties": {"value": {"type": "string", "default": "input"}},
                    },
                }
            },
        }
    )
    assert action_payload_hash(tool, "subject input", {"items": [{}], "extra": None}) == (
        action_payload_hash(tool, "subject input", {"items": [{"value": "input"}], "extra": None})
    )
    invalid_arrays: list[list[dict[str, Any]]] = [[], [{}, {}, {}]]
    for values in invalid_arrays:
        with pytest.raises(ValueError, match="^action_argument_constraint$"):
            action_payload_hash(tool, "subject input", {"items": values})


def request_input() -> ActionPermitRequest:
    return ActionPermitRequest(
        issuer_wallet_id="issuer input",
        subject_wallet_id="subject input",
        max_credits=Decimal("0.125"),
        expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
        tool_name="fixture.action",
        arguments={"target": "192.0.2.1"},
    )


def test_action_request_serializes_only_issuer_inputs() -> None:
    request = request_input()
    payload = request.to_payload()
    assert payload["max_credits"] == "0.125"
    assert payload["expires_at"] == "2030-01-01T00:00:00+00:00"
    assert "nonce" not in payload
    assert not any(name.startswith("action_") for name in payload)
    assert "scopes" not in payload
    assert "allowed_tools" not in payload
    request.nonce = "caller-chosen-input"
    assert request.to_payload()["nonce"] == request.nonce


@pytest.mark.asyncio
async def test_action_issuance_preserves_server_denial_and_exact_route() -> None:
    seen: list[httpx.Request] = []
    request = request_input()

    def handler(message: httpx.Request) -> httpx.Response:
        seen.append(message)
        assert message.url.path == "/v1/action-permits"
        assert message.headers["Idempotency-Key"] == "caller-issuance-key"
        assert json.loads(message.content) == request.to_payload()
        return httpx.Response(403, json={"detail": "fixture issuance denied"})

    async with AgentMiddlewareClient("", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AuthorizationError, match="fixture issuance denied"):
            await client.create_action_permit(request, idempotency_key="caller-issuance-key")
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_action_permit_helper_surfaces_unmounted_route_without_implying_issuance() -> None:
    """The helper posts the route; a missing mount must not look like a grant."""
    seen: list[httpx.Request] = []

    def handler(message: httpx.Request) -> httpx.Response:
        seen.append(message)
        assert message.url.path == "/v1/action-permits"
        return httpx.Response(404, json={"detail": "Not Found"})

    async with AgentMiddlewareClient("", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(APIError, match="Not Found") as exc_info:
            await client.create_action_permit(
                request_input(), idempotency_key="caller-issuance-key"
            )

    assert exc_info.value.status_code == 404
    assert len(seen) == 1
    assert "Permit(" not in repr(exc_info.value)


@pytest.mark.asyncio
async def test_action_issuance_rejects_invalid_key_before_transport() -> None:
    def handler(message: httpx.Request) -> httpx.Response:
        pytest.fail("invalid key reached transport")

    async with AgentMiddlewareClient("", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="idempotency_key must not be blank"):
            await client.create_action_permit(request_input(), idempotency_key=" ")


@pytest.mark.asyncio
async def test_action_issuance_rejects_malformed_response() -> None:
    async with AgentMiddlewareClient(
        "", transport=httpx.MockTransport(lambda _: httpx.Response(201, json={}))
    ) as client:
        with pytest.raises(APIError, match="invalid_permit_response"):
            await client.create_action_permit(
                request_input(), idempotency_key="caller-issuance-key"
            )


def test_sync_action_issuance_delegates_without_an_event_loop() -> None:
    def handler(message: httpx.Request) -> httpx.Response:
        assert message.url.path == "/v1/action-permits"
        assert json.loads(message.content) == request_input().to_payload()
        return httpx.Response(403, json={"detail": "fixture issuance denied"})

    with SyncAgentMiddlewareClient("", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AuthorizationError, match="fixture issuance denied"):
            client.create_action_permit(request_input(), idempotency_key="caller-issuance-key")
