"""Request-key idempotency and captured balances in the simulated downstream.

Both are opt-in. The default tool, which every other scenario compares the
gateway against, keeps deduplicating on the business operation_id forever.
"""

from __future__ import annotations

import httpx
import pytest

from failure_lab.effect_ledger import (
    CapturedAmountExceededError,
    EffectLedger,
    NativeConflictError,
)
from failure_lab.faults import FaultInjector
from failure_lab.refund_tool import (
    NATIVE_SCOPE_OPERATION_ID,
    NATIVE_SCOPE_REQUEST_KEY,
    RefundRequest,
    SimulatedRefundService,
    build_downstream_app,
)


def _service(tmp_path, *, native: bool = True) -> SimulatedRefundService:
    return SimulatedRefundService(
        EffectLedger(tmp_path / "effects.db"),
        native_idempotency=native,
        configuration="test",
    )


def _refund(operation_id: str = "refund:pay_1", amount: int = 5000) -> RefundRequest:
    return RefundRequest(
        operation_id=operation_id,
        customer_id="cus_1",
        payment_id="pay_1",
        amount=amount,
    )


def test_the_default_scope_is_the_best_case_operation_id(tmp_path):
    """Unchanged behaviour: a new key for the same operation_id is a replay."""
    service = _service(tmp_path)
    assert service.native_scope == NATIVE_SCOPE_OPERATION_ID
    first = service.execute(_refund(), request_id="r1", idempotency_key="k1")
    again = service.execute(_refund(), request_id="r2", idempotency_key="k2")
    assert not first.replayed and again.replayed
    assert service.ledger.execution_count() == 1


def test_request_key_scope_dedupes_on_the_forwarded_key(tmp_path):
    service = _service(tmp_path)
    service.shape_like_provider(native_scope=NATIVE_SCOPE_REQUEST_KEY)

    first = service.execute(_refund(), request_id="r1", idempotency_key="k1")
    replay = service.execute(_refund(), request_id="r2", idempotency_key="k1")
    assert not first.replayed and replay.replayed
    assert replay.refund_id == first.refund_id
    assert service.ledger.execution_count() == 1

    # A new key for the same operation is a new request to a provider.
    second = service.execute(_refund(), request_id="r3", idempotency_key="k2")
    assert not second.replayed
    assert service.ledger.execution_count() == 2

    # The same key with a changed payload is refused, as Stripe documents.
    with pytest.raises(NativeConflictError) as refused:
        service.execute(_refund(amount=4000), request_id="r4", idempotency_key="k1")
    assert refused.value.code == "idempotency_key_reused_with_different_payload"
    assert service.ledger.execution_count() == 2


def test_request_key_scope_without_a_key_does_not_dedupe(tmp_path):
    service = _service(tmp_path)
    service.shape_like_provider(native_scope=NATIVE_SCOPE_REQUEST_KEY)
    service.execute(_refund(), request_id="r1", idempotency_key="")
    service.execute(_refund(), request_id="r2", idempotency_key="")
    assert service.ledger.execution_count() == 2


def test_the_naive_tool_ignores_the_scope(tmp_path):
    service = _service(tmp_path, native=False)
    service.shape_like_provider(native_scope=NATIVE_SCOPE_REQUEST_KEY)
    service.execute(_refund(), request_id="r1", idempotency_key="k1")
    service.execute(_refund(), request_id="r2", idempotency_key="k1")
    assert service.ledger.execution_count() == 2


def test_the_captured_amount_caps_refunds_across_operations(tmp_path):
    service = _service(tmp_path, native=False)
    service.shape_like_provider(captured_amounts={"pay_1": 10_000})

    service.execute(_refund("refund:a"), request_id="r1", idempotency_key="k1")
    service.execute(_refund("refund:b"), request_id="r2", idempotency_key="k2")
    with pytest.raises(CapturedAmountExceededError) as refused:
        service.execute(_refund("refund:c", 1), request_id="r3", idempotency_key="k3")
    assert refused.value.code == "refund_exceeds_unrefunded_amount"
    assert (refused.value.captured, refused.value.refunded) == (10_000, 10_000)
    assert service.ledger.execution_count() == 2

    # Another payment is not capped.
    other = RefundRequest(
        operation_id="refund:d", customer_id="cus_1", payment_id="pay_2", amount=1
    )
    service.execute(other, request_id="r4", idempotency_key="k4")
    assert service.ledger.execution_count() == 3


