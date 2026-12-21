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

import re
from decimal import Decimal
from datetime import datetime
from typing import Any, Literal, Optional, Union

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.models import IdempotencyRecordModel, PermitModel, ReceiptModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.service_registry import (
    _annotation_to_json_schema,
    extract_schema_from_callable,
    get_service_registry,
)
from app.services.tool_arguments import (
    MAX_ARGUMENT_DEPTH,
    MAX_COSTLY_NODES,
    MAX_COSTLY_STRING,
    MAX_VIOLATIONS,
    argument_violations,
)
from tests.test_mcp_upstream_governed import FakeUpstreamExecutor, _register_upstream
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


@pytest.mark.anyio
async def test_wallet_policy_bundle_is_evaluated_after_the_argument_check(
    client, clean_database, counted_tool
):
    """The wallet policy bundle (allowed tools, cost and daily limits) runs
    after the argument check. A wallet whose bundle excludes the tool still
    reads ``invalid_arguments`` for a bad call, and the same wallet gets its
    policy denial once the arguments are corrected. The advertised schema is
    public in the tool list, so the order leaks nothing."""
    provisioned = await provision_agent_wallet(client)
    permit = await _permit(client, provisioned)
    created = await client.post(
        "/v1/policies",
        json={
            "wallet_id": provisioned["agent_wallet_id"],
            "name": "Excludes the tool",
            "allowed_tools": ["argcheck.other"],
        },
        headers={"X-API-Key": "test-key"},
    )
    assert created.status_code == 201, created.text

    bad = await client.post(
        "/mcp/messages",
        **_messages_call(provisioned, permit, {"text": 5}, "argcheck-policy-1"),
    )
    assert bad.json()["error"]["code"] == -32602
    assert bad.json()["error"]["data"]["error"] == "invalid_arguments"

    good = await client.post(
        "/mcp/messages",
        **_messages_call(provisioned, permit, {"text": "ok"}, "argcheck-policy-2"),
    )
    assert good.json()["error"]["code"] == -32003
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
    "schema",
    [
        pytest.param(
            {"type": "object", "additionalProperties": {"type": "integer"}},
            id="additional-properties-map",
        ),
    ],
)
@pytest.mark.parametrize(
    "key", [SECRET_NAME, "key with spaces"], ids=["identifier-shaped", "spaced"]
)
def test_a_caller_supplied_key_never_appears_in_a_path(schema, key):
    """A key under an open map is caller text, however plain it looks."""
    violations = argument_violations(schema, {key: "x"})

    assert violations == [{"path": "arguments", "keyword": "type"}]
    assert key not in str(violations)


def test_a_caller_supplied_key_is_dropped_below_a_declared_property():
    schema = {
        "type": "object",
        "properties": {
            "labels": {"type": "object", "additionalProperties": {"type": "string"}}
        },
    }

    assert argument_violations(schema, {"labels": {SECRET_NAME: 5}}) == [
        {"path": "arguments.labels", "keyword": "type"}
    ]


