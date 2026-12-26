"""The production API accepts intent; issuance runs only in the permit worker."""

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from slack_hub.db import Dispatch, PermitIntent, Task
from slack_hub.dispatcher import Dispatcher

from .conftest import auth_headers


@pytest.mark.parametrize("requires_approval", [False, True])
async def test_production_create_and_approval_commit_before_gateway(hub, requires_approval):
    # Offline adapters only; model_copy/assignment changes test settings, not a
    # real production configuration. The API must not call the legacy method.
    hub.settings.hub_env = "production"
    hub.settings.amw_gateway_url = "https://gateway.example.invalid"
    hub.settings.amw_issuer_wallet_id = "wal_test_issuer"
    hub.settings.amw_subject_wallet_id = "wal_test_subject"
    calls = []

    class Gateway:
        async def create_for_task(self, task):
            pytest.fail("production permit creation must not run in the API")

        async def issue_intent(self, request_json):
            calls.append(request_json)
            async with hub.factory() as session:
                intent = await session.get(PermitIntent, request_json["task"]["task_id"])
                assert intent.status == "issuing"
            return "pmt-test-only"

    gateway = Gateway()
    hub.deps.permits = gateway
    response = await hub.client.post(
        "/v1/tasks",
        headers={**auth_headers(), "Idempotency-Key": "production-api-permit"},
        json={
            "channel_id": "C_CONNECT",
            "requester_user_id": "U_REQUESTER",
            "bot_id": "worker-bot",
            "title": "test",
            "input_text": "test",
            "budget_credits": str(Decimal("5")),
            "deadline_seconds": 3600,
            "requires_approval": requires_approval,
        },
    )
    assert response.status_code == 201
    task_id = response.json()["task_id"]
    assert not calls
    if requires_approval:
        assert response.json()["state"] == "pending_approval"
        async with hub.factory() as session:
            assert await session.get(PermitIntent, task_id) is None
        approved = await hub.client.post(
            f"/v1/tasks/{task_id}/approve",
            headers=auth_headers(),
            json={"approver_user_id": "U_APPROVER"},
        )
        assert approved.status_code == 200
        assert approved.json()["state"] == "pending_approval"
    else:
        assert response.json()["state"] == "received"
    assert not calls
    async with hub.factory() as session:
        intent = await session.get(PermitIntent, task_id)
        assert intent.status == "pending"
        assert await session.scalar(select(func.count()).select_from(Dispatch)) == 0

    worker = Dispatcher(
        settings=hub.settings,
        session_factory=hub.factory,
        queue=hub.deps.queue,
        limiter=hub.limiter,
        provider=hub.provider,
        transcript=hub.transcript,
        permits=gateway,
        clock=hub.clock,
    )
    await worker.run_permits_once()
    assert len(calls) == 1
    async with hub.factory() as session:
        stored = await session.get(Task, task_id)
        assert stored.state == "queued"
        assert stored.permit_id == "pmt-test-only"
        assert await session.scalar(select(func.count()).select_from(Dispatch)) == 1
    assert hub.provider.calls == 0
