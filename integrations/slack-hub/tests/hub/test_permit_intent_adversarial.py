"""Durable permit issuance is fenced, fail-closed, and does no I/O under DB locks.

All remote effects are test doubles. The optional PostgreSQL cases use the same
explicit disposable-database guard as the task-creation concurrency tests.
"""

from __future__ import annotations

import asyncio
import hashlib
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from slack_hub.audit import verify_chain
from slack_hub.clock import FrozenClock
from slack_hub.db import (
    Approval,
    AuditEvent,
    Dispatch,
    Installation,
    PermitIntent,
    Task,
    TranscriptPost,
)
from slack_hub.dispatcher import Dispatcher
from slack_hub.hub_errors import HubError
from slack_hub.limits import FixtureLimiter
from slack_hub.queue import PostgresQueue
from slack_hub.settings import HubSettings
from slack_hub.tasks import approve_task, cancel_task, create_task

from .conftest import NOW, hub_settings
from .fake_adapters import FakeProvider, FakeSlackTranscript
from .permit_db_fixture import race_db as race_db


class ControlledGateway:
    """Model a provider that may have minted before dropping a response."""

    def __init__(self):
        self.calls = []
        self.minted = {}
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.lose_response = False
        self.null_response = False

    async def create_for_task(self, task):
        raise AssertionError("production permit issuance ran inline")

    async def issue_intent(self, request_json):
        request = deepcopy(request_json)
        self.calls.append(request)
        key = request["idempotency_key"]
        # A single fake permit per identity, even if the test injects loss
        # after its side effect. No credentials or actual service are used.
        self.minted.setdefault(key, "pmt_test_" + hashlib.sha256(key.encode()).hexdigest()[:16])
        self.entered.set()
        await self.release.wait()
        if self.lose_response:
            raise TimeoutError("simulated lost response after issuance")
        if self.null_response:
            return None
        return self.minted[key]


@dataclass
class PermitEnv:
    engine: AsyncEngine
    factory: async_sessionmaker[AsyncSession]
    settings: HubSettings
    clock: FrozenClock
    gateway: ControlledGateway
    provider: FakeProvider
    transcript: FakeSlackTranscript
    queue: PostgresQueue
    limiter: FixtureLimiter

    def worker(self, owner="worker-a"):
        return Dispatcher(
            settings=self.settings,
            session_factory=self.factory,
            queue=self.queue,
            limiter=self.limiter,
            provider=self.provider,
            transcript=self.transcript,
            permits=self.gateway,
            clock=self.clock,
            owner=owner,
            lease_seconds=30,
        )

    async def create(self, *, key="intent-key", title="same request", approval=False, ttl=3600):
        async with self.factory.begin() as session:
            return await create_task(
                session,
                settings=self.settings,
                queue=self.queue,
                permits=self.gateway,
                clock=self.clock,
                idempotency_key=key,
                slack_team_id="T_TEST",
                amw_tenant_id="tenant-test",
                org_id="T_TEST",
                channel_id="C_CONNECT",
                requester_user_id="U_REQUESTER",
                bot_id="worker-bot",
                title=title,
                input_text="hello",
                budget_credits=Decimal("5"),
                max_turns=3,
                deadline_seconds=ttl,
                requires_approval=approval,
                actor_type="slack_user",
                actor_id="U_REQUESTER",
            )

    async def approve(self, task_id):
        async with self.factory.begin() as session:
            task = await session.get(Task, task_id)
            return await approve_task(
                session,
                task,
                approver_user_id="U_APPROVER",
                settings=self.settings,
                queue=self.queue,
                permits=self.gateway,
                clock=self.clock,
            )

    async def cancel(self, task_id):
        async with self.factory.begin() as session:
            task = await session.get(Task, task_id)
            await cancel_task(
                session,
                task,
                settings=self.settings,
                clock=self.clock,
                actor_type="slack_user",
                actor_id="U_REQUESTER",
            )

    async def revoke_installation(self):
        async with self.factory.begin() as session:
            await session.execute(
                update(Installation)
                .where(Installation.slack_team_id == "T_TEST")
                .values(revoked_at=self.clock.now())
            )