def test_paths_follow_local_references():
    schema = {
        "type": "object",
        "properties": {"inner": {"$ref": "#/$defs/Inner"}},
        "$defs": {
            "Inner": {
                "type": "object",
                "properties": {"count": {"type": "integer"}},
                "required": ["count"],
            }
        },
    }

    assert argument_violations(schema, {"inner": {"count": "x"}}) == [
        {"path": "arguments.inner.count", "keyword": "type"}
    ]
    assert argument_violations(schema, {"inner": {}}) == [
        {"path": "arguments.inner.count", "keyword": "required"}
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


def test_an_unannotated_parameter_is_a_closed_unconstrained_property():
    """An unannotated parameter is declared with an unconstrained schema
    and the object stays closed, so an unknown property is refused."""

    def mixed(text: str = "one", extra=None) -> dict:
        return {"text": text}

    schema = extract_schema_from_callable(mixed)[0]

    assert schema["properties"] == {"text": {"type": "string"}, "extra": {}}
    assert schema["additionalProperties"] is False
    assert argument_violations(schema, {"text": "one", "extra": 5}) == []
    assert argument_violations(schema, {"text": "one", "bogus": 1}) == [
        {"path": "arguments", "keyword": "additionalProperties"}
    ]

    # A parameter without a default is required whether or not it is
    # annotated.
    def needs_unannotated(text: str, extra) -> dict:
        return {"text": text}

    required_schema = extract_schema_from_callable(needs_unannotated)[0]
    assert required_schema["properties"] == {
        "text": {"type": "string"},
        "extra": {},
    }
    assert required_schema["required"] == ["text", "extra"]
    assert argument_violations(required_schema, {"text": "one"}) == [
        {"path": "arguments.extra", "keyword": "required"}
    ]


def test_a_boolean_false_subschema_reports_a_defined_keyword():
    """A boolean ``False`` subschema has no JSON Schema keyword; the
    violation must name the defined false-schema keyword, never ``None``."""

    schema = {"type": "object", "properties": {"a": False}}

    assert argument_violations(schema, {"a": 1}) == [
        {"path": "arguments", "keyword": "falseSchema"}
    ]
    assert argument_violations(schema, {}) == []

    nested = {
        "type": "object",
        "properties": {
            "inner": {
                "type": "object",
                "properties": {"b": False},
            }
        },
    }
    assert argument_violations(nested, {"inner": {"b": 1}}) == [
        {"path": "arguments.inner", "keyword": "falseSchema"}
    ]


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


DOGFOOD_TOOL = "partner.notes.write"


@pytest.fixture
def dogfood_tool(tmp_path, monkeypatch):
    """The real dogfood note tool, writing to a scratch file."""
    from app.services import dogfood_tool as dogfood

    monkeypatch.setattr(dogfood, "DOGFOOD_NOTES_PATH", tmp_path / "notes.jsonl")
    monkeypatch.setattr(dogfood, "_note_count", None)
    monkeypatch.setenv("ENABLE_DOGFOOD_TOOL", "true")
    get_settings.cache_clear()
    dogfood.sync_dogfood_tool_registration()
    try:
        yield dogfood
    finally:
        monkeypatch.setenv("ENABLE_DOGFOOD_TOOL", "false")
        get_settings.cache_clear()
        dogfood.sync_dogfood_tool_registration()


async def _money_state(client: AsyncClient, provisioned: dict) -> dict[str, Any]:
    ledger = await client.get(
        f"/v1/billing/ledger/{provisioned['agent_wallet_id']}",
        headers=provisioned["agent_headers"],
    )
    assert ledger.status_code == 200, ledger.text
    async with get_session_factory()() as session:
        receipts = (
            await session.execute(select(func.count()).select_from(ReceiptModel))
        ).scalar_one()
        records = (
            await session.execute(
                select(func.count()).select_from(IdempotencyRecordModel)
            )
        ).scalar_one()
    return {
        "ledger_entries": len(ledger.json()["entries"]),
        "receipts": int(receipts),
        "idempotency_records": int(records),
    }


@pytest.mark.anyio
@pytest.mark.parametrize("route", ["messages", "invoke"])
async def test_an_oversized_dogfood_note_is_refused_before_any_debit(
    client, clean_database, dogfood_tool, route
):
    """Issue #348 step 4: the note tool's length limit is in its schema, so an
    oversized note is a client error and not a charged tool failure."""
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=DOGFOOD_TOOL,
        idem_key="argcheck-dogfood-permit-1",
    )
    oversized = "A" * (dogfood_tool.DOGFOOD_MAX_TEXT_CHARS + 1)
    context = {
        "wallet_id": provisioned["agent_wallet_id"],
        "permit_id": permit["permit_id"],
        "idempotency_key": "argcheck-dogfood-1",
    }
    before = await _money_state(client, provisioned)

    if route == "messages":
        resp = await client.post(
            "/mcp/messages",
            json={
                "jsonrpc": "2.0",
                "id": "argcheck-dogfood",
                "method": "tools/call",
                "params": {
                    "name": DOGFOOD_TOOL,
                    "arguments": {"text": oversized},
                    "mcpContext": context,
                },
            },
            headers=provisioned["agent_headers"],
        )
        assert resp.status_code == 200
        error = resp.json()["error"]
        assert error["code"] == -32602
        data = error["data"]
    else:
        resp = await client.post(
            f"/mcp/tools/{DOGFOOD_TOOL}/invoke",
            json={
                "name": DOGFOOD_TOOL,
                "arguments": {"text": oversized},
                "mcp_context": context,
            },
            headers=provisioned["agent_headers"],
        )
        assert resp.status_code == 400
        data = resp.json()["detail"]

    assert data["error"] == "invalid_arguments"
    assert data["violations"] == [{"path": "arguments.text", "keyword": "maxLength"}]
    assert "receipt" not in data
    assert oversized not in resp.text
    assert await _money_state(client, provisioned) == before
    assert not dogfood_tool.DOGFOOD_NOTES_PATH.exists()


