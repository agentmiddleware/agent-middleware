"""The two open questions BREAK-REPORT.md left on keyed billing charges.

One: the process stops after ``money.charge`` commits the debit and before the
reply is stored. The key must not stay in progress forever, because a caller
who is refused with 409 picks a new key and is charged a second time.

Two: ``IdempotencyService.complete`` let a later writer replace a reply that
was already stored, so a replay could return a different body from the one the
first caller received.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.db.database import get_session_factory
from app.db.models import IdempotencyRecordModel, LedgerEntryModel
from app.main import app
from app.routers import billing
from app.services.idempotency import IdempotencyService, get_idempotency_service
from sqlalchemy import func, select

pytestmark = pytest.mark.dormant

ENDPOINT = "/v1/billing/charge"


@pytest.fixture
def api_headers():
    return {"X-API-Key": "test-key"}


@pytest.fixture
async def client():
    # The simulated crash surfaces as an unhandled error. Answer 500 the way
    # the deployed server does instead of raising into the test.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _wallet(client, api_headers, name: str) -> str:
    sponsor = await client.post(
        "/v1/billing/wallets/sponsor",
        json={
            "sponsor_name": name,
            "email": f"{name}@t.com",
            "initial_credits": 10000,
        },
        headers=api_headers,
    )
    assert sponsor.status_code == 201, sponsor.text
    agent = await client.post(
        "/v1/billing/wallets/agent",
        json={
            "sponsor_wallet_id": sponsor.json()["wallet_id"],
            "agent_id": f"{name}-bot",
            "budget_credits": 5000,
        },
        headers=api_headers,
    )
    assert agent.status_code == 201, agent.text
    return agent.json()["wallet_id"]


async def _debits(wallet_id: str) -> list[LedgerEntryModel]:
    async with get_session_factory()() as session:
        return list(
            (
                await session.execute(
                    select(LedgerEntryModel).where(
                        LedgerEntryModel.wallet_id == wallet_id,
                        LedgerEntryModel.action == "debit",
                    )
                )
            )
            .scalars()
            .all()
        )


async def _record(wallet_id: str, key: str) -> IdempotencyRecordModel:
    async with get_session_factory()() as session:
        return (
            await session.execute(
                select(IdempotencyRecordModel).where(
                    IdempotencyRecordModel.wallet_id == wallet_id,
                    IdempotencyRecordModel.endpoint == ENDPOINT,
                    IdempotencyRecordModel.idempotency_key == key,
                )
            )
        ).scalar_one()


async def _record_count(wallet_id: str) -> int:
    async with get_session_factory()() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(IdempotencyRecordModel)
                    .where(IdempotencyRecordModel.wallet_id == wallet_id)
                )
            ).scalar_one()
        )


def _stop_before_the_reply_is_stored(monkeypatch) -> list[str]:
    """Make the first reply write for a charge fail, as a crash would."""
    real_complete = IdempotencyService.complete
    stopped: list[str] = []

    async def complete(self, **kwargs):
        if kwargs.get("endpoint") == ENDPOINT and not stopped:
            stopped.append(kwargs["idempotency_key"])
            raise RuntimeError("process stopped before the reply was stored")
        return await real_complete(self, **kwargs)

    monkeypatch.setattr(IdempotencyService, "complete", complete)
    return stopped


def _stop_before_the_audit_write(monkeypatch) -> list[str]:
    """Make the first success audit write fail, right after the debit."""
    real_record = billing._record_billing_governance
    stopped: list[str] = []

    async def record(**kwargs):
        if kwargs.get("ok", True) and not stopped:
            stopped.append(kwargs["event"])
            raise RuntimeError("process stopped before the audit write")
        return await real_record(**kwargs)

    monkeypatch.setattr(billing, "_record_billing_governance", record)
    return stopped


# --- Crash after the debit, before the stored reply ---


@pytest.mark.parametrize(
    "stop", [_stop_before_the_reply_is_stored, _stop_before_the_audit_write]
)
async def test_same_key_retry_replays_the_committed_charge(
    client, api_headers, clean_database, monkeypatch, stop
):
    wallet_id = await _wallet(client, api_headers, "crash-retry")
    url = f"{ENDPOINT}?wallet_id={wallet_id}&service=iot_bridge&units=10"
    headers = {**api_headers, "Idempotency-Key": "crash-retry-key"}
    stopped = stop(monkeypatch)

    first = await client.post(url, headers=headers)
    assert len(stopped) == 1
    assert first.status_code == 500, first.text
    debits = await _debits(wallet_id)
    assert len(debits) == 1

    retry = await client.post(url, headers=headers)
    again = await client.post(url, headers=headers)

    assert retry.status_code == 200, retry.text
    assert retry.json()["entry_id"] == debits[0].entry_id
    assert retry.json()["amount_exact"] == str(debits[0].amount)
    assert retry.json()["balance_after_exact"] == str(debits[0].balance_after)
    assert again.status_code == 200, again.text
    assert again.json() == retry.json()
    assert len(await _debits(wallet_id)) == 1


async def test_the_debit_is_linked_to_its_key_in_the_same_commit(
    client, api_headers, clean_database, monkeypatch
):
    """The link is what makes the crash recoverable, so it cannot lag the debit."""
    wallet_id = await _wallet(client, api_headers, "crash-link")
    url = f"{ENDPOINT}?wallet_id={wallet_id}&service=iot_bridge&units=10"
    headers = {**api_headers, "Idempotency-Key": "crash-link-key"}
    _stop_before_the_audit_write(monkeypatch)

    first = await client.post(url, headers=headers)

    assert first.status_code == 500, first.text
    record = await _record(wallet_id, "crash-link-key")
    debits = await _debits(wallet_id)
    assert len(debits) == 1
    assert record.response_json is None
    assert record.ledger_entry_id == debits[0].entry_id
    assert debits[0].operation_key == record.record_id


async def test_sweeper_completes_the_charged_key_without_a_retry(
    client, api_headers, clean_database, monkeypatch
):
    wallet_id = await _wallet(client, api_headers, "crash-sweep")
    url = f"{ENDPOINT}?wallet_id={wallet_id}&service=iot_bridge&units=10"
    headers = {**api_headers, "Idempotency-Key": "crash-sweep-key"}
    _stop_before_the_reply_is_stored(monkeypatch)

    first = await client.post(url, headers=headers)
    assert first.status_code == 500, first.text

    repaired, needs_review = await get_idempotency_service().reconcile_stuck_records(
        idle_seconds=0
    )

    assert (repaired, needs_review) == (1, 0)
    debits = await _debits(wallet_id)
    assert len(debits) == 1
    record = await _record(wallet_id, "crash-sweep-key")
    assert record.response_reference == debits[0].entry_id
    assert record.status_code == 200
    retry = await client.post(url, headers=headers)
    assert retry.status_code == 200, retry.text
    assert retry.json()["entry_id"] == debits[0].entry_id
    assert len(await _debits(wallet_id)) == 1
    # A second pass has nothing left to repair or to flag.
    assert await get_idempotency_service().reconcile_stuck_records(idle_seconds=0) == (
        0,
        0,
    )


async def test_recovered_key_still_refuses_a_different_request(
    client, api_headers, clean_database, monkeypatch
):
    wallet_id = await _wallet(client, api_headers, "crash-reuse")
    headers = {**api_headers, "Idempotency-Key": "crash-reuse-key"}
    _stop_before_the_reply_is_stored(monkeypatch)

    first = await client.post(
        f"{ENDPOINT}?wallet_id={wallet_id}&service=iot_bridge&units=10",
        headers=headers,
    )
    assert first.status_code == 500, first.text
    other = await client.post(
        f"{ENDPOINT}?wallet_id={wallet_id}&service=iot_bridge&units=11",
        headers=headers,
    )

    assert other.status_code == 409, other.text
    assert other.json()["detail"]["error"] == "idempotency_key_reused"
    assert len(await _debits(wallet_id)) == 1


async def test_keyed_charge_denials_still_replay(client, api_headers, clean_database):
    """The keyed debit path must keep answering 402 and replaying it."""
    wallet_id = await _wallet(client, api_headers, "crash-denial")
    url = f"{ENDPOINT}?wallet_id={wallet_id}&service=iot_bridge&units=100000000"
    headers = {**api_headers, "Idempotency-Key": "crash-denial-key"}

    first = await client.post(url, headers=headers)
    second = await client.post(url, headers=headers)

    assert first.status_code == 402, first.text
    assert second.status_code == 402, second.text
    assert second.json() == first.json()
    assert await _debits(wallet_id) == []
    assert await _record_count(wallet_id) == 1


# --- A later writer must not replace a stored reply ---


async def test_a_later_writer_cannot_replace_the_stored_reply(
    client, api_headers, clean_database
):
    wallet_id = await _wallet(client, api_headers, "first-writer")
    url = f"{ENDPOINT}?wallet_id={wallet_id}&service=iot_bridge&units=10"
    headers = {**api_headers, "Idempotency-Key": "first-writer-key"}

    first = await client.post(url, headers=headers)
    assert first.status_code == 200, first.text
    # A second, separate charge gives a real reply body that belongs to a
    # different debit. Writing it under the first key is the overwrite.
    unrelated = await client.post(url, headers=api_headers)
    assert unrelated.status_code == 200, unrelated.text
    assert unrelated.json()["entry_id"] != first.json()["entry_id"]

    await get_idempotency_service().complete(
        wallet_id=wallet_id,
        endpoint=ENDPOINT,
        idempotency_key="first-writer-key",
        response_reference=unrelated.json()["entry_id"],
        response_json=unrelated.json(),
        status_code=200,
    )

    replay = await client.post(url, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()
    record = await _record(wallet_id, "first-writer-key")
    assert record.response_reference == first.json()["entry_id"]


async def test_a_later_writer_cannot_change_the_stored_status(
    client, api_headers, clean_database
):
    wallet_id = await _wallet(client, api_headers, "first-status")
    url = f"{ENDPOINT}?wallet_id={wallet_id}&service=iot_bridge&units=100000000"
    headers = {**api_headers, "Idempotency-Key": "first-status-key"}

    denied = await client.post(url, headers=headers)
    assert denied.status_code == 402, denied.text
    paid = await client.post(
        f"{ENDPOINT}?wallet_id={wallet_id}&service=iot_bridge&units=10",
        headers=api_headers,
    )
    assert paid.status_code == 200, paid.text

    await get_idempotency_service().complete(
        wallet_id=wallet_id,
        endpoint=ENDPOINT,
        idempotency_key="first-status-key",
        response_reference=paid.json()["entry_id"],
        response_json=paid.json(),
        status_code=200,
    )

    replay = await client.post(url, headers=headers)
    assert replay.status_code == 402, replay.text
    assert replay.json() == denied.json()


@pytest.mark.parametrize("empty", [None, {}])
async def test_an_empty_completion_leaves_the_key_open_for_its_reply(
    client, api_headers, clean_database, monkeypatch, empty
):
    """A call with no body stores no reply, so the real one is still the first."""
    wallet_id = await _wallet(client, api_headers, "empty-first")
    url = f"{ENDPOINT}?wallet_id={wallet_id}&service=iot_bridge&units=10"
    headers = {**api_headers, "Idempotency-Key": "empty-first-key"}
    real_complete = IdempotencyService.complete
    open_after_empty: list[bool] = []

    async def complete(self, **kwargs):
        if kwargs.get("endpoint") == ENDPOINT and not open_after_empty:
            # The injected fault: an empty completion lands before the reply.
            await real_complete(
                self,
                **{**kwargs, "response_reference": None, "response_json": empty},
            )
            record = await _record(wallet_id, "empty-first-key")
            open_after_empty.append(record.response_json is None)
        return await real_complete(self, **kwargs)

    monkeypatch.setattr(IdempotencyService, "complete", complete)

    first = await client.post(url, headers=headers)
    replay = await client.post(url, headers=headers)

    assert first.status_code == 200, first.text
    assert open_after_empty == [True]
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()
    record = await _record(wallet_id, "empty-first-key")
    assert record.response_reference == first.json()["entry_id"]
    assert len(await _debits(wallet_id)) == 1