@pytest.fixture
async def permit_env(race_db):
    engine, factory = race_db
    # Exercise the production workflow without enabling a live adapter or
    # bypassing actual runtime validation outside these offline unit tests.
    settings = hub_settings().model_copy(
        update={
            "hub_env": "production",
            "amw_gateway_url": "https://gateway.example.invalid",
            "amw_issuer_wallet_id": "wal_test_issuer",
            "amw_subject_wallet_id": "wal_test_subject",
        }
    )
    clock = FrozenClock(NOW)
    async with factory.begin() as session:
        session.add(
            Installation(
                slack_team_id="T_TEST",
                amw_tenant_id="tenant-test",
                installed_at=clock.now(),
                revoked_at=None,
            )
        )
    return PermitEnv(
        engine,
        factory,
        settings,
        clock,
        ControlledGateway(),
        FakeProvider(),
        FakeSlackTranscript(),
        PostgresQueue(factory, clock),
        FixtureLimiter(clock=clock),
    )


async def _assert_no_dispatch(env, task_id):
    assert env.provider.calls == 0
    async with env.factory() as session:
        task = await session.get(Task, task_id)
        assert task.permit_id is None
        assert task.state not in {"queued", "dispatched", "awaiting_worker", "completed"}
        assert (
            await session.scalar(
                select(func.count()).select_from(Dispatch).where(Dispatch.task_id == task_id)
            )
            == 0
        )
        assert await verify_chain(session)


async def _intent(env, task_id):
    async with env.factory() as session:
        return await session.get(PermitIntent, task_id)


async def test_concurrent_requests_and_workers_mint_one_permit_and_dispatch(permit_env):
    env = permit_env
    async with asyncio.timeout(15):
        outcomes = await asyncio.gather(*(env.create() for _ in range(6)))
        task_ids = {outcome.task.task_id for outcome in outcomes}
        assert len(task_ids) == 1
        assert sum(outcome.created for outcome in outcomes) == 1
        task_id = task_ids.pop()
        assert not env.gateway.calls
        await _assert_no_dispatch(env, task_id)
        intent = await _intent(env, task_id)
        assert intent.status == "pending"
        assert intent.idempotency_key == f"hub-task-{task_id}"
        assert intent.request_json["idempotency_key"] == intent.idempotency_key
        assert set(intent.request_json["permit"]["scopes"]) == {
            "slack-hub:dispatch",
            "billing:charge",
        }

        with pytest.raises(HubError) as conflict:
            await env.create(title="substituted request")
        assert conflict.value.code == "idempotency_conflict"

        env.gateway.release.clear()
        async with asyncio.TaskGroup() as group:
            group.create_task(env.worker().run_once())
            await env.gateway.entered.wait()
            # The other worker can finish while the first is waiting for I/O.
            await env.worker("worker-b").run_once()
            assert len(env.gateway.calls) == 1
            await _assert_no_dispatch(env, task_id)
            env.gateway.release.set()

    async with env.factory() as session:
        assert await session.scalar(select(func.count()).select_from(Task)) == 1
        assert await session.scalar(select(func.count()).select_from(PermitIntent)) == 1
        assert await session.scalar(select(func.count()).select_from(Dispatch)) == 1
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuditEvent)
                .where(AuditEvent.action == "task.created")
            )
            == 1
        )
        task = await session.get(Task, task_id)
        intent = await session.get(PermitIntent, task_id)
        assert task.permit_id == intent.permit_id == env.gateway.minted[intent.idempotency_key]
        assert await verify_chain(session)
    assert len(env.gateway.calls) == len(env.gateway.minted) == env.provider.calls == 1


