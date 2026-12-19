"""Tests for operator-declared tool contracts in the ServiceRegistry.

Covers default unknown (None) states, true/false round trips through the
accessor, validation rejection for mistyped and unknown fields, record
equivalence for honors_idempotency_key=False, and the inertness of
status_endpoint when no upstream status lookup is registered.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import FrozenInstanceError
from functools import partial
from typing import Any

import pytest

from app.schemas.billing import ServiceCategory
from app.services.action_permits import (
    ActionToolBinding,
    upstream_action_binding_hash,
)
from app.services.mcp_dispatch_reconciliation import _REGISTERED_STATUS_LOOKUPS
from app.services.service_registry import (
    ServiceRegistry,
    ToolContract,
)


MONEY_SCHEMA = {
    "type": "object",
    "properties": {
        "amount_minor": {"type": "integer"},
        "recipient": {"type": "string"},
        "currency": {"type": "string", "default": "USD"},
    },
    "required": ["amount_minor", "recipient"],
    "additionalProperties": False,
}


def _dummy_local_func() -> dict[str, str]:
    return {"status": "ok"}


def _make_action_binding(
    service_id: str, origin: str, tool_name: str
) -> ActionToolBinding:
    return ActionToolBinding(
        "test-plane",
        service_id,
        upstream_action_binding_hash(
            deployment_authority="test-plane",
            public_tool_id=service_id,
            upstream_origin=origin,
            upstream_tool_name=tool_name,
            schema_id="money",
            schema_version="1",
            input_schema=MONEY_SCHEMA,
        ),
        "money",
        "1",
        MONEY_SCHEMA,
    )


def test_default_tool_contract_is_unknown_for_local_and_upstream() -> None:
    """Absent fields mean unknown (None), never assumed True."""
    registry = ServiceRegistry()

    local_record = registry.register_local(
        service_id="local.default.tool",
        name="Local Default Tool",
        description="A local test tool with default contract",
        category=ServiceCategory.AGENT_COMMS,
        func=_dummy_local_func,
    )
    assert local_record["honors_idempotency_key"] is None
    assert local_record["status_endpoint"] is None

    local_contract = registry.get_tool_contract("local.default.tool")
    assert local_contract is not None
    assert local_contract.honors_idempotency_key is None
    assert local_contract.status_endpoint is None
    assert local_contract == ToolContract(
        honors_idempotency_key=None,
        status_endpoint=None,
    )

    local_mcp = registry.to_mcp_tool(local_record)
    assert "honorsIdempotencyKey" not in local_mcp["annotations"]
    assert "statusEndpoint" not in local_mcp["annotations"]

    upstream_record = registry.register_upstream(
        service_id="upstream.default.tool",
        name="Upstream Default Tool",
        description="An upstream test tool with default contract",
        category=ServiceCategory.AGENT_COMMS,
        executor=object(),
        input_schema={"type": "object"},
        output_schema=None,
        credits_per_unit=1.0,
        upstream_tool_name="default.tool",
        upstream_origin="https://fixture.invalid",
    )
    assert upstream_record["honors_idempotency_key"] is None
    assert upstream_record["status_endpoint"] is None

    upstream_contract = registry.get_tool_contract("upstream.default.tool")
    assert upstream_contract is not None
    assert upstream_contract.honors_idempotency_key is None
    assert upstream_contract.status_endpoint is None
    assert upstream_contract == ToolContract(
        honors_idempotency_key=None,
        status_endpoint=None,
    )

    upstream_mcp = registry.to_mcp_tool(upstream_record)
    assert "honorsIdempotencyKey" not in upstream_mcp["annotations"]
    assert "statusEndpoint" not in upstream_mcp["annotations"]


@pytest.mark.parametrize("honors_key", [True, False])
@pytest.mark.parametrize("endpoint", ["/status", None])
def test_true_false_round_trip_through_accessor_local(
    honors_key: bool,
    endpoint: str | None,
) -> None:
    """True and False declarations round trip through the accessor for local tools."""
    registry = ServiceRegistry()
    service_id = f"local.tool.{honors_key}.{endpoint is not None}"

    record = registry.register_local(
        service_id=service_id,
        name="Local Contract Tool",
        description="Local tool contract round trip",
        category=ServiceCategory.AGENT_COMMS,
        func=_dummy_local_func,
        honors_idempotency_key=honors_key,
        status_endpoint=endpoint,
    )
    assert record["honors_idempotency_key"] is honors_key
    assert record["status_endpoint"] == endpoint

    contract = registry.get_tool_contract(service_id)
    assert contract is not None
    assert contract.honors_idempotency_key is honors_key
    assert contract.status_endpoint == endpoint
    assert contract["honors_idempotency_key"] is honors_key
    assert contract["status_endpoint"] == endpoint
    assert contract.get("honors_idempotency_key") is honors_key
    assert contract.get("status_endpoint") == endpoint

    mcp_tool = registry.to_mcp_tool(record)
    assert mcp_tool["annotations"]["honorsIdempotencyKey"] is honors_key
    if endpoint is not None:
        assert mcp_tool["annotations"]["statusEndpoint"] == endpoint
    else:
        assert "statusEndpoint" not in mcp_tool["annotations"]


@pytest.mark.parametrize("honors_key", [True, False])
@pytest.mark.parametrize("endpoint", ["/v1/status", None])
def test_true_false_round_trip_through_accessor_upstream(
    honors_key: bool,
    endpoint: str | None,
) -> None:
    """True and False declarations round trip through the accessor for upstream tools."""
    registry = ServiceRegistry()
    service_id = f"upstream.tool.{honors_key}.{endpoint is not None}"

    record = registry.register_upstream(
        service_id=service_id,
        name="Upstream Contract Tool",
        description="Upstream tool contract round trip",
        category=ServiceCategory.AGENT_COMMS,
        executor=object(),
        input_schema={"type": "object"},
        output_schema=None,
        credits_per_unit=1.0,
        upstream_tool_name="remote.action",
        upstream_origin="https://fixture.invalid",
        honors_idempotency_key=honors_key,
        status_endpoint=endpoint,
    )
    assert record["honors_idempotency_key"] is honors_key
    assert record["status_endpoint"] == endpoint

    contract = registry.get_tool_contract(service_id)
    assert contract is not None
    assert contract.honors_idempotency_key is honors_key
    assert contract.status_endpoint == endpoint
    assert contract["honors_idempotency_key"] is honors_key
    assert contract["status_endpoint"] == endpoint

    mcp_tool = registry.to_mcp_tool(record)
    assert mcp_tool["annotations"]["honorsIdempotencyKey"] is honors_key
    if endpoint is not None:
        assert mcp_tool["annotations"]["statusEndpoint"] == endpoint
    else:
        assert "statusEndpoint" not in mcp_tool["annotations"]


def test_tool_contract_direct_instance_and_mapping() -> None:
    """Contract can be passed as a ToolContract instance or a mapping."""
    registry = ServiceRegistry()

    direct_contract = ToolContract(
        honors_idempotency_key=True,
        status_endpoint="/upstream/status",
    )
    record1 = registry.register_local(
        service_id="local.contract.instance",
        name="Instance Test",
        description="Testing ToolContract instance",
        category=ServiceCategory.AGENT_COMMS,
        func=_dummy_local_func,
        tool_contract=direct_contract,
    )
    contract1 = registry.get_tool_contract("local.contract.instance")
    assert contract1 == direct_contract
    assert record1["honors_idempotency_key"] is True
    assert record1["status_endpoint"] == "/upstream/status"

    mapping = {
        "honors_idempotency_key": False,
        "status_endpoint": "/check",
    }
    record2 = registry.register_upstream(
        service_id="upstream.contract.mapping",
        name="Mapping Test",
        description="Testing contract mapping",
        category=ServiceCategory.AGENT_COMMS,
        executor=object(),
        input_schema={"type": "object"},
        output_schema=None,
        credits_per_unit=1.0,
        upstream_tool_name="check.action",
        upstream_origin="https://fixture.invalid",
        tool_contract=mapping,
    )
    contract2 = registry.get_tool_contract("upstream.contract.mapping")
    assert contract2 is not None
    assert contract2.honors_idempotency_key is False
    assert contract2.status_endpoint == "/check"
    assert record2["honors_idempotency_key"] is False
    assert record2["status_endpoint"] == "/check"


def test_accessor_returns_none_for_unknown_service() -> None:
    """get_tool_contract returns None when the service is unknown."""
    registry = ServiceRegistry()
    assert registry.get_tool_contract("non.existent.service") is None


@pytest.mark.parametrize(
    "bad_key",
    ["true", "false", 1, 0, 1.0, [], {}],
)
def test_mistyped_honors_idempotency_key_rejected(bad_key: object) -> None:
    """honors_idempotency_key must be bool or None, rejecting strings and integers."""
    registry = ServiceRegistry()

    with pytest.raises(ValueError, match="honors_idempotency_key must be bool or None"):
        ToolContract(honors_idempotency_key=bad_key)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="honors_idempotency_key must be bool or None"):
        registry.register_local(
            service_id="bad.local",
            name="Bad Local",
            description="Bad key type",
            category=ServiceCategory.AGENT_COMMS,
            func=_dummy_local_func,
            honors_idempotency_key=bad_key,  # type: ignore[arg-type]
        )

    with pytest.raises(ValueError, match="honors_idempotency_key must be bool or None"):
        registry.register_upstream(
            service_id="bad.upstream",
            name="Bad Upstream",
            description="Bad key type",
            category=ServiceCategory.AGENT_COMMS,
            executor=object(),
            input_schema={"type": "object"},
            output_schema=None,
            credits_per_unit=1.0,
            upstream_tool_name="bad.tool",
            upstream_origin="https://fixture.invalid",
            honors_idempotency_key=bad_key,  # type: ignore[arg-type]
        )

    with pytest.raises(ValueError, match="honors_idempotency_key must be bool or None"):
        registry.register_local(
            service_id="bad.mapping",
            name="Bad Mapping",
            description="Bad key in mapping",
            category=ServiceCategory.AGENT_COMMS,
            func=_dummy_local_func,
            tool_contract={"honors_idempotency_key": bad_key},
        )


def test_status_endpoint_longer_than_512_rejected_at_registration() -> None:
    """Reject oversized status_endpoint at registration, not at prepare."""
    too_long = "x" * 513
    with pytest.raises(ValueError, match="status_endpoint must be at most 512"):
        ToolContract(status_endpoint=too_long)

    registry = ServiceRegistry()
    with pytest.raises(ValueError, match="status_endpoint must be at most 512"):
        registry.register_upstream(
            service_id="bad.endpoint.too-long",
            name="Too Long Endpoint",
            description="Reject at register",
            category=ServiceCategory.AGENT_COMMS,
            executor=object(),
            input_schema={"type": "object"},
            output_schema=None,
            credits_per_unit=1.0,
            upstream_tool_name="bad.tool",
            upstream_origin="https://fixture.invalid",
            status_endpoint=too_long,
        )

    ok = ToolContract(status_endpoint="y" * 512)
    assert ok.status_endpoint is not None
    assert len(ok.status_endpoint) == 512


@pytest.mark.parametrize(
    "bad_endpoint",
    ["", "   ", 1, 123, True, False, []],
)
def test_mistyped_status_endpoint_rejected(bad_endpoint: object) -> None:
    """status_endpoint must be a non-empty string or None."""
    registry = ServiceRegistry()

    with pytest.raises(
        ValueError, match="status_endpoint must be a non-empty str or None"
    ):
        ToolContract(status_endpoint=bad_endpoint)  # type: ignore[arg-type]

    with pytest.raises(
        ValueError, match="status_endpoint must be a non-empty str or None"
    ):
        registry.register_local(
            service_id="bad.endpoint.local",
            name="Bad Endpoint Local",
            description="Bad endpoint",
            category=ServiceCategory.AGENT_COMMS,
            func=_dummy_local_func,
            status_endpoint=bad_endpoint,  # type: ignore[arg-type]
        )

    with pytest.raises(
        ValueError, match="status_endpoint must be a non-empty str or None"
    ):
        registry.register_upstream(
            service_id="bad.endpoint.upstream",
            name="Bad Endpoint Upstream",
            description="Bad endpoint",
            category=ServiceCategory.AGENT_COMMS,
            executor=object(),
            input_schema={"type": "object"},
            output_schema=None,
            credits_per_unit=1.0,
            upstream_tool_name="bad.tool",
            upstream_origin="https://fixture.invalid",
            status_endpoint=bad_endpoint,  # type: ignore[arg-type]
        )

    with pytest.raises(
        ValueError, match="status_endpoint must be a non-empty str or None"
    ):
        registry.register_upstream(
            service_id="bad.endpoint.mapping",
            name="Bad Endpoint Mapping",
            description="Bad endpoint in mapping",
            category=ServiceCategory.AGENT_COMMS,
            executor=object(),
            input_schema={"type": "object"},
            output_schema=None,
            credits_per_unit=1.0,
            upstream_tool_name="bad.tool",
            upstream_origin="https://fixture.invalid",
            tool_contract={"status_endpoint": bad_endpoint},
        )


def test_unknown_field_in_mapping_rejected() -> None:
    """Reject unknown keys when contract is provided as a mapping."""
    registry = ServiceRegistry()

    with pytest.raises(ValueError, match="unknown tool contract field"):
        ToolContract.from_dict({"unknown_field": True})

    with pytest.raises(ValueError, match="unknown tool contract field"):
        registry.register_local(
            service_id="unknown.local",
            name="Unknown Field Local",
            description="Local with unknown mapping field",
            category=ServiceCategory.AGENT_COMMS,
            func=_dummy_local_func,
            tool_contract={"unexpected_key": 123},
        )

    with pytest.raises(ValueError, match="unknown tool contract field"):
        registry.register_upstream(
            service_id="unknown.upstream",
            name="Unknown Field Upstream",
            description="Upstream with unknown mapping field",
            category=ServiceCategory.AGENT_COMMS,
            executor=object(),
            input_schema={"type": "object"},
            output_schema=None,
            credits_per_unit=1.0,
            upstream_tool_name="tool",
            upstream_origin="https://fixture.invalid",
            contract={"extra_arg": "value"},
        )


def test_false_keeps_record_otherwise_identical_local() -> None:
    """honors_idempotency_key=False keeps the service record otherwise identical."""
    registry = ServiceRegistry()

    record_default = registry.register_local(
        service_id="local.identical.default",
        name="Identical Local",
        description="Local record comparison",
        category=ServiceCategory.AGENT_COMMS,
        func=_dummy_local_func,
    )

    record_false = registry.register_local(
        service_id="local.identical.false",
        name="Identical Local",
        description="Local record comparison",
        category=ServiceCategory.AGENT_COMMS,
        func=_dummy_local_func,
        honors_idempotency_key=False,
        status_endpoint=None,
    )

    assert record_default["honors_idempotency_key"] is None
    assert record_default["status_endpoint"] is None
    assert record_false["honors_idempotency_key"] is False
    assert record_false["status_endpoint"] is None

    excluded_keys = {
        "service_id",
        "created_at",
        "honors_idempotency_key",
        "status_endpoint",
    }
    filtered_default = {
        k: v for k, v in record_default.items() if k not in excluded_keys
    }
    filtered_false = {k: v for k, v in record_false.items() if k not in excluded_keys}

    assert filtered_default == filtered_false


def test_false_keeps_record_otherwise_identical_upstream() -> None:
    """honors_idempotency_key=False keeps the upstream record otherwise identical."""
    registry = ServiceRegistry()
    executor = object()

    record_default = registry.register_upstream(
        service_id="upstream.identical.default",
        name="Identical Upstream",
        description="Upstream record comparison",
        category=ServiceCategory.AGENT_COMMS,
        executor=executor,
        input_schema={"type": "object"},
        output_schema=None,
        credits_per_unit=2.5,
        upstream_tool_name="partner.test",
        upstream_origin="https://fixture.invalid",
    )

    record_false = registry.register_upstream(
        service_id="upstream.identical.false",
        name="Identical Upstream",
        description="Upstream record comparison",
        category=ServiceCategory.AGENT_COMMS,
        executor=executor,
        input_schema={"type": "object"},
        output_schema=None,
        credits_per_unit=2.5,
        upstream_tool_name="partner.test",
        upstream_origin="https://fixture.invalid",
        honors_idempotency_key=False,
        status_endpoint=None,
    )

    assert record_default["honors_idempotency_key"] is None
    assert record_default["status_endpoint"] is None
    assert record_false["honors_idempotency_key"] is False
    assert record_false["status_endpoint"] is None

    excluded_keys = {
        "service_id",
        "created_at",
        "honors_idempotency_key",
        "status_endpoint",
    }
    filtered_default = {
        k: v for k, v in record_default.items() if k not in excluded_keys
    }
    filtered_false = {k: v for k, v in record_false.items() if k not in excluded_keys}

    assert filtered_default == filtered_false


def test_status_endpoint_with_no_lookup_registered_is_inert() -> None:
    """status_endpoint without a registered lookup does not change binding or behavior."""
    registry = ServiceRegistry()
    origin = "https://inert.fixture.invalid"
    service_with = "upstream.with.endpoint"
    service_without = "upstream.without.endpoint"

    binding_with = _make_action_binding(service_with, origin, "action")
    binding_without = _make_action_binding(service_without, origin, "action")

    record_with = registry.register_upstream(
        service_id=service_with,
        name="With Endpoint",
        description="Tool with status endpoint",
        category=ServiceCategory.AGENT_COMMS,
        executor=object(),
        input_schema=MONEY_SCHEMA,
        output_schema=None,
        credits_per_unit=1.0,
        upstream_tool_name="action",
        upstream_origin=origin,
        action_binding=binding_with,
        status_endpoint="/api/v1/status",
    )

    record_without = registry.register_upstream(
        service_id=service_without,
        name="Without Endpoint",
        description="Tool without status endpoint",
        category=ServiceCategory.AGENT_COMMS,
        executor=object(),
        input_schema=MONEY_SCHEMA,
        output_schema=None,
        credits_per_unit=1.0,
        upstream_tool_name="action",
        upstream_origin=origin,
        action_binding=binding_without,
    )

    retrieved_with = registry.get_action_binding(record_with)
    retrieved_without = registry.get_action_binding(record_without)

    assert retrieved_with is not None
    assert retrieved_without is not None
    assert retrieved_with == binding_with
    assert retrieved_without == binding_without

    assert origin not in _REGISTERED_STATUS_LOOKUPS


def test_tool_contract_immutability_and_mapping_protocol() -> None:
    """ToolContract is a frozen dataclass with dictionary-like read access."""
    contract = ToolContract(
        honors_idempotency_key=True,
        status_endpoint="/status/poll",
    )

    with pytest.raises(FrozenInstanceError):
        contract.honors_idempotency_key = False  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        contract.status_endpoint = "/other"  # type: ignore[misc]

    assert contract["honors_idempotency_key"] is True
    assert contract["status_endpoint"] == "/status/poll"
    with pytest.raises(KeyError):
        _ = contract["unknown"]

    assert contract.get("honors_idempotency_key") is True
    assert contract.get("status_endpoint") == "/status/poll"
    assert contract.get("unknown", "default_val") == "default_val"

    assert "honors_idempotency_key" in contract
    assert "status_endpoint" in contract
    assert "unknown" not in contract

    assert contract.to_dict() == {
        "honors_idempotency_key": True,
        "status_endpoint": "/status/poll",
    }


def test_conflicting_tool_contract_arguments_rejected() -> None:
    """Reject contradictory explicit parameters and mapping values."""
    registry = ServiceRegistry()

    with pytest.raises(ValueError, match="conflicting honors_idempotency_key provided"):
        registry.register_local(
            service_id="local.conflict",
            name="Conflict Local",
            description="Conflict in key",
            category=ServiceCategory.AGENT_COMMS,
            func=_dummy_local_func,
            honors_idempotency_key=True,
            tool_contract={"honors_idempotency_key": False},
        )

    with pytest.raises(ValueError, match="conflicting status_endpoint provided"):
        registry.register_upstream(
            service_id="upstream.conflict",
            name="Conflict Upstream",
            description="Conflict in endpoint",
            category=ServiceCategory.AGENT_COMMS,
            executor=object(),
            input_schema={"type": "object"},
            output_schema=None,
            credits_per_unit=1.0,
            upstream_tool_name="conflict",
            upstream_origin="https://fixture.invalid",
            status_endpoint="/status/a",
            tool_contract={"status_endpoint": "/status/b"},
        )


@pytest.fixture(params=["local", "upstream"])
def register_contract_tool(
    request: pytest.FixtureRequest,
) -> Callable[..., dict[str, Any]]:
    registry = ServiceRegistry()
    common_args: dict[str, Any] = {
        "service_id": "contract.validation",
        "name": "Contract Validation",
        "description": "Tool contract validation",
        "category": ServiceCategory.AGENT_COMMS,
    }
    if request.param == "local":
        return partial(
            registry.register_local,
            **common_args,
            func=_dummy_local_func,
        )
    return partial(
        registry.register_upstream,
        **common_args,
        executor=object(),
        input_schema={"type": "object"},
        output_schema=None,
        credits_per_unit=1.0,
        upstream_tool_name="contract.validation",
        upstream_origin="https://fixture.invalid",
    )


@pytest.mark.parametrize(
    ("tool_contract", "contract"),
    [
        ({"honors_idempotency_key": True}, {"honors_idempotency_key": False}),
        ({"honors_idempotency_key": False}, {"honors_idempotency_key": True}),
        (ToolContract(True), ToolContract(False)),
        ({"status_endpoint": "/status/a"}, ToolContract(status_endpoint="/status/b")),
        (ToolContract(status_endpoint="/status/a"), {"status_endpoint": "/status/b"}),
        ({}, {"honors_idempotency_key": True}),
    ],
)
def test_conflicting_contract_aliases_rejected(
    register_contract_tool: Callable[..., dict[str, Any]],
    tool_contract: ToolContract | dict[str, Any],
    contract: ToolContract | dict[str, Any],
) -> None:
    with pytest.raises(
        ValueError, match="^conflicting tool_contract aliases provided$"
    ):
        register_contract_tool(tool_contract=tool_contract, contract=contract)


@pytest.mark.parametrize("alias", ["tool_contract", "contract"])
@pytest.mark.parametrize(
    ("invalid_contract", "message"),
    [
        ({"unexpected": True}, "unknown tool contract field: unexpected"),
        ({"honors_idempotency_key": 1}, "honors_idempotency_key must be bool or None"),
        ({"status_endpoint": False}, "status_endpoint must be a non-empty str or None"),
        ([], "tool_contract must be a ToolContract or Mapping"),
    ],
)
def test_both_contract_aliases_are_validated(
    register_contract_tool: Callable[..., dict[str, Any]],
    alias: str,
    invalid_contract: object,
    message: str,
) -> None:
    aliases: dict[str, Any] = {"tool_contract": {}, "contract": {}}
    aliases[alias] = invalid_contract
    with pytest.raises(ValueError, match=f"^{message}$"):
        register_contract_tool(**aliases)


@pytest.mark.parametrize("alias", ["tool_contract", "contract"])
@pytest.mark.parametrize(
    ("explicit_value", "mapping_value"),
    [
        (True, 1),
        (True, 1.0),
        (False, 0),
        (False, 0.0),
        (1, True),
        (1.0, True),
        (0, False),
        (0.0, False),
    ],
)
def test_boolean_numeric_equality_does_not_bypass_validation(
    register_contract_tool: Callable[..., dict[str, Any]],
    alias: str,
    explicit_value: object,
    mapping_value: object,
) -> None:
    with pytest.raises(
        ValueError, match="^honors_idempotency_key must be bool or None$"
    ):
        register_contract_tool(
            honors_idempotency_key=explicit_value,
            **{alias: {"honors_idempotency_key": mapping_value}},
        )


@pytest.mark.parametrize("alias", ["tool_contract", "contract"])
@pytest.mark.parametrize("invalid_source", ["explicit", "mapping"])
@pytest.mark.parametrize(
    ("explicit_args", "mapping", "message"),
    [
        (
            {"honors_idempotency_key": "true"},
            {"honors_idempotency_key": True},
            "honors_idempotency_key must be bool or None",
        ),
        (
            {"status_endpoint": 1},
            {"status_endpoint": "/status"},
            "status_endpoint must be a non-empty str or None",
        ),
    ],
)
def test_contract_fields_are_validated_before_comparison(
    register_contract_tool: Callable[..., dict[str, Any]],
    alias: str,
    invalid_source: str,
    explicit_args: dict[str, Any],
    mapping: dict[str, Any],
    message: str,
) -> None:
    if invalid_source == "mapping":
        explicit_args, mapping = mapping, explicit_args
    with pytest.raises(ValueError, match=f"^{message}$"):
        register_contract_tool(**explicit_args, **{alias: mapping})


@pytest.mark.parametrize(
    ("tool_contract", "contract", "expected"),
    [
        ({}, {}, ToolContract()),
        (
            {"honors_idempotency_key": False},
            {"honors_idempotency_key": False},
            ToolContract(False),
        ),
        (
            ToolContract(True, "/status"),
            {"honors_idempotency_key": True, "status_endpoint": "/status"},
            ToolContract(True, "/status"),
        ),
        (
            {"honors_idempotency_key": True, "status_endpoint": "/status"},
            ToolContract(True, "/status"),
            ToolContract(True, "/status"),
        ),
    ],
)
def test_matching_contract_aliases_accepted(
    register_contract_tool: Callable[..., dict[str, Any]],
    tool_contract: ToolContract | dict[str, Any],
    contract: ToolContract | dict[str, Any],
    expected: ToolContract,
) -> None:
    record = register_contract_tool(tool_contract=tool_contract, contract=contract)
    assert record["honors_idempotency_key"] is expected.honors_idempotency_key
    assert record["status_endpoint"] == expected.status_endpoint


@pytest.mark.parametrize("alias", ["tool_contract", "contract"])
@pytest.mark.parametrize("contract_form", ["mapping", "instance", "mapping_with_none"])
@pytest.mark.parametrize(
    ("explicit_args", "mapping"),
    [
        ({"honors_idempotency_key": False}, {"status_endpoint": "/status"}),
        ({"status_endpoint": "/status"}, {"honors_idempotency_key": False}),
        ({"honors_idempotency_key": True}, {"status_endpoint": "/status"}),
        ({"status_endpoint": "/status"}, {"honors_idempotency_key": True}),
    ],
)
def test_partial_contract_preserves_explicit_fields(
    register_contract_tool: Callable[..., dict[str, Any]],
    alias: str,
    contract_form: str,
    explicit_args: dict[str, Any],
    mapping: dict[str, Any],
) -> None:
    declaration: ToolContract | dict[str, Any] = mapping
    if contract_form == "instance":
        declaration = ToolContract.from_dict(mapping)
    elif contract_form == "mapping_with_none":
        declaration = {**dict.fromkeys(explicit_args), **mapping}

    record = register_contract_tool(**explicit_args, **{alias: declaration})
    expected = ToolContract.from_dict({**explicit_args, **mapping})
    assert record["honors_idempotency_key"] is expected.honors_idempotency_key
    assert record["status_endpoint"] == expected.status_endpoint
