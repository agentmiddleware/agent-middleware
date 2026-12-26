"""Admin status is aggregate-only and follows durable pilot transitions."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.core.config import DuplicateGuardMode, get_settings
from app.services import mcp_dispatch_attempts, outcomes, pilot_metrics, transparency
from tests.test_intent_binding import _invoke, pilot as pilot
from tests.test_mcp_dispatch_reconciliation import _seed_attempt, client as client
from tests.test_outcomes import (
    case as case,
    _dispatch,
    _install_stripe_observer,
    _provider_evidence,
    _refund,
)
from tests import test_tool_diagnostics
from tests.test_transparency import _deny
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet

# Keep asyncpg connections on the session loop that created the shared pool.
pytestmark = pytest.mark.asyncio(loop_scope="session")
tool_pilot = test_tool_diagnostics.pilot
STATUS = "/v1/pilot/status"


async def _admin_status(client):
    response = await client.get(STATUS, headers=BOOTSTRAP_HEADERS)
    assert response.status_code == 200, response.text
    report = response.json()
    # No payload, labels, credentials or identifiers, even when the DB is populated.
    assert set(report) == {
        "outcomes",
        "dispatches",
        "transparency",
        "duplicate_refusals",
    }
    for group in report.values():
        assert all(v is None or type(v) is int and v >= 0 for v in group.values())
    return report


async def test_admin_gate_and_disabled_status(client, clean_database, monkeypatch):
    settings = get_settings()
    gates = {
        "MCP_RELEASE_EFFECT_FREE_DENIALS": False,
        "OUTCOMES_ENABLED": False,
        "TRANSPARENCY_ENABLED": False,
        "MCP_INTENT_POLICIES": {},
    }
    for name, off in gates.items():
        monkeypatch.setattr(settings, name, off)
    assert (await client.get(STATUS, headers=BOOTSTRAP_HEADERS)).status_code == 404
    tenant = await provision_agent_wallet(client)
    for name, off in gates.items():
        monkeypatch.setattr(
            settings, name, {uuid4().hex: {}} if name == "MCP_INTENT_POLICIES" else True
        )
        report = await _admin_status(client)
        dispatches = report["dispatches"]
        assert dispatches.pop("active_idle_seconds") == 11_430
        assert dispatches.pop("terminal_idle_seconds") == 300
        assert all(v in (0, None) for group in report.values() for v in group.values())
        assert (
            await client.get(STATUS, headers=tenant["agent_headers"])
        ).status_code == 403
        assert (await client.get(STATUS)).status_code in (401, 403)
        monkeypatch.setattr(settings, name, off)


async def test_duplicate_enforcement_alone_exposes_admin_totals(
    tool_pilot, monkeypatch
):
    client, agent, executor, body = tool_pilot
    settings = get_settings()
    monkeypatch.setattr(settings, "MCP_RELEASE_EFFECT_FREE_DENIALS", False)
    monkeypatch.setattr(settings, "MCP_INTENT_POLICIES", {})
    monkeypatch.setattr(settings, "OUTCOMES_ENABLED", False)
    monkeypatch.setattr(settings, "TRANSPARENCY_ENABLED", False)
    for mode in (DuplicateGuardMode.OFF, DuplicateGuardMode.LOG):
        monkeypatch.setattr(settings, "MCP_UPSTREAM_DUPLICATE_GUARD", mode)
        assert (await client.get(STATUS, headers=BOOTSTRAP_HEADERS)).status_code == 404
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.ENFORCE
    )
    headers = agent["agent_headers"]
    assert (await client.get(STATUS, headers=headers)).status_code == 403
    assert (
        "result"
        in (await client.post("/mcp/messages", headers=headers, json=body)).json()
    )
    body["params"]["mcpContext"]["idempotency_key"] = uuid4().hex
    refused = await client.post("/mcp/messages", headers=headers, json=body)
    assert refused.json()["error"]["message"] == "duplicate_request_new_key"
    assert executor.dispatch_count == 1
    assert (await _admin_status(client))["duplicate_refusals"] == {
        "cross_key": 1,
        "intent": 0,
        "total": 1,
    }


async def test_latest_confirmed_mismatch_is_separate_from_unresolved(case, client):
    _install_stripe_observer(
        case, [{**_refund(case), "amount": case["args"]["amount"] + 1}]
    )
    signed = await client.post(
        case["post"], headers=case["headers"], json=_provider_evidence(case)
    )
    assert signed.json()["outcome"] == "confirmed_success"
    assert (await _admin_status(client))["outcomes"]["confirmed_mismatches"] == 0
    assert await outcomes.reconcile_outcomes() == 1
    assert (await _admin_status(client))["outcomes"] == {
        "open": 0,
        "unresolved": 0,
        "review_required": 0,
        "confirmed_mismatches": 1,
        "past_observation_window": 0,
    }


async def test_observation_window_and_late_proof(case, client, monkeypatch):
    async def counts():
        return (await _admin_status(client))["outcomes"]

    assert await counts() == {
        "open": 1,
        "unresolved": 1,
        "review_required": 0,
        "confirmed_mismatches": 0,
        "past_observation_window": 0,
    }
    assert await outcomes.reconcile_outcomes() == 1
    deadline = case["row"].receipt.created_at + outcomes.OBSERVATION_WINDOW
    monkeypatch.setattr(pilot_metrics, "utc_now", lambda: deadline)
    monkeypatch.setattr(outcomes, "utc_now", lambda: deadline)
    assert (await counts())["past_observation_window"] == 1
    assert await outcomes.reconcile_outcomes() == 1
    assert await counts() == {
        "open": 0,
        "unresolved": 0,
        "review_required": 1,
        "confirmed_mismatches": 0,
        "past_observation_window": 0,
    }
    late = await client.post(
        case["post"], headers=case["headers"], json=_provider_evidence(case)
    )
    assert late.status_code == 200, late.text
    assert not any((await counts()).values())


async def test_signed_success_awaiting_api_is_open_but_resolved(case, client):
    _install_stripe_observer(case, [])
    signed = await client.post(
        case["post"], headers=case["headers"], json=_provider_evidence(case)
    )
    assert signed.status_code == 200, signed.text
    assert (await _admin_status(client))["outcomes"] == {
        "open": 1,
        "unresolved": 0,
        "review_required": 0,
        "confirmed_mismatches": 0,
        "past_observation_window": 0,
    }


async def test_dispatch_backlog_uses_reconciliation_cutoffs(
    client, clean_database, monkeypatch
):
    await _seed_attempt(client, suffix=uuid4().hex, state="dispatched")
    await _seed_attempt(
        client, suffix=uuid4().hex, state="succeeded", result_payload={"content": []}
    )
    current = (await pilot_metrics.pilot_status())["dispatches"]
    assert current["unfinalized_terminal"] == current["overdue"] == 1
    assert current["stale_active"] == 0
    future = mcp_dispatch_attempts.utc_now() + timedelta(days=1)
    monkeypatch.setattr(mcp_dispatch_attempts, "utc_now", lambda: future)
    later = (await pilot_metrics.pilot_status())["dispatches"]
    assert later["overdue"] == 2
    assert later["stale_active"] == 1


async def test_lifetime_duplicate_refusal_counts(tool_pilot, pilot):
    http, agent, executor, body = tool_pilot
    success = await http.post(
        "/mcp/messages", headers=agent["agent_headers"], json=body
    )
    assert "result" in success.json(), success.text
    body["params"]["mcpContext"]["idempotency_key"] = uuid4().hex
    refused = await http.post(
        "/mcp/messages", headers=agent["agent_headers"], json=body
    )
    assert refused.json()["error"]["message"] == "duplicate_request_new_key"
    assert executor.dispatch_count == 1
    first, second = await pilot.issue(http), await pilot.issue(http)
    assert "result" in await _invoke(http, first)
    assert (await _invoke(http, second))["error"]["message"] == "intent_already_used"
    assert (await _admin_status(http))["duplicate_refusals"] == {
        "cross_key": 1,
        "intent": 1,
        "total": 2,
    }


async def test_elapsed_batches_and_unattested_backlog(
    client, clean_database, monkeypatch
):
    agent = await provision_agent_wallet(client)
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    period = transparency.current_period()
    seconds = transparency.BATCH_SECONDS
    monkeypatch.setattr(transparency, "current_period", lambda: period - 2 * seconds)
    await _deny(agent["agent_wallet_id"])
    monkeypatch.setattr(transparency, "current_period", lambda: period)
    moment = datetime.fromtimestamp(period + 1, timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr(pilot_metrics, "utc_now", lambda: moment)
    before = (await _admin_status(client))["transparency"]
    assert before == {
        "overdue_batches": 2,
        "oldest_unsealed_lag_seconds": seconds + 1,
        "latest_checkpoint_age_seconds": None,
        "unattested_checkpoints": 0,
    }
    assert await transparency.seal_due_batches() == 2
    after = (await _admin_status(client))["transparency"]
    assert after == {
        "overdue_batches": 0,
        "oldest_unsealed_lag_seconds": 0,
        "latest_checkpoint_age_seconds": 1,
        "unattested_checkpoints": 2,
    }


async def test_report_first_confirmation_survives_late_duplicate(
    case, client, monkeypatch
):
    monkeypatch.setattr(get_settings(), "OUTCOME_RECHECK_SUCCESSES", True)
    issued = case["row"].receipt.created_at
    report = await pilot_metrics._read_only_report()
    assert report == {
        "receipts": 1,
        "confirmed": 0,
        "unresolved": 1,
        "mean_first_confirmation_ms": None,
        "ever_mismatched": 0,
        "duplicate_readbacks": 0,
    }
    visible = [_refund(case)]
    requests = _install_stripe_observer(case, visible)
    monkeypatch.setattr(outcomes, "utc_now", lambda: issued + timedelta(seconds=2))
    assert await outcomes.reconcile_outcomes() == 1
    status = (await _admin_status(client))["outcomes"]
    assert status["open"] == 1
    assert status["unresolved"] == 0
    report = await pilot_metrics._read_only_report()
    assert report["confirmed"] == 1
    assert report["mean_first_confirmation_ms"] == 2000
    assert report["duplicate_readbacks"] == 0

    visible.append({**visible[0], "id": "re_" + uuid4().hex})
    monkeypatch.setattr(outcomes, "utc_now", lambda: issued + timedelta(minutes=3))
    assert await outcomes.reconcile_outcomes() == 1
    assert (await _admin_status(client))["outcomes"]["open"] == 0
    assert await pilot_metrics._read_only_report() == {
        **report,
        "duplicate_readbacks": 1,
        "ever_mismatched": 1,
    }
    assert len(requests) == 4


async def test_report_excludes_agent_claims_and_differentiates_amount(
    case, client, monkeypatch
):
    submitted = await client.post(
        case["post"], headers=case["headers"], json=case["evidence"]
    )
    assert submitted.status_code == 200
    assert (await pilot_metrics._read_only_report())["unresolved"] == 1
    _install_stripe_observer(
        case, [{**_refund(case), "amount": case["args"]["amount"] + 1}]
    )
    issued = case["row"].receipt.created_at
    monkeypatch.setattr(outcomes, "utc_now", lambda: issued + timedelta(seconds=30))
    assert await outcomes.reconcile_outcomes() == 1
    report = await pilot_metrics._read_only_report()
    assert report["ever_mismatched"] == 1
    assert report["duplicate_readbacks"] == 0
    assert report["mean_first_confirmation_ms"] == 30000


async def test_report_never_creates_an_absent_database(tmp_path, monkeypatch):
    target = tmp_path / "missing.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{target}")
    with pytest.raises(FileNotFoundError):
        await pilot_metrics._read_only_report()
    assert not target.exists()


async def test_report_average_uses_only_resolved_receipts(case, client, monkeypatch):
    # The primary fixture remains unobserved to exercise the outer join.
    for seconds in (10, 20):
        async with _dispatch(client, monkeypatch) as other:
            recorded = other["row"].receipt.created_at + timedelta(seconds=seconds)
            monkeypatch.setattr(outcomes, "utc_now", lambda now=recorded: now)
            response = await client.post(
                other["post"], headers=other["headers"], json=_provider_evidence(other)
            )
            assert response.status_code == 200
            assert response.json()["observation_trust"] == "provider_signed"
    assert await pilot_metrics._read_only_report() == {
        "receipts": 3,
        "confirmed": 2,
        "unresolved": 1,
        "mean_first_confirmation_ms": 15000,
        "ever_mismatched": 0,
        "duplicate_readbacks": 0,
    }


@pytest.mark.parametrize("case", ["delivery_uncertain"], indirect=True)
async def test_confirmation_clears_alert_without_changing_history(
    case, client, monkeypatch
):
    from unittest.mock import Mock

    import app.main as main
    from app.core.health import _check_upstream_mcp

    settings = get_settings()
    monkeypatch.setattr(settings, "MCP_UPSTREAM_ENABLED", True)
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_PUBLIC_TOOL_ID", case["row"].receipt.tool
    )
    log = Mock()
    monkeypatch.setattr(main, "logger", log)

    async def check_alert(expected):
        metrics = (await _check_upstream_mcp())["dispatch_metrics"]
        assert metrics["state_counts"] == {"delivery_uncertain": 1}
        assert metrics["uncertainty_count"] == expected
        log.reset_mock()
        successes = {}
        await main._cleanup_pass(successes)
        assert successes["dispatch_metrics"]
        assert [
            call.kwargs["delivery_uncertain"]
            for call in log.warning.call_args_list
            if call.args == ("mcp_dispatch_operator_alert",)
        ] == ([expected] if expected else [])

    await check_alert(1)
    _install_stripe_observer(
        case, [{**_refund(case), "amount": case["args"]["amount"] + 1}]
    )
    untrusted = await client.post(
        case["post"], headers=case["headers"], json=case["evidence"]
    )
    assert untrusted.json()["outcome"] == "delivery_uncertain"
    await check_alert(1)
    signed = await client.post(
        case["post"], headers=case["headers"], json=_provider_evidence(case)
    )
    assert signed.json()["outcome"] == "confirmed_success"
    assert (await _admin_status(client))["outcomes"]["open"] == 1
    await check_alert(0)
    assert await outcomes.reconcile_outcomes() == 1
    assert (await _admin_status(client))["outcomes"]["confirmed_mismatches"] == 1
    await check_alert(0)


@pytest.mark.parametrize("case", ["delivery_uncertain"], indirect=True)
async def test_review_stays_uncertain_until_late_evidence(case, client, monkeypatch):
    async def count():
        metrics = (
            await mcp_dispatch_attempts.get_mcp_dispatch_attempt_service().summarize()
        )
        return metrics.unresolved_delivery_count

    deadline = case["row"].receipt.created_at + outcomes.OBSERVATION_WINDOW
    monkeypatch.setattr(outcomes, "utc_now", lambda: deadline)
    assert await outcomes.reconcile_outcomes() == 1
    assert await count() == 1
    late = await client.post(
        case["post"], headers=case["headers"], json=_provider_evidence(case)
    )
    assert late.json()["outcome"] == "confirmed_success"
    monkeypatch.setattr(get_settings(), "OUTCOMES_ENABLED", False)
    assert await count() == 0


@pytest.mark.parametrize("case", ["delivery_uncertain"], indirect=True)
@pytest.mark.parametrize(
    "fault", ["broken", "incomplete", "disabled_key", "missing_signature", "older_pg"]
)
async def test_damaged_confirmation_cannot_hide_uncertainty(
    case, client, monkeypatch, fault
):
    from app.db.database import get_session_factory
    from app.db.models import SigningKeyModel
    from app.db.outcome_models import ReceiptOutcomeModel

    _install_stripe_observer(case, [])
    response = await client.post(
        case["post"], headers=case["headers"], json=_provider_evidence(case)
    )
    assert response.status_code == 200
    signed = response.json()
    service = mcp_dispatch_attempts.get_mcp_dispatch_attempt_service()
    assert (await service.summarize()).unresolved_delivery_count == 0
    async with get_session_factory()() as session, session.begin():
        row = await session.get(ReceiptOutcomeModel, signed["outcome_id"])
        if fault == "older_pg":
            dialect = session.get_bind().dialect
            if dialect.name != "postgresql":
                pytest.skip("PostgreSQL before version 16 has no pg_input_is_valid")
            monkeypatch.setattr(dialect, "server_version_info", (15,))
        if fault == "disabled_key":
            key = await session.get(SigningKeyModel, signed["kid"])
            original_status = key.status
            key.status = "disabled"
        elif fault == "missing_signature":
            row.signature = ""
        else:
            row.signing_input = (
                '{"outcome":"confirmed_success"}' if fault == "incomplete" else "{"
            )

    try:
        summary = await service.summarize()
        assert summary.state_counts["delivery_uncertain"] == 1
        assert summary.unresolved_delivery_count == 1
        counts = (await _admin_status(client))["outcomes"]
        assert counts["unresolved"] == 1
        assert counts["confirmed_mismatches"] == 0
    finally:
        # Restore this key before the case fixture checks receipt replay.
        if fault == "disabled_key":
            async with get_session_factory()() as session, session.begin():
                key = await session.get(SigningKeyModel, signed["kid"])
                key.status = original_status


@pytest.mark.parametrize(
    ("age", "terminal", "active"),
    [(60, 0, 0), (600, 1, 0), (11_490, 1, 1)],
)
async def test_health_and_pilot_agree_on_overdue_dispatches(
    client, clean_database, monkeypatch, age, terminal, active
):
    from types import SimpleNamespace
    from app.core.health import _check_upstream_mcp
    from tests.test_budget_release_sweep import _set_updated_at

    for state in ("dispatched", "succeeded"):
        seed = await _seed_attempt(
            client,
            suffix=uuid4().hex,
            state=state,
            result_payload={"content": []} if state == "succeeded" else None,
        )
        await _set_updated_at(seed.attempt_id, age=timedelta(seconds=age))
    settings = get_settings()
    monkeypatch.setattr(settings, "MCP_UPSTREAM_ENABLED", True)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_MULTI_TOOL_ENABLED", False)
    registry = SimpleNamespace(
        get_local=lambda name: {
            "service_id": name,
            "execution_backend": "upstream_mcp",
        },
        get_executor=lambda _: object(),
    )
    monkeypatch.setattr(
        "app.services.service_registry.get_service_registry", lambda: registry
    )
    health = (await _check_upstream_mcp())["dispatch_metrics"]
    pilot = (await pilot_metrics.pilot_status())["dispatches"]
    assert health["reconciliation_backlog"] == pilot["overdue"] == active + terminal
    for report in (health, pilot):
        assert report["unfinalized_terminal"] == terminal
        assert report["stale_active"] == active
        assert report["active_idle_seconds"] == 11_430
        assert report["terminal_idle_seconds"] == 300
        assert report["releasable_budget"] == report["budget_only"] == 0