@pytest.mark.parametrize(
    "fault", ["cancel", "revoke", "expire", "policy_change", "task_input_change", "worker_tenant"]
)
async def test_permit_response_cannot_override_revocation_or_terminal_state(permit_env, fault):
    env = permit_env
    created = await env.create(ttl=5 if fault == "expire" else 3600)
    task_id = created.task.task_id
    env.gateway.release.clear()
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        group.create_task(env.worker().run_once())
        await env.gateway.entered.wait()
        # The durable claim must be visible, and the worker must not own
        # even a checked-out DB connection while blocked on the gateway.
        assert env.engine.pool.checkedout() == 0
        assert (await _intent(env, task_id)).status == "issuing"
        if fault == "cancel":
            await env.cancel(task_id)
        elif fault == "revoke":
            await env.revoke_installation()
        elif fault == "policy_change":
            env.settings.hub_allowed_requesters["T_TEST"] = []
        elif fault == "worker_tenant":
            env.settings.hub_worker_bots["worker-bot"].amw_tenant_id = "other-tenant"
        elif fault == "task_input_change":
            async with env.factory.begin() as session:
                await session.execute(
                    update(Task).where(Task.task_id == task_id).values(input_text="substituted")
                )
        else:
            env.clock.advance(6)
        env.gateway.release.set()

    await _assert_no_dispatch(env, task_id)
    assert len(env.gateway.calls) == len(env.gateway.minted) == 1
    assert (await _intent(env, task_id)).status in {"held", "quarantined", "cancelled"}
    await env.worker("restart").run_once()
    assert len(env.gateway.calls) == 1


async def test_approval_is_required_and_revalidated_after_gateway_call(permit_env):
    env = permit_env
    task_id = (await env.create(approval=True)).task.task_id
    await env.worker().run_once()
    assert await _intent(env, task_id) is None
    assert not env.gateway.calls
    await _assert_no_dispatch(env, task_id)

    await env.approve(task_id)
    assert not env.gateway.calls
    assert (await _intent(env, task_id)).status == "pending"
    env.gateway.release.clear()
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        group.create_task(env.worker().run_once())
        await env.gateway.entered.wait()
        # Simulate an invalidated approval record (no live API is involved).
        async with env.factory.begin() as session:
            await session.execute(
                update(Approval).where(Approval.task_id == task_id).values(status="denied")
            )
        env.gateway.release.set()
    await _assert_no_dispatch(env, task_id)
    assert len(env.gateway.calls) == 1
    assert (await _intent(env, task_id)).status in {"held", "quarantined", "cancelled"}


@pytest.mark.parametrize("fault", ["lost_response", "null_response", "crash"])
async def test_ambiguous_attempt_is_held_across_worker_restart_without_replay(permit_env, fault):
    env = permit_env
    task_id = (await env.create()).task.task_id
    if fault == "lost_response":
        env.gateway.lose_response = True
    elif fault == "null_response":
        env.gateway.null_response = True
    else:
        env.gateway.release.clear()

    async with asyncio.timeout(15):
        worker = asyncio.create_task(env.worker().run_once())
        try:
            await env.gateway.entered.wait()
            if fault == "crash":
                worker.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await worker
            else:
                await worker
        finally:
            env.gateway.release.set()
            if not worker.done():
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
        await _assert_no_dispatch(env, task_id)
        env.clock.advance(31)
        for _ in range(3):
            await env.worker("restart").run_once()
    await _assert_no_dispatch(env, task_id)
    assert len(env.gateway.calls) == len(env.gateway.minted) == 1
    assert (await _intent(env, task_id)).status in {"held", "quarantined"}


async def test_stale_worker_cannot_publish_a_late_permit_result(permit_env):
    env = permit_env
    task_id = (await env.create()).task.task_id
    env.gateway.release.clear()
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        group.create_task(env.worker().run_once())
        await env.gateway.entered.wait()
        env.clock.advance(31)
        await env.worker("worker-b").run_once()
        # Lease expiry cannot be construed as evidence the gateway did not mint.
        assert len(env.gateway.calls) == 1
        await _assert_no_dispatch(env, task_id)
        env.gateway.release.set()
    await _assert_no_dispatch(env, task_id)
    assert len(env.gateway.calls) == 1
    assert (await _intent(env, task_id)).status in {"held", "quarantined"}


async def test_cancel_before_claim_makes_no_gateway_call(permit_env):
    env = permit_env
    task_id = (await env.create()).task.task_id
    await env.cancel(task_id)
    await env.worker().run_once()
    assert not env.gateway.calls
    await _assert_no_dispatch(env, task_id)
    assert (await _intent(env, task_id)).status in {"cancelled", "quarantined"}


