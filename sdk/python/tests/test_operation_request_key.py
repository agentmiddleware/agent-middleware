"""The caller can recover its request key without re-hashing tool arguments."""

import hashlib
import json
import subprocess
import sys
import textwrap

import httpx
import pytest

from amw import AgentMiddlewareClient, IdempotencyConflictError, TransportError, request_key


def test_operation_key_is_versioned_and_unambiguous() -> None:
    identity = {
        "principal": "a:b",
        "provider_target": "c",
        "business_operation_id": "op.1:part_2-3",
    }
    key = request_key.for_operation(**identity)
    # Pin the derivation independently of the SDK serializer.
    encoded = b'["amw-operation-key-v1","a:b","c","op.1:part_2-3"]'
    assert key == "amwop1_" + hashlib.sha256(encoded).hexdigest()
    assert request_key.for_operation(**json.loads(json.dumps(identity))) == key
    for field in identity:
        assert request_key.for_operation(**{**identity, field: "changed"}) != key
    assert (
        request_key.for_operation(**{**identity, "principal": "a", "provider_target": "b:c"}) != key
    )
    assert request_key.for_operation(**{**identity, "business_operation_id": "a" * 128}) != key


@pytest.mark.parametrize("field", ["principal", "provider_target", "business_operation_id"])
@pytest.mark.parametrize("value", [None, True, 42, "", " ", " padded", "padded ", "a\nb", "a\x00b"])
def test_reject_ambiguous_identity(field: str, value: object) -> None:
    fields = {"principal": "owner", "provider_target": "target", "business_operation_id": "op"}
    # Recovered JSON may contain values that violate the SDK type contract.
    recovered = json.loads(json.dumps({**fields, field: value}))
    with pytest.raises(ValueError, match=field):
        request_key.for_operation(**recovered)


@pytest.mark.parametrize("operation", ["-start", "a" * 129, "with spaces", "a/b", "ñ"])
def test_reject_invalid_permit_operation_id(operation: str) -> None:
    with pytest.raises(ValueError, match="business_operation_id"):
        request_key.for_operation(
            principal="owner", provider_target="target", business_operation_id=operation
        )


def test_operation_key_survives_process_restart() -> None:
    """A fresh interpreter recomputes the same key from durable identity fields."""
    identity = {
        "principal": "wallet:owner",
        "provider_target": "stripe:test-refund",
        "business_operation_id": "op.restart-1",
    }
    expected = request_key.for_operation(**identity)
    script = textwrap.dedent(
        f"""
        from amw import request_key
        print(
            request_key.for_operation(
                principal={identity["principal"]!r},
                provider_target={identity["provider_target"]!r},
                business_operation_id={identity["business_operation_id"]!r},
            ),
            end="",
        )
        """
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


@pytest.mark.asyncio
async def test_new_client_keeps_identity_even_when_arguments_drift() -> None:
    identity = {"principal": "owner", "provider_target": "target", "business_operation_id": "op"}
    sent = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        key = request.headers["idempotency-key"]
        assert body["id"] == body["params"]["mcpContext"]["idempotency_key"] == key
        assert "X-AMW-Intent" not in request.headers
        sent.append((key, body["params"]["arguments"]))
        if len(sent) == 1:
            raise httpx.ReadTimeout("lost response")
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": key,
                "error": {"code": -32603, "message": "idempotency_key_reused"},
            },
        )

    for amount, exception, message in (
        (1, TransportError, "lost response"),
        (2, IdempotencyConflictError, "idempotency_key_reused"),
    ):
        async with AgentMiddlewareClient(
            api_key="test-key", base_url="http://test", transport=httpx.MockTransport(handler)
        ) as client:
            with pytest.raises(exception, match=message):
                await client.invoke_tool(
                    "partner.refund",
                    {"amount": amount},
                    wallet_id="wallet",
                    permit_id="permit",
                    idempotency_key=request_key.for_operation(**identity),
                )
    assert len(sent) == 2
    assert sent[0][0] == sent[1][0]
    assert sent[0][1] != sent[1][1]
