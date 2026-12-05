"""Arguments are checked against the advertised ``inputSchema`` before the debit.

A wrong type or an unknown property used to reach the tool: the wallet was
debited, the tool raised, the debit was refunded, and the caller got HTTP 500
or ``tool_execution_failed`` with a ``failed_refunded`` receipt. The call is
now refused as a client error before any reservation or debit.

Every refusal counts tool effects, ledger entries, receipts, idempotency
records and the permit's spend: a status code alone cannot tell "refused"
from "charged and refunded".
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.models import IdempotencyRecordModel, PermitModel, ReceiptModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.service_registry import (
    extract_schema_from_callable,
    get_service_registry,
)
from app.services.tool_arguments import MAX_VIOLATIONS, argument_violations
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
TOOL = "argcheck.effect"
MESSAGE = "Invalid params: arguments do not match the tool inputSchema"
SECRET_VALUE = "value-that-must-not-travel"
SECRET_NAME = "name_that_must_not_travel"

WRONG_TYPE = pytest.param(
    {"text": 5},
    [{"path": "arguments.text", "keyword": "type"}],
    id="wrong-type",
)
UNKNOWN_PROPERTY = pytest.param(
    {"text": "one", SECRET_NAME: SECRET_VALUE},
    [{"path": "arguments", "keyword": "additionalProperties"}],
    id="unknown-property",
)
BAD_ARGUMENTS = [WRONG_TYPE, UNKNOWN_PROPERTY]


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def standard_mcp_enabled(monkeypatch):
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "false")
    get_settings.cache_clear()


class CountedTool:
    """A local governed tool whose every side effect is counted."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.effects: list[str] = []
        self._registry = get_service_registry()
        self._registry.register_local(
            service_id=name,
            name=name,
            description="Counted side effect for argument validation tests",
            category=ServiceCategory.AGENT_COMMS,
            func=self._effect,
            credits_per_unit=2.0,
            unit_name="call",
        )

    def _effect(self, text: str = "one") -> dict[str, str]:
        self.effects.append(text)
        return {"text": text}

    def close(self) -> None:
        self._registry.unregister_local(self.name)


@pytest.fixture
def counted_tool():
    tool = CountedTool(TOOL)
    try:
        yield tool
    finally:
        tool.close()


async def _snapshot(
    client: AsyncClient, provisioned: dict, tool: CountedTool
) -> dict[str, Any]:
    """Everything a refused call must leave untouched."""
    ledger = await client.get(
        f"/v1/billing/ledger/{provisioned['agent_wallet_id']}",
        headers=provisioned["agent_headers"],
    )
    assert ledger.status_code == 200, ledger.text
    async with get_session_factory()() as session:
        records = (
            await session.execute(
                select(func.count()).select_from(IdempotencyRecordModel)
            )
        ).scalar_one()
        receipts = (
            await session.execute(select(func.count()).select_from(ReceiptModel))
        ).scalar_one()
        spent = (
            await session.execute(select(func.sum(PermitModel.spent_credits)))
        ).scalar_one()
    return {
        "effects": len(tool.effects),
        "ledger_entries": len(ledger.json()["entries"]),
        "idempotency_records": int(records),
        "receipts": int(receipts),
        "permit_spent": Decimal(spent or 0),
    }


def _assert_no_caller_text(wire: str) -> None:
    assert SECRET_VALUE not in wire
    assert SECRET_NAME not in wire


def _messages_call(provisioned: dict, permit: dict, arguments: dict, key: str) -> dict:
    return {
        "json": {
            "jsonrpc": "2.0",
            "id": "argcheck-1",
            "method": "tools/call",
            "params": {
                "name": TOOL,
                "arguments": arguments,
                "mcpContext": {
                    "wallet_id": provisioned["agent_wallet_id"],
                    "permit_id": permit["permit_id"],
                    "idempotency_key": key,
                },
            },
        },
        "headers": provisioned["agent_headers"],
    }