async def test_tampered_persisted_intent_is_not_sent(permit_env):
    env = permit_env
    task_id = (await env.create()).task.task_id
    async with env.factory.begin() as session:
        intent = await session.get(PermitIntent, task_id)
        substituted = deepcopy(intent.request_json)
        substituted["permit"]["subject_wallet_id"] = "different-wallet"
        intent.request_json = substituted
    await env.worker().run_once()
    assert not env.gateway.calls
    await _assert_no_dispatch(env, task_id)
    assert (await _intent(env, task_id)).status in {"held", "quarantined", "cancelled"}


async def test_dispatch_guard_refuses_queue_row_without_committed_permit(permit_env):
    env = permit_env
    task_id = (await env.create()).task.task_id
    # Simulate a corrupted/legacy queued row bypassing the new workflow.
    async with env.factory.begin() as session:
        await session.execute(update(Task).where(Task.task_id == task_id).values(state="queued"))
        await env.queue.enqueue(task_id, env.clock.now(), session=session)
    await env.worker().run_once()
    assert not env.gateway.calls
    assert env.provider.calls == 0
    async with env.factory() as session:
        task = await session.get(Task, task_id)
        assert task.permit_id is None
        assert task.state not in {"dispatched", "awaiting_worker", "completed"}


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "issuer_wallet_id",
        "subject_wallet_id",
        "scopes",
        "allowed_tools",
        "max_credits",
        "spent_credits",
        "expires_at",
        "revoked_at",
        "status",
        "signature",
        "key_id",
        "permit_id",
        "nonce",
        "gateway_binding",
        "intent_nonce",
        "close_error",
        "close_cancelled",
    ],
)
async def test_sdk_adapter_checks_gateway_permit_binding(monkeypatch, fault):
    from datetime import timedelta
    from types import SimpleNamespace

    import amw

    from slack_hub.permits import SdkPermitClient, gateway_fingerprint

    settings = hub_settings().model_copy(
        update={
            "amw_gateway_url": "https://gateway.example.invalid",
            "amw_issuer_wallet_id": "wal_test_issuer",
            "amw_subject_wallet_id": "wal_test_subject",
        }
    )
    intent = {
        "gateway_sha256": gateway_fingerprint(settings),
        "idempotency_key": "hub-task-test",
        "permit": {
            "issuer_wallet_id": settings.amw_issuer_wallet_id,
            "subject_wallet_id": settings.amw_subject_wallet_id,
            "max_credits": "5",
            "expires_at": (NOW + timedelta(seconds=60)).isoformat(),
            "scopes": ["slack-hub:dispatch", "billing:charge"],
            "allowed_tools": ["worker-bot"],
            "nonce": hashlib.sha256(b"hub-task-test").hexdigest(),
        },
    }
    if fault == "gateway_binding":
        intent["gateway_sha256"] = "f" * 64
    elif fault == "intent_nonce":
        intent["permit"]["nonce"] = "f" * 64

    calls = []
    closed = []

    class GatewayAdapter:
        def __init__(self, **kwargs):
            assert kwargs["base_url"] == settings.amw_gateway_url

        async def create_permit(self, request, *, idempotency_key):
            calls.append(idempotency_key)
            assert request.nonce == intent["permit"]["nonce"]
            scopes = list(request.scopes)
            if "billing:charge" not in scopes:
                scopes.append("billing:charge")
            payload = SimpleNamespace(
                issuer_wallet_id=request.issuer_wallet_id,
                subject_wallet_id=request.subject_wallet_id,
                scopes=scopes,
                allowed_tools=request.allowed_tools,
                max_credits=request.max_credits,
                spent_credits=Decimal("0"),
                expires_at=request.expires_at,
                revoked_at=None,
                status="active",
                signature="test-only-signature",
                key_id="test-only-key-id",
                permit_id="permit-0123456789abcdef",
                nonce=request.nonce,
            )
            mutations = {
                "issuer_wallet_id": "substitute",
                "subject_wallet_id": "substitute",
                "scopes": ["tool:admin"],
                "allowed_tools": ["substitute"],
                "max_credits": request.max_credits + 1,
                "spent_credits": Decimal("1"),
                "expires_at": request.expires_at + timedelta(seconds=1),
                "revoked_at": NOW,
                "status": "revoked",
                "signature": "",
                "key_id": "",
                "permit_id": "",
                "nonce": "b" * 64,
            }
            if fault in mutations:
                setattr(payload, fault, mutations[fault])
            return payload

        async def close(self):
            closed.append(True)
            if fault == "close_error":
                raise RuntimeError("sensitive transport cleanup details")
            if fault == "close_cancelled":
                raise asyncio.CancelledError

    monkeypatch.setattr(amw, "AgentMiddlewareClient", GatewayAdapter)
    adapter = SdkPermitClient(settings)

    if fault in {None, "close_error"}:
        assert await adapter.issue_intent(intent) == "permit-0123456789abcdef"
    elif fault == "close_cancelled":
        with pytest.raises(asyncio.CancelledError):
            await adapter.issue_intent(intent)
    else:
        with pytest.raises(ValueError):
            await adapter.issue_intent(intent)
    no_call = fault in {"gateway_binding", "intent_nonce"}
    assert calls == ([] if no_call else ["hub-task-test"])
    assert closed == ([] if no_call else [True])


