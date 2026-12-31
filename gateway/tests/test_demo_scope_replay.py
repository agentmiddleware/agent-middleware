"""An echo-only rollout must preserve evidence without allowing new execution."""

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import IdempotencyRecordModel, LedgerEntryModel
from tests import test_demo_auto_permit as demo_helpers
from tests.test_demo_auto_permit import _call, _demo_key, _error, _result

demo_client = demo_helpers.client
legacy_settings = demo_helpers.demo_settings
registered_tools = demo_helpers.echo_tools


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
@pytest.mark.parametrize("new_scope", ["partner.echo", "partner.echo,partner.other"])
async def test_completed_non_echo_replay_after_dedicated_rollout(
    demo_client,
    clean_database,
    legacy_settings,
    registered_tools,
    monkeypatch,
    transport,
    new_scope,
):
    monkeypatch.setattr(
        legacy_settings, "DEMO_ALLOWED_TOOLS", "partner.echo,partner.other"
    )
    demo = await _demo_key(demo_client)
    wallet = demo["wallet_id"]
    permit = await demo_client.post(
        "/v1/permits",
        json={
            "issuer_wallet_id": wallet,
            "subject_wallet_id": wallet,
            "subject_key_id": demo["key_id"],
            "allowed_tools": ["partner.other"],
            "scopes": ["tool:partner.other:invoke", "billing:charge"],
            "max_credits": "3",
            "expires_at": (utc_now() + timedelta(minutes=2)).isoformat(),
        },
        headers={"X-API-Key": demo["api_key"], "Idempotency-Key": "old-permit"},
    )
    assert permit.status_code == 201, permit.text
    call = {
        "transport": transport,
        "tool": "partner.other",
        "wallet_id": wallet,
        "api_key": demo["api_key"],
        "permit_id": permit.json()["permit_id"],
    }
    first = _result(
        await _call(demo_client, **call, request_key="completed"), transport
    )
    assert first["receipt"]["outcome"] == "success"
    assert Decimal(str(first["receipt"]["credits_charged"])) == 2
    monkeypatch.setattr(legacy_settings, "MCP_DEMO_ECHO_ENABLED", True)
    monkeypatch.setattr(legacy_settings, "DEMO_ALLOWED_TOOLS", new_scope)
    _error(
        await _call(
            demo_client,
            **{**call, "permit_id": demo["permit_id"]},
            request_key="completed",
        ),
        transport,
        "demo_tool_not_allowed",
    )
    replay = _result(
        await _call(demo_client, **call, request_key="completed"), transport
    )
    assert replay["receipt"] == first["receipt"]
    _error(
        await _call(demo_client, **call, request_key="fresh"),
        transport,
        "demo_tool_not_allowed",
    )
    assert registered_tools == ["partner.other"]
    async with get_session_factory()() as session:
        debits = await session.scalar(
            select(func.count())
            .select_from(LedgerEntryModel)
            .where(
                LedgerEntryModel.wallet_id == wallet,
                LedgerEntryModel.action == "debit",
            )
        )
        assert debits == 1
        assert (
            await session.execute(
                select(IdempotencyRecordModel).where(
                    IdempotencyRecordModel.wallet_id == wallet,
                    IdempotencyRecordModel.idempotency_key == "fresh",
                )
            )
        ).scalar_one_or_none() is None