def _invoke_call(provisioned: dict, permit: dict, arguments: dict, key: str) -> dict:
    return {
        "json": {
            "name": TOOL,
            "arguments": arguments,
            "mcp_context": {
                "wallet_id": provisioned["agent_wallet_id"],
                "permit_id": permit["permit_id"],
                "idempotency_key": key,
            },
        },
        "headers": provisioned["agent_headers"],
    }


def _standard_call(provisioned: dict, arguments: dict, key: str) -> dict:
    return {
        "json": {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": TOOL, "arguments": arguments},
        },
        "headers": {
            **provisioned["agent_headers"],
            **MCP_HEADERS,
            "Idempotency-Key": key,
        },
    }


async def _permit(client: AsyncClient, provisioned: dict) -> dict:
    return await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=TOOL,
        idem_key="argcheck-permit-1",
    )


@pytest.mark.anyio
@pytest.mark.parametrize(("arguments", "violations"), BAD_ARGUMENTS)
async def test_messages_route_refuses_before_any_debit(
    client, clean_database, counted_tool, arguments, violations
):
    provisioned = await provision_agent_wallet(client)
    permit = await _permit(client, provisioned)
    before = await _snapshot(client, provisioned, counted_tool)

    resp = await client.post(
        "/mcp/messages",
        **_messages_call(provisioned, permit, arguments, "argcheck-messages-1"),
    )

    assert resp.status_code == 200
    error = resp.json()["error"]
    assert error["code"] == -32602
    assert error["message"] == "Invalid params"
    assert error["data"]["error"] == "invalid_arguments"
    assert error["data"]["reason_code"] == "invalid_arguments"
    assert error["data"]["violations"] == violations
    assert "receipt" not in error["data"]
    _assert_no_caller_text(resp.text)
    assert await _snapshot(client, provisioned, counted_tool) == before


@pytest.mark.anyio
@pytest.mark.parametrize(("arguments", "violations"), BAD_ARGUMENTS)
async def test_invoke_route_refuses_before_any_debit(
    client, clean_database, counted_tool, arguments, violations
):
    provisioned = await provision_agent_wallet(client)
    permit = await _permit(client, provisioned)
    before = await _snapshot(client, provisioned, counted_tool)

    resp = await client.post(
        f"/mcp/tools/{TOOL}/invoke",
        **_invoke_call(provisioned, permit, arguments, "argcheck-invoke-1"),
    )

    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert detail["message"] == "invalid_arguments"
    assert detail["error"] == "invalid_arguments"
    assert detail["violations"] == violations
    assert "receipt" not in detail
    _assert_no_caller_text(resp.text)
    assert await _snapshot(client, provisioned, counted_tool) == before


@pytest.mark.anyio
@pytest.mark.parametrize(("arguments", "violations"), BAD_ARGUMENTS)
async def test_standard_route_refuses_before_any_debit(
    client, standard_mcp_enabled, clean_database, counted_tool, arguments, violations
):
    provisioned = await provision_agent_wallet(client)

    resp = await client.post(
        "/mcp", **_standard_call(provisioned, arguments, "argcheck-standard-1")
    )

    assert resp.status_code == 200
    error = resp.json()["error"]
    assert error["code"] == -32602
    assert error["message"] == MESSAGE
    assert error["data"]["error"] == "invalid_arguments"
    assert error["data"]["violations"] == violations
    assert "receipt" not in error["data"]
    _assert_no_caller_text(resp.text)
    # This route mints its own permit before the pipeline runs, so the
    # comparison is against zero: no effect, no debit, no receipt, no spend.
    after = await _snapshot(client, provisioned, counted_tool)
    assert after["effects"] == 0
    assert after["receipts"] == 0
    assert after["permit_spent"] == Decimal(0)
    ledger = await client.get(
        f"/v1/billing/ledger/{provisioned['agent_wallet_id']}",
        headers=provisioned["agent_headers"],
    )
    assert all(Decimal(str(e["amount"])) >= 0 for e in ledger.json()["entries"])