@pytest.mark.anyio
async def test_a_note_at_the_limit_is_written(client, clean_database, dogfood_tool):
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=DOGFOOD_TOOL,
        idem_key="argcheck-dogfood-permit-2",
    )

    resp = await client.post(
        "/mcp/messages",
        json={
            "jsonrpc": "2.0",
            "id": "argcheck-dogfood-ok",
            "method": "tools/call",
            "params": {
                "name": DOGFOOD_TOOL,
                "arguments": {"text": "A" * dogfood_tool.DOGFOOD_MAX_TEXT_CHARS},
                "mcpContext": {
                    "wallet_id": provisioned["agent_wallet_id"],
                    "permit_id": permit["permit_id"],
                    "idempotency_key": "argcheck-dogfood-2",
                },
            },
        },
        headers=provisioned["agent_headers"],
    )

    assert "error" not in resp.json(), resp.text
    assert dogfood_tool.DOGFOOD_NOTES_PATH.exists()


def test_a_union_with_an_unrepresentable_member_is_unconstrained():
    """A Literal, a datetime or an Enum has no schema here. Dropping it would
    narrow the union to its other members and refuse values it accepts."""

    def handler(
        mode: Optional[Literal["x", "y"]] = None,
        when: Optional[datetime] = None,
        either: Union[Literal["q"], int] = 1,
    ) -> dict:
        return {}

    assert _annotation_to_json_schema(Optional[Literal["x", "y"]]) is None
    schema = extract_schema_from_callable(handler)[0]

    assert schema["properties"]["mode"] == {}
    assert schema["properties"]["when"] == {}
    assert schema["properties"]["either"] == {}
    assert argument_violations(schema, {"mode": "x", "either": "q"}) == []


def test_an_implicit_optional_parameter_accepts_null():
    def handler(e=None, g: str | None = None, h=None, i: int = 3) -> dict:
        return {}

    # Simulate a third-party tool with a non-nullable annotation and a None default.
    handler.__annotations__["e"] = str

    schema = extract_schema_from_callable(handler)[0]

    assert argument_violations(schema, {"e": None, "g": None, "h": None}) == []
    assert argument_violations(schema, {"e": "text"}) == []
    assert argument_violations(schema, {"e": 5}) == [
        {"path": "arguments.e", "keyword": "anyOf"}
    ]
    # A parameter with a non-None default is not widened.
    assert argument_violations(schema, {"i": None}) == [
        {"path": "arguments.i", "keyword": "type"}
    ]


def _nest(depth: int, leaf: Any) -> dict[str, Any]:
    value: Any = leaf
    for _ in range(depth):
        value = {"n": value}
    return value


RECURSIVE = {
    "$defs": {
        "N": {
            "type": "object",
            "properties": {"n": {"$ref": "#/$defs/N"}, "v": {"type": "string"}},
        }
    },
    "$ref": "#/$defs/N",
}