async def test_nonce_is_unique_per_task_and_stable_on_replay(permit_env):
    env = permit_env
    a = (await env.create()).task.task_id
    b = (await env.create(key="different-task")).task.task_id
    repeated = await env.create()
    assert repeated.task.task_id == a
    first = await _intent(env, a)
    second = await _intent(env, b)
    nonce_a = first.request_json["permit"]["nonce"]
    nonce_b = second.request_json["permit"]["nonce"]
    assert nonce_a and nonce_b and nonce_a != nonce_b
    assert len(nonce_a) <= 64 and len(nonce_b) <= 64
    assert (await _intent(env, repeated.task.task_id)).request_json["permit"]["nonce"] == nonce_a


async def test_queue_failure_after_gateway_success_rolls_back_and_holds(permit_env, monkeypatch):
    env = permit_env
    task_id = (await env.create()).task.task_id
    enqueue = env.queue.enqueue

    async def fail_after_enqueue(*args, **kwargs):
        await enqueue(*args, **kwargs)
        raise RuntimeError("test rollback after gateway successful issuance")

    with monkeypatch.context() as patch:
        patch.setattr(env.queue, "enqueue", fail_after_enqueue)
        with pytest.raises(RuntimeError, match="test rollback"):
            await env.worker().run_once()

    await _assert_no_dispatch(env, task_id)
    assert len(env.gateway.calls) == len(env.gateway.minted) == 1
    # The claim was committed before I/O. A rollback of settlement cannot turn
    # it back into an unattempted request, even after a worker restart.
    env.clock.advance(31)
    await env.worker("restart").run_once()
    await _assert_no_dispatch(env, task_id)
    assert (await _intent(env, task_id)).status == "held"
    assert len(env.gateway.calls) == 1


async def test_independent_provider_work_continues_while_gateway_is_blocked(permit_env):
    env = permit_env
    a = (await env.create()).task.task_id
    await env.worker().run_permits_once()
    b = (await env.create(key="different-task")).task.task_id
    env.gateway.release.clear()
    env.gateway.entered.clear()

    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        group.create_task(env.worker().run_permits_once())
        await env.gateway.entered.wait()
        assert env.engine.pool.checkedout() == 0
        assert (await _intent(env, b)).status == "issuing"
        await env.worker("dispatch-worker").run_once(process_permits=False)
        assert env.provider.calls == 1
        async with env.factory() as session:
            task_a = await session.get(Task, a)
            task_b = await session.get(Task, b)
            assert task_a.state == "awaiting_worker" and task_a.permit_id
            assert task_b.permit_id is None and task_b.state == "received"
        env.gateway.release.set()
    await env.worker("dispatch-worker").run_once(process_permits=False)
    assert env.provider.calls == 2


async def test_mismatched_worker_tenant_is_denied_before_issuance(permit_env):
    env = permit_env
    env.settings.hub_worker_bots["worker-bot"].amw_tenant_id = "other-tenant"
    result = await env.create()
    if result.error is None:
        await env.worker().run_once()
    assert not env.gateway.calls
    await _assert_no_dispatch(env, result.task.task_id)