def test_a_replay_is_answered_before_the_balance_is_checked(tmp_path):
    """A processor returns the stored result for a repeated key, even at zero."""
    service = _service(tmp_path)
    service.shape_like_provider(
        native_scope=NATIVE_SCOPE_REQUEST_KEY, captured_amounts={"pay_1": 5000}
    )
    first = service.execute(_refund(), request_id="r1", idempotency_key="k1")
    replay = service.execute(_refund(), request_id="r2", idempotency_key="k1")
    assert replay.replayed and replay.refund_id == first.refund_id
    with pytest.raises(CapturedAmountExceededError):
        service.execute(_refund(), request_id="r3", idempotency_key="k2")
    assert service.ledger.execution_count() == 1


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"native_scope": "payment_id"}, "unknown native_scope"),
        ({"captured_amounts": {"pay_1": 0}}, "must be > 0"),
        ({"captured_amounts": {"pay_1": True}}, "must be > 0"),
        ({"captured_amounts": {"pay_1": "10000"}}, "must be > 0"),
    ],
)
def test_a_bad_shape_fails_loudly_instead_of_keeping_the_best_case(
    tmp_path, kwargs, message
):
    service = _service(tmp_path)
    with pytest.raises(ValueError, match=message):
        service.shape_like_provider(**kwargs)
    assert service.native_scope == NATIVE_SCOPE_OPERATION_ID
    assert service.captured_amounts == {}


@pytest.mark.anyio
async def test_the_rest_route_reports_an_exceeded_balance_as_a_400(tmp_path):
    service = _service(tmp_path, native=False)
    service.shape_like_provider(captured_amounts={"pay_1": 5000})
    downstream = build_downstream_app(
        service,
        FaultInjector(),
        bearer_token="bearer-token-value",
        control_token="control-token-value",
    )
    async with downstream.lifespan():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=downstream.asgi),
            base_url="http://localhost",
            headers={"Authorization": "Bearer bearer-token-value"},
        ) as client:
            body = _refund().as_dict()
            ok = await client.post(
                "/refunds", json=body, headers={"Idempotency-Key": "k1"}
            )
            over = await client.post(
                "/refunds", json=body, headers={"Idempotency-Key": "k2"}
            )
    assert ok.status_code == 201
    assert over.status_code == 400
    assert over.json() == {"error": "refund_exceeds_unrefunded_amount"}
    assert service.ledger.execution_count() == 1


@pytest.mark.anyio
async def test_the_rest_route_replays_a_repeated_key_under_request_key_scope(
    tmp_path,
):
    """The scope takes effect through the real route, not just the attribute."""
    service = _service(tmp_path)
    service.shape_like_provider(native_scope=NATIVE_SCOPE_REQUEST_KEY)
    downstream = build_downstream_app(
        service,
        FaultInjector(),
        bearer_token="bearer-token-value",
        control_token="control-token-value",
    )
    async with downstream.lifespan():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=downstream.asgi),
            base_url="http://localhost",
            headers={"Authorization": "Bearer bearer-token-value"},
        ) as client:
            body = _refund().as_dict()
            first = await client.post(
                "/refunds", json=body, headers={"Idempotency-Key": "k1"}
            )
            again = await client.post(
                "/refunds", json=body, headers={"Idempotency-Key": "k1"}
            )
            assert service.ledger.execution_count() == 1
            new_key = await client.post(
                "/refunds", json=body, headers={"Idempotency-Key": "k2"}
            )
    assert first.status_code == again.status_code == new_key.status_code == 201
    assert first.json()["replayed"] is False
    assert again.json()["replayed"] is True
    assert again.json()["refund_id"] == first.json()["refund_id"]
    assert new_key.json()["replayed"] is False
    assert service.ledger.execution_count() == 2