def test_deeply_nested_arguments_are_refused_not_skipped():
    """Deep nesting used to raise RecursionError inside the validator, which
    the blanket handler turned into "no violations", so the call went on to
    the debit."""
    deep = _nest(900, {"v": 5})

    assert argument_violations(RECURSIVE, deep) == [
        {"path": "arguments", "keyword": "maxDepth"}
    ]
    assert argument_violations(RECURSIVE, _nest(MAX_ARGUMENT_DEPTH + 1, {})) == [
        {"path": "arguments", "keyword": "maxDepth"}
    ]


def test_arguments_within_the_depth_limit_are_validated():
    shallow = _nest(20, {"v": 5})

    violations = argument_violations(RECURSIVE, shallow)

    assert violations == [{"path": "arguments" + ".n" * 20 + ".v", "keyword": "type"}]


def test_a_costly_schema_bounds_the_size_of_the_input():
    unique = {
        "type": "object",
        "properties": {"xs": {"type": "array", "uniqueItems": True}},
    }

    many = {"xs": [{"a": i} for i in range(MAX_COSTLY_NODES + 1)]}

    long_text = {"xs": ["a" * (MAX_COSTLY_STRING + 1)]}

    assert argument_violations(unique, many) == [
        {"path": "arguments", "keyword": "maxSize"}
    ]
    assert argument_violations(unique, long_text) == [
        {"path": "arguments", "keyword": "maxSize"}
    ]
    assert argument_violations(unique, {"xs": [{"a": i} for i in range(100)]}) == []


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(
            {
                "type": "object",
                "properties": {"t": {"type": "string", "pattern": "^(a+)+$"}},
            },
            id="pattern",
        ),
        pytest.param(
            {
                "type": "object",
                "patternProperties": {"^(a+)+$": {"type": "integer"}},
            },
            id="pattern-properties",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {
                    "t": {"not": {"pattern": "^x"}},
                    "n": {"type": "integer"},
                },
            },
            id="pattern-under-not",
        ),
    ],
)
def test_a_schema_with_a_regular_expression_is_not_run(schema):
    """A backtracking pattern can hold the gateway for seconds on a short
    input and cannot be interrupted, so such a schema is not evaluated. The
    input that would make it slow, and a type error beside it, both pass the
    gateway; the tool validates its own input."""
    slow = {"t": "a" * 40 + "!", "n": "not an integer", "a" * 40 + "!": "x"}

    assert argument_violations(schema, slow) == []


def test_regular_expression_keys_in_data_do_not_disable_the_check():
    """Examples and extension keywords hold data. A key spelled ``pattern``
    there is never run, so the check still reports a real violation."""
    schema = {
        "type": "object",
        "properties": {"n": {"type": "integer", "example": {"pattern": "x"}}},
        "examples": [{"patternProperties": 1}],
        "x-meta": {"pattern": "^(a+)+$"},
        "default": {"pattern": "x"},
    }

    assert argument_violations(schema, {"n": "five"}) == [
        {"path": "arguments.n", "keyword": "type"}
    ]
    assert argument_violations(schema, {"n": 5, "t": "x" * 900_000}) == []


def test_unique_items_true_anywhere_applies_the_size_limit():
    """The size limit looks at every position, so it can only over-apply."""
    schema = {"type": "object", "x-meta": {"uniqueItems": True}}

    assert argument_violations(schema, {"t": "x" * (MAX_COSTLY_STRING + 1)}) == [
        {"path": "arguments", "keyword": "maxSize"}
    ]


def test_unique_items_false_does_not_limit_the_input():
    schema = {
        "type": "object",
        "properties": {"xs": {"type": "array", "uniqueItems": False}},
    }

    assert argument_violations(schema, {"xs": list(range(MAX_COSTLY_NODES * 2))}) == []


_HOSTILE_PATTERNS = {"^(a+)+$", "^x"}


class _RegexSpy:
    """Stands in for ``re`` inside jsonschema.

    jsonschema runs a few regular expressions of its own on the metaschema,
    which are fixed and linear, so those pass through. A pattern that comes
    from the schema under test is recorded and not run, so a failure shows up
    as a recorded call and not as a hang. It does not raise, because a raise
    inside schema checking would be read as an invalid schema and skipped.
    """

    def __init__(self):
        self.hostile: list[str] = []

    def __getattr__(self, name):
        real = getattr(re, name)
        if not callable(real) or isinstance(real, type):
            return real

        def call(pattern, *args, **kwargs):
            if pattern in _HOSTILE_PATTERNS:
                self.hostile.append(pattern)
                return None
            return real(pattern, *args, **kwargs)

        return call