@pytest.mark.anyio
async def test_same_key_runs_after_the_arguments_are_corrected(
    client, clean_database, counted_tool
):
    """The refusal is not the key's stored answer, so the key is not burned."""
    provisioned = await provision_agent_wallet(client)
    permit = await _permit(client, provisioned)
    key = "argcheck-retry-1"

    refused = await client.post(
        "/mcp/messages", **_messages_call(provisioned, permit, {"text": 5}, key)
    )
    again = await client.post(
        "/mcp/messages", **_messages_call(provisioned, permit, {"text": 5}, key)
    )
    fixed = await client.post(
        "/mcp/messages", **_messages_call(provisioned, permit, {"text": "two"}, key)
    )

    assert refused.json()["error"]["code"] == -32602
    assert again.json()["error"]["code"] == -32602
    assert "error" not in fixed.json(), fixed.text
    assert counted_tool.effects == ["two"]


@pytest.mark.anyio
async def test_completed_call_still_replays_ahead_of_validation(
    client, clean_database, counted_tool
):
    """A stored result answers a same-key retry; validation does not run first."""
    provisioned = await provision_agent_wallet(client)
    permit = await _permit(client, provisioned)
    key = "argcheck-replay-1"

    first = await client.post(
        "/mcp/messages", **_messages_call(provisioned, permit, {"text": "one"}, key)
    )
    replay = await client.post(
        "/mcp/messages", **_messages_call(provisioned, permit, {"text": "one"}, key)
    )
    reused = await client.post(
        "/mcp/messages", **_messages_call(provisioned, permit, {"text": 5}, key)
    )

    assert "error" not in first.json(), first.text
    assert replay.json()["result"] == first.json()["result"]
    assert reused.json()["error"]["message"] == "idempotency_key_reused"
    assert counted_tool.effects == ["one"]


@pytest.mark.anyio
async def test_a_permit_for_another_tool_is_denied_ahead_of_validation(
    client, clean_database, counted_tool
):
    """Without authority for the tool the caller gets the permit denial, so
    the schema refusal cannot be used to probe a tool."""
    provisioned = await provision_agent_wallet(client)
    other = CountedTool("argcheck.other")
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name="argcheck.other",
            idem_key="argcheck-other-permit-1",
        )
        resp = await client.post(
            "/mcp/messages",
            **_messages_call(provisioned, permit, {"text": 5}, "argcheck-scope-1"),
        )
    finally:
        other.close()

    error = resp.json()["error"]
    assert error["code"] == -32003
    assert error["data"].get("error") != "invalid_arguments"
    assert counted_tool.effects == []


def test_violations_name_paths_and_keywords_only():
    schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "maxLength": 3},
            "inner": {
                "type": "object",
                "properties": {"count": {"type": "integer"}},
                "required": ["count"],
            },
            "items": {"type": "array", "items": {"type": "integer"}},
        },
        "required": ["text", "inner"],
        "additionalProperties": False,
    }

    assert argument_violations(schema, {"text": "ok", "inner": {"count": 1}}) == []
    assert argument_violations(schema, {"inner": {}}) == [
        {"path": "arguments.inner.count", "keyword": "required"},
        {"path": "arguments.text", "keyword": "required"},
    ]
    assert argument_violations(
        schema, {"text": SECRET_VALUE, "inner": {"count": 1}, "items": [1, "x"]}
    ) == [
        {"path": "arguments.items[1]", "keyword": "type"},
        {"path": "arguments.text", "keyword": "maxLength"},
    ]