async def test_fastapi_runtime_keeps_dispatch_and_permit_loops_independent(permit_env):
    from slack_hub.app import AppDeps, create_app

    env = permit_env

    class SignallingProvider(FakeProvider):
        def __init__(self):
            super().__init__()
            self.called = asyncio.Event()

        async def run(self, task, turns):
            result = await super().run(task, turns)
            self.called.set()
            return result

    env.provider = SignallingProvider()
    authorized = (await env.create()).task.task_id
    await env.worker().run_permits_once()
    blocked = (await env.create(key="blocked")).task.task_id
    env.gateway.release.clear()
    env.gateway.entered.clear()
    env.settings.hub_run_dispatcher = True

    deps = AppDeps(
        settings=env.settings,
        session_factory=env.factory,
        ack_session_factory=env.factory,
        queue=env.queue,
        limiter=env.limiter,
        provider=env.provider,
        transcript=env.transcript,
        permits=env.gateway,
        clock=env.clock,
    )
    app = create_app(env.settings, deps)
    async with asyncio.timeout(15), app.router.lifespan_context(app):
        await env.gateway.entered.wait()
        await env.provider.called.wait()
        assert (await _intent(env, blocked)).status == "issuing"
        async with env.factory() as session:
            first = await session.get(Task, authorized)
            second = await session.get(Task, blocked)
            assert first.permit_id and second.permit_id is None
        assert len(env.gateway.calls) == 2 and env.provider.calls == 1
        # Allow the independent dispatch to settle and release its database
        # connection before cancelling the app lifespan, so this fault targets
        # the permit loop rather than an unrelated in-flight DB transaction.
        while True:
            async with env.factory() as session:
                post = await session.scalar(
                    select(TranscriptPost).where(TranscriptPost.task_id == authorized)
                )
                posted = post is not None and post.status == "posted"
            if posted and env.engine.pool.checkedout() == 0:
                break
            await asyncio.sleep(0.01)
        # End lifespan while the permit worker is blocked, like a process stop.
    env.gateway.release.set()
    env.clock.advance(31)
    await env.worker("restart").run_once()
    assert (await _intent(env, blocked)).status == "held"
    assert len(env.gateway.calls) == 2 and env.provider.calls == 1


@pytest.mark.parametrize("permit_already_attached", [False, True])
async def test_tightened_approval_policy_blocks_existing_unapproved_task(
    permit_env, permit_already_attached
):
    env = permit_env
    task_id = (await env.create()).task.task_id
    if permit_already_attached:
        await env.worker().run_permits_once()
        assert (await _intent(env, task_id)).status == "issued"
    env.settings.hub_worker_bots["worker-bot"].requires_approval = True
    await env.worker().run_once()
    assert env.provider.calls == 0
    async with env.factory() as session:
        task = await session.get(Task, task_id)
        assert task.approved_by_user_id is None
        assert task.state not in {"dispatched", "awaiting_worker", "completed"}
    if not permit_already_attached:
        assert not env.gateway.calls
        await _assert_no_dispatch(env, task_id)


async def test_approval_authority_removed_after_issuance_blocks_dispatch(permit_env):
    env = permit_env
    task_id = (await env.create(approval=True)).task.task_id
    await env.approve(task_id)
    await env.worker().run_permits_once()
    assert (await _intent(env, task_id)).status == "issued"
    env.settings.hub_approvers["T_TEST"] = []
    await env.worker().run_once()
    assert env.provider.calls == 0
    async with env.factory() as session:
        task = await session.get(Task, task_id)
        assert task.state not in {"dispatched", "awaiting_worker", "completed"}