@pytest.fixture
def no_regex(monkeypatch):
    """Record any schema pattern that jsonschema would run."""
    from jsonschema import _format, _keywords, _utils

    spy = _RegexSpy()
    monkeypatch.setattr(_keywords, "re", spy)
    monkeypatch.setattr(_utils, "re", spy)
    # The ``regex`` format compiles patterns while a schema is checked.
    monkeypatch.setattr(_format, "re", spy)
    return spy


HOSTILE = "a" * 40 + "!"
CATASTROPHIC = "^(a+)+$"


@pytest.mark.parametrize(
    ("schema", "arguments"),
    [
        pytest.param(
            {"type": "object", "properties": {"t": {"pattern": CATASTROPHIC}}},
            {"t": HOSTILE},
            id="pattern",
        ),
        pytest.param(
            {
                "type": "object",
                "patternProperties": {CATASTROPHIC: {"type": "integer"}},
            },
            {HOSTILE: 1},
            id="pattern-properties",
        ),
        pytest.param(
            {
                "type": "object",
                "patternProperties": {CATASTROPHIC: {"type": "integer"}},
                "additionalProperties": False,
            },
            {HOSTILE: 1},
            id="additional-properties-beside-pattern-properties",
        ),
        pytest.param(
            {
                "type": "object",
                "allOf": [{"patternProperties": {CATASTROPHIC: {"type": "integer"}}}],
                "unevaluatedProperties": False,
            },
            {HOSTILE: 1},
            id="unevaluated-properties-reaching-pattern-properties",
        ),
        pytest.param(
            {"type": "object", "propertyNames": {"pattern": CATASTROPHIC}},
            {HOSTILE: 1},
            id="property-names",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {"t": {"$ref": "#/$defs/bad"}},
                "$defs": {"bad": {"pattern": CATASTROPHIC}},
            },
            {"t": HOSTILE},
            id="ref-to-a-definition",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {"t": {"$ref": "#/x-defs/bad"}},
                "x-defs": {"bad": {"pattern": CATASTROPHIC}},
            },
            {"t": HOSTILE},
            id="ref-into-an-extension-keyword",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {"t": {"$ref": "#/example"}},
                "example": {"pattern": CATASTROPHIC},
            },
            {"t": HOSTILE},
            id="ref-into-example",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {"t": {"$ref": "#/x-defs/a%2Fb"}},
                # The validator decodes the fragment and then splits it, so it
                # reads x-defs, a, b. A resolver that splits first would take
                # the key "a/b", which has no pattern.
                "x-defs": {
                    "a/b": {"type": "string"},
                    "a": {"b": {"pattern": CATASTROPHIC}},
                },
            },
            {"t": HOSTILE},
            id="ref-with-a-percent-encoded-slash",
        ),
        pytest.param(
            {
                "type": "object",
                # The root has a harmless x-defs/p. The reference below sits in
                # a nested resource, so it resolves against that resource's own
                # x-defs/p, which holds the pattern.
                "x-defs": {"p": {"type": "string"}},
                "properties": {
                    "t": {
                        "$id": "https://example.com/sub",
                        "x-defs": {"p": {"pattern": CATASTROPHIC}},
                        "$ref": "#/x-defs/p",
                    }
                },
            },
            {"t": HOSTILE},
            id="ref-resolved-against-a-nested-id",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {"t": {"$ref": "#bad"}},
                "x-defs": {"bad": {"$anchor": "bad", "pattern": CATASTROPHIC}},
            },
            {"t": HOSTILE},
            id="ref-to-an-anchor",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {"t": {"$dynamicRef": "#bad"}},
                "x-defs": {"bad": {"$dynamicAnchor": "bad", "pattern": CATASTROPHIC}},
            },
            {"t": HOSTILE},
            id="dynamic-ref",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {
                    "t": {"anyOf": [{"type": "integer"}, {"pattern": CATASTROPHIC}]},
                    "m": {"type": "array", "items": {"pattern": CATASTROPHIC}},
                },
            },
            {"t": HOSTILE, "m": [HOSTILE]},
            id="below-an-applicator",
        ),
        pytest.param(
            {"type": "object", "properties": {"t": {"not": {"pattern": "^x"}}}},
            {"t": HOSTILE},
            id="under-not",
        ),
    ],
)
def test_no_regular_expression_from_a_schema_is_ever_run(no_regex, schema, arguments):
    """The guarantee, stated at the point of execution: whatever way a schema
    reaches a regular expression, none is run, however it is reached. A
    reference cannot hide one because nothing here predicts what the validator
    will reach; the keywords that would run one raise instead."""
    assert argument_violations(schema, arguments) == []
    assert no_regex.hostile == []