@pytest.mark.parametrize(
    "key", [pytest.param(SECRET_NAME, id="identifier"), "key with spaces"]
)
@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(
            {"type": "object", "additionalProperties": {"type": "integer"}},
            id="additionalProperties",
        ),
        pytest.param(
            {"type": "object", "patternProperties": {"": {"type": "integer"}}},
            id="patternProperties",
        ),
    ],
)
def test_a_caller_supplied_key_never_appears_in_a_path(schema, key):
    """A key is caller text unless the schema declares it under ``properties``.

    Looking like an identifier does not make it schema text.
    """
    assert argument_violations(schema, {key: "x"}) == [
        {"path": "arguments", "keyword": "type"}
    ]


def test_a_path_stops_at_the_declared_parent_of_a_caller_supplied_key():
    schema = {
        "type": "object",
        "properties": {
            "count": {"type": "integer"},
            "meta": {
                "type": "object",
                "additionalProperties": {
                    "type": "object",
                    "properties": {"count": {"type": "integer"}},
                    "required": ["count"],
                },
            },
        },
    }

    # The declared open map is named; the caller's key under it is not.
    assert argument_violations(schema, {"meta": {SECRET_NAME: {"count": "x"}}}) == [
        {"path": "arguments.meta", "keyword": "type"}
    ]
    # A missing required name is not attached to a path that was cut short.
    assert argument_violations(schema, {"meta": {SECRET_NAME: {}}}) == [
        {"path": "arguments.meta", "keyword": "required"}
    ]
    # A caller key that equals a name declared elsewhere is still caller text
    # at this position.
    assert argument_violations(schema, {"meta": {"count": {"count": "x"}}}) == [
        {"path": "arguments.meta", "keyword": "type"}
    ]


def test_a_property_name_refused_by_the_schema_never_appears_in_a_path():
    schema = {
        "type": "object",
        "propertyNames": {"maxLength": 3},
        "unevaluatedProperties": False,
    }

    violations = argument_violations(schema, {SECRET_NAME: 1})

    assert violations == [
        {"path": "arguments", "keyword": "maxLength"},
        {"path": "arguments", "keyword": "unevaluatedProperties"},
    ]


def test_violations_are_capped():
    schema = {
        "type": "object",
        "properties": {f"p{i}": {"type": "string"} for i in range(40)},
    }

    violations = argument_violations(schema, {f"p{i}": i for i in range(40)})

    assert len(violations) == MAX_VIOLATIONS


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param({"$ref": "https://192.0.2.1/schema.json"}, id="remote-reference"),
        pytest.param({"type": "not-a-type"}, id="invalid-schema"),
        pytest.param({"type": "object", "properties": {"a": {1, 2}}}, id="not-json"),
    ],
)
def test_an_unusable_schema_is_not_the_callers_fault(schema):
    """The check is skipped; it never raises and never blames the caller."""
    assert argument_violations(schema, {"a": 1}) == []


def test_arguments_are_not_changed():
    schema = {
        "type": "object",
        "properties": {"text": {"type": "string", "default": "filled"}},
    }
    arguments: dict[str, Any] = {}

    assert argument_violations(schema, arguments) == []
    assert arguments == {}


def test_a_kwargs_handler_gets_an_open_schema():
    def closed(text: str = "one") -> dict:
        return {"text": text}

    def open_(text: str = "one", **kwargs) -> dict:
        return {"text": text}

    assert extract_schema_from_callable(closed)[0]["additionalProperties"] is False
    assert extract_schema_from_callable(open_)[0]["additionalProperties"] is True


def test_an_annotated_kwargs_parameter_is_not_a_property():
    """``**kwargs: Any`` used to be advertised as a required ``kwargs`` property."""

    def annotated(text: str = "one", **kwargs: Any) -> dict:
        return {"text": text}

    def only_kwargs(**kwargs: Any) -> dict:
        return {}

    schema = extract_schema_from_callable(annotated)[0]
    assert schema["properties"] == {"text": {"type": "string"}}
    assert schema["required"] == []
    assert schema["additionalProperties"] is True
    assert extract_schema_from_callable(only_kwargs)[0] is None