@pytest.mark.parametrize("loss_after_mint", [False, True])
async def test_changed_issuer_cannot_mint_in_a_new_idempotency_namespace(
    permit_env, loss_after_mint
):
    env = permit_env

    # The gateway scopes its idempotency record by issuer wallet, endpoint,
    # and key. A same-key request under a different issuer is a fresh effect.
    class WalletScopedGateway(ControlledGateway):
        def __init__(self):
            super().__init__()
            self.authoritative_issuances = set()

        async def issue_intent(self, request_json):
            self.authoritative_issuances.add(
                (request_json["permit"]["issuer_wallet_id"], request_json["idempotency_key"])
            )
            return await super().issue_intent(request_json)

    env.gateway = WalletScopedGateway()
    task_id = (await env.create()).task.task_id
    original = (await _intent(env, task_id)).request_json["permit"]["issuer_wallet_id"]
    if loss_after_mint:
        env.gateway.lose_response = True
        await env.worker().run_once()
        assert (await _intent(env, task_id)).status == "held"
        assert env.gateway.authoritative_issuances == {(original, f"hub-task-{task_id}")}
    env.settings.amw_issuer_wallet_id = "replacement-issuer"
    env.settings.amw_subject_wallet_id = "replacement-subject"
    env.gateway.lose_response = False
    env.clock.advance(31)
    for _ in range(3):
        await env.worker("restart").run_once()
    await _assert_no_dispatch(env, task_id)
    assert len(env.gateway.calls) == int(loss_after_mint)
    assert len(env.gateway.authoritative_issuances) == int(loss_after_mint)
    intent = await _intent(env, task_id)
    assert intent.request_json["permit"]["issuer_wallet_id"] == original
    assert intent.status in {"held", "cancelled", "quarantined"}


async def test_requester_revocation_before_claim_prevents_permit_side_effect(permit_env):
    env = permit_env
    task_id = (await env.create()).task.task_id
    env.settings.hub_allowed_requesters["T_TEST"] = []
    await env.worker().run_once()
    assert not env.gateway.calls
    await _assert_no_dispatch(env, task_id)


@pytest.mark.parametrize("close_fails", [False, True])
@pytest.mark.parametrize(
    "fault", ["wrong_nonce", "sdk_parse_error", "invalid_id", "invalid_id_matching_fields"]
)
async def test_mismatched_gateway_result_keeps_only_bounded_reconciliation_id(
    permit_env, monkeypatch, fault, close_fails
):
    from types import SimpleNamespace

    import amw

    from slack_hub.permits import SdkPermitClient

    env = permit_env
    known_id = "permit-0123456789abcdef"
    invalid_id = fault.startswith("invalid_id")
    suspect_id = "sensitive-not-a-gateway-id" if invalid_id else known_id
    calls = []

    class GatewayAdapter:
        def __init__(self, **kwargs):
            pass

        async def create_permit(self, request, *, idempotency_key):
            calls.append(idempotency_key)
            if fault == "sdk_parse_error":
                raise amw.APIError(
                    "invalid_permit_response: missing nonce",
                    payload={"permit_id": known_id, "nonce": None, "secret": "do-not-persist"},
                )
            return SimpleNamespace(
                permit_id=suspect_id,
                signature="test-only-signature",
                key_id="test-only-key-id",
                status="active",
                revoked_at=None,
                issuer_wallet_id=request.issuer_wallet_id,
                subject_wallet_id=request.subject_wallet_id,
                scopes=request.scopes,
                allowed_tools=request.allowed_tools,
                nonce=request.nonce if fault == "invalid_id_matching_fields" else "wrong-nonce",
                max_credits=request.max_credits,
                spent_credits=Decimal("0"),
                expires_at=request.expires_at,
            )

        async def close(self):
            if close_fails:
                raise RuntimeError("transport cleanup exception with sensitive details")

    monkeypatch.setattr(amw, "AgentMiddlewareClient", GatewayAdapter)
    env.gateway = SdkPermitClient(env.settings)
    task_id = (await env.create()).task.task_id
    await env.worker().run_once()
    await _assert_no_dispatch(env, task_id)
    intent = await _intent(env, task_id)
    expected = None if invalid_id else known_id
    assert intent.permit_id == expected
    assert intent.last_error_code == "permit_response_mismatch"
    assert intent.status == ("quarantined" if expected else "held")
    async with env.factory() as session:
        for row in (await session.scalars(select(AuditEvent))).all():
            assert "do-not-persist" not in str(row.details)
            assert "sensitive-not-a-gateway-id" not in str(row.details)
    env.clock.advance(31)
    await env.worker("restart").run_once()
    assert len(calls) == 1
    await _assert_no_dispatch(env, task_id)