def test_a_violation_found_before_a_regular_expression_is_still_reported(no_regex):
    """Validation stops where it would run a regular expression, and what it
    already found is real, so it is reported and not discarded."""
    schema = {
        "type": "object",
        "properties": {
            "n": {"type": "integer"},
            "t": {"type": "string", "pattern": CATASTROPHIC},
        },
    }

    assert argument_violations(schema, {"n": "five", "t": HOSTILE}) == [
        {"path": "arguments.n", "keyword": "type"}
    ]
    assert no_regex.hostile == []


def test_checking_a_schema_does_not_compile_its_patterns(no_regex):
    """``check_schema`` asserts the ``regex`` format unless told not to, which
    compiles every pattern in a stored schema."""
    schema = {
        "type": "object",
        "properties": {"t": {"type": "string", "pattern": CATASTROPHIC}},
    }

    assert argument_violations(schema, {"t": 5}) == [
        {"path": "arguments.t", "keyword": "type"}
    ]
    assert no_regex.hostile == []


@pytest.mark.parametrize(
    ("schema", "arguments", "expected"),
    [
        pytest.param(
            {
                "type": "object",
                "properties": {"a": {"type": "string"}},
                "additionalProperties": False,
            },
            {"a": "x", "b": 1},
            [{"path": "arguments", "keyword": "additionalProperties"}],
            id="additional-properties",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {"a": {"type": "string"}},
                "unevaluatedProperties": False,
            },
            {"a": "x", "b": 1},
            [{"path": "arguments", "keyword": "unevaluatedProperties"}],
            id="unevaluated-properties",
        ),
    ],
)
def test_the_guards_do_not_disable_a_schema_without_a_regular_expression(
    no_regex, schema, arguments, expected
):
    """The guarded keywords still enforce when no pattern is involved."""
    assert argument_violations(schema, arguments) == expected
    assert no_regex.hostile == []


def test_a_property_named_like_a_keyword_is_not_a_keyword():
    """A tool with a parameter called ``pattern`` is still checked, and its
    input is not size-limited because of the name."""
    schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "uniqueItems": {"type": "string"},
            "mode": {"enum": ["pattern", "uniqueItems"], "default": "pattern"},
        },
        "required": ["pattern"],
    }

    assert argument_violations(schema, {"pattern": 5}) == [
        {"path": "arguments.pattern", "keyword": "type"}
    ]
    assert argument_violations(schema, {"pattern": "x" * 900_000}) == []
    assert argument_violations(schema, {"pattern": "ok", "mode": "pattern"}) == []


def test_a_plain_schema_does_not_limit_the_size_of_the_input():
    """A tool that takes a large document has no costly keyword, so a long
    string is not a reason to refuse the call."""
    plain = {"type": "object", "properties": {"t": {"type": "string"}}}

    assert argument_violations(plain, {"t": "x" * 900_000}) == []


@pytest.mark.anyio
async def test_an_explicit_null_for_a_typed_parameter_is_refused(
    client, clean_database, counted_tool
):
    provisioned = await provision_agent_wallet(client)
    permit = await _permit(client, provisioned)
    before = await _snapshot(client, provisioned, counted_tool)

    resp = await client.post(
        "/mcp/messages",
        **_messages_call(provisioned, permit, {"text": None}, "argcheck-null-1"),
    )

    error = resp.json()["error"]
    assert error["code"] == -32602
    assert error["data"]["violations"] == [
        {"path": "arguments.text", "keyword": "type"}
    ]
    assert await _snapshot(client, provisioned, counted_tool) == before


@pytest.mark.anyio
async def test_a_tool_without_a_stored_schema_is_not_checked(client, clean_database):
    """A handler that takes only **kwargs has no derived schema, so nothing is
    validated and every argument reaches it, as before."""
    provisioned = await provision_agent_wallet(client)
    seen: list[dict[str, Any]] = []

    def open_handler(**kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs)
        return {"ok": True}

    registry = get_service_registry()
    registry.register_local(
        service_id=TOOL,
        name=TOOL,
        description="Open handler",
        category=ServiceCategory.AGENT_COMMS,
        func=open_handler,
        credits_per_unit=2.0,
        unit_name="call",
    )
    try:
        assert registry.get_local(TOOL)["input_schema"] is None
        permit = await _permit(client, provisioned)
        resp = await client.post(
            "/mcp/messages",
            **_messages_call(
                provisioned, permit, {"anything": 5, "else": [1]}, "argcheck-open-1"
            ),
        )
    finally:
        registry.unregister_local(TOOL)

    assert "error" not in resp.json(), resp.text
    assert seen == [{"anything": 5, "else": [1]}]


@pytest.mark.anyio
async def test_an_upstream_tool_is_not_checked_here(client, clean_database):
    """Upstream schemas are third-party text and are not validated by this
    check, so the call reaches the upstream executor."""
    provisioned = await provision_agent_wallet(client)
    executor = FakeUpstreamExecutor("success")
    _register_upstream(TOOL, executor)
    try:
        permit = await _permit(client, provisioned)
        resp = await client.post(
            "/mcp/messages",
            **_messages_call(
                provisioned,
                permit,
                {"message": 5, "extra": SECRET_VALUE},
                "argcheck-upstream-1",
            ),
        )
    finally:
        get_service_registry().unregister_local(TOOL)

    assert resp.json().get("error", {}).get("data", {}).get("error") != (
        "invalid_arguments"
    )
    assert len(executor.calls) == 1


@pytest.mark.anyio
async def test_rest_invoke_repeats_the_refusal_and_runs_once_corrected(
    client, clean_database, counted_tool
):
    provisioned = await provision_agent_wallet(client)
    permit = await _permit(client, provisioned)
    key = "argcheck-rest-retry-1"

    first = await client.post(
        f"/mcp/tools/{TOOL}/invoke",
        **_invoke_call(provisioned, permit, {"text": 5}, key),
    )
    again = await client.post(
        f"/mcp/tools/{TOOL}/invoke",
        **_invoke_call(provisioned, permit, {"text": 5}, key),
    )
    fixed = await client.post(
        f"/mcp/tools/{TOOL}/invoke",
        **_invoke_call(provisioned, permit, {"text": "two"}, key),
    )

    assert first.status_code == again.status_code == 400
    assert first.json()["detail"]["violations"] == again.json()["detail"]["violations"]
    assert fixed.status_code == 200, fixed.text
    assert counted_tool.effects == ["two"]


@pytest.mark.anyio
async def test_standard_route_runs_with_the_same_key_once_corrected(
    client, standard_mcp_enabled, clean_database, counted_tool
):
    provisioned = await provision_agent_wallet(client)
    key = "argcheck-standard-retry-1"

    refused = await client.post("/mcp", **_standard_call(provisioned, {"text": 5}, key))
    fixed = await client.post(
        "/mcp", **_standard_call(provisioned, {"text": "two"}, key)
    )

    assert refused.json()["error"]["code"] == -32602
    assert "error" not in fixed.json(), fixed.text
    assert counted_tool.effects == ["two"]