def _advance_during_authorization_lock(env, monkeypatch, entity, seconds, *, after_issuance=False):
    """Inject a clock advance just after a lock-bearing DB operation returns."""
    original_get = AsyncSession.get
    original_scalar = AsyncSession.scalar
    advanced = []

    def advance(selected_entity):
        if selected_entity is entity and not advanced and (not after_issuance or env.gateway.calls):
            env.clock.advance(seconds)
            advanced.append(True)

    async def get(session, requested_entity, *args, **kwargs):
        row = await original_get(session, requested_entity, *args, **kwargs)
        if kwargs.get("with_for_update"):
            advance(requested_entity)
        return row

    async def scalar(session, query, *args, **kwargs):
        row = await original_scalar(session, query, *args, **kwargs)
        if getattr(query, "_for_update_arg", None) is not None:
            descriptions = getattr(query, "column_descriptions", [])
            if descriptions:
                advance(descriptions[0].get("entity"))
        return row

    monkeypatch.setattr(AsyncSession, "get", get)
    monkeypatch.setattr(AsyncSession, "scalar", scalar)
    return advanced


@pytest.mark.parametrize("entity", [Task, PermitIntent, Installation, Approval])
async def test_deadline_elapsed_while_acquiring_claim_authorization_locks(
    permit_env, monkeypatch, entity
):
    env = permit_env
    task_id = (await env.create(approval=True, ttl=5)).task.task_id
    await env.approve(task_id)
    advanced = _advance_during_authorization_lock(env, monkeypatch, entity, 5)
    await env.worker().run_permits_once()
    assert advanced
    assert not env.gateway.calls
    await _assert_no_dispatch(env, task_id)
    intent = await _intent(env, task_id)
    assert intent.status == "cancelled"
    assert intent.last_error_code == "deadline_exceeded"


@pytest.mark.parametrize("entity", [Task, PermitIntent, Installation, Approval])
@pytest.mark.parametrize("expiry", ["deadline", "claim"])
async def test_expiry_while_acquiring_settlement_authorization_locks(
    permit_env, monkeypatch, entity, expiry
):
    env = permit_env
    seconds = 5 if expiry == "deadline" else 30
    ttl = seconds if expiry == "deadline" else 3600
    task_id = (await env.create(approval=True, ttl=ttl)).task.task_id
    await env.approve(task_id)
    advanced = _advance_during_authorization_lock(
        env, monkeypatch, entity, seconds, after_issuance=True
    )
    await env.worker().run_permits_once()
    assert advanced
    await _assert_no_dispatch(env, task_id)
    intent = await _intent(env, task_id)
    assert intent.status == "quarantined"
    assert intent.permit_id == env.gateway.minted[intent.idempotency_key]
    assert intent.last_error_code == (
        "deadline_exceeded" if expiry == "deadline" else "permit_claim_expired"
    )


@pytest.mark.parametrize("entity", [PermitIntent, Installation, Approval])
async def test_dispatch_deadline_elapsed_during_authority_lock_wait(
    permit_env, monkeypatch, entity
):
    env = permit_env
    task_id = (await env.create(approval=True, ttl=5)).task.task_id
    await env.approve(task_id)
    await env.worker().run_permits_once()
    advanced = _advance_during_authorization_lock(env, monkeypatch, entity, 5)
    charged = []

    async def fail_if_called(*args, **kwargs):
        charged.append(True)
        raise AssertionError("expired task reached limiter")

    monkeypatch.setattr(env.limiter, "check_and_consume", fail_if_called)
    await env.worker().run_once(process_permits=False)
    assert advanced
    assert not charged and env.provider.calls == 0
    async with env.factory() as session:
        task = await session.get(Task, task_id)
        assert task.state == "expired"


@pytest.mark.parametrize("expiry", ["deadline", "claim"])
async def test_expiry_after_claim_commit_prevents_gateway_request(permit_env, monkeypatch, expiry):
    import slack_hub.permit_workflow as workflow

    env = permit_env
    seconds = 5 if expiry == "deadline" else 30
    ttl = seconds if expiry == "deadline" else 3600
    task_id = (await env.create(ttl=ttl)).task.task_id
    original_claim = workflow._claim

    async def delayed_claim(*args, **kwargs):
        result = await original_claim(*args, **kwargs)
        if result:
            env.clock.advance(seconds)
        return result

    monkeypatch.setattr(workflow, "_claim", delayed_claim)
    await env.worker().run_permits_once()
    assert not env.gateway.calls
    await _assert_no_dispatch(env, task_id)
    assert (await _intent(env, task_id)).status == "held"
