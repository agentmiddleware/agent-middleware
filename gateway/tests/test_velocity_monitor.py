"""
Tests for Spend Velocity Monitoring.
Validates velocity tracking, anomaly detection, and auto-freeze.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.time import to_naive_utc
from app.db.database import get_session_factory
from app.db.models import (
    BillingAlertModel,
    ControlPlaneAuditEventModel,
    TelemetryEventModel,
    WalletModel,
)
from app.main import app
from app.services import velocity_monitor as velocity_monitor_module
from app.services.velocity_monitor import (
    VelocityCheckResult,
    VelocityMonitor,
)
from tests.test_trust_helpers import provision_agent_wallet


class TestVelocityCheckResult:
    """Tests for VelocityCheckResult."""

    def test_allowed_result(self):
        result = VelocityCheckResult(
            allowed=True,
            reason="Within velocity limits",
        )
        assert result.allowed is True
        assert result.alert_triggered is False
        assert result.should_freeze is False

    def test_alert_result(self):
        result = VelocityCheckResult(
            allowed=True,
            reason="Hourly spend velocity exceeded",
            alert_triggered=True,
            exceeded_limit="hourly",
            current_spend=1500.0,
            limit=1000.0,
        )
        assert result.allowed is True
        assert result.alert_triggered is True
        assert result.exceeded_limit == "hourly"

    def test_freeze_result(self):
        result = VelocityCheckResult(
            allowed=False,
            reason="Wallet frozen due to anomalous spend velocity",
            alert_triggered=True,
            should_freeze=True,
        )
        assert result.allowed is False
        assert result.should_freeze is True


class TestVelocityMonitorReset:
    """Tests for hourly/daily counter reset logic."""

    def test_reset_hourly_after_1_hour(self):
        monitor = VelocityMonitor()
        wallet = MagicMock()
        wallet.hourly_reset_at = datetime.now(timezone.utc) - timedelta(hours=2)
        wallet.hourly_spent = Decimal("500")
        wallet.daily_reset_at = datetime.now(timezone.utc)
        wallet.daily_spent = Decimal("1000")

        now = datetime.now(timezone.utc)
        monitor._reset_if_needed(wallet, now)

        assert wallet.hourly_spent == Decimal("0")
        assert wallet.hourly_reset_at == to_naive_utc(now)

    def test_reset_daily_after_midnight(self):
        monitor = VelocityMonitor()
        wallet = MagicMock()
        yesterday = datetime.now(timezone.utc) - timedelta(days=1)
        wallet.hourly_reset_at = yesterday
        wallet.hourly_spent = Decimal("500")
        wallet.daily_reset_at = yesterday.replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        wallet.daily_spent = Decimal("1000")

        now = datetime.now(timezone.utc)
        monitor._reset_if_needed(wallet, now)

        assert wallet.daily_spent == Decimal("0")
        assert wallet.daily_reset_at.date() == now.date()


class TestVelocityMonitorLimits:
    """Tests for velocity limit checking."""

    def test_within_limits(self):
        monitor = VelocityMonitor()
        wallet = MagicMock()
        wallet.wallet_id = "test-wallet"
        wallet.hourly_spent = Decimal("500")
        wallet.daily_spent = Decimal("5000")
        wallet.velocity_alerts_triggered = 0

        result = monitor._check_limits(
            wallet=wallet,
            hourly_limit=Decimal("1000"),
            daily_limit=Decimal("10000"),
            charge_amount=Decimal("100"),
        )

        assert result.allowed is True
        assert result.alert_triggered is False

    def test_hourly_limit_exceeded(self):
        monitor = VelocityMonitor()
        wallet = MagicMock()
        wallet.wallet_id = "test-wallet"
        wallet.hourly_spent = Decimal("1100")
        wallet.daily_spent = Decimal("5000")
        wallet.velocity_alerts_triggered = 0

        result = monitor._check_limits(
            wallet=wallet,
            hourly_limit=Decimal("1000"),
            daily_limit=Decimal("10000"),
            charge_amount=Decimal("100"),
        )

        assert result.allowed is True
        assert result.alert_triggered is True
        assert result.exceeded_limit == "hourly"
        assert result.should_freeze is False

    def test_freeze_after_threshold_exceeded(self):
        monitor = VelocityMonitor()
        wallet = MagicMock()
        wallet.wallet_id = "test-wallet"
        wallet.hourly_spent = Decimal("1100")
        wallet.daily_spent = Decimal("5000")
        wallet.velocity_alerts_triggered = 3

        result = monitor._check_limits(
            wallet=wallet,
            hourly_limit=Decimal("1000"),
            daily_limit=Decimal("10000"),
            charge_amount=Decimal("100"),
        )

        assert result.alert_triggered is True
        assert result.should_freeze is True


class TestVelocityMonitorIntegration:
    """Integration tests for velocity monitoring."""

    @pytest.mark.asyncio
    async def test_velocity_status_endpoint(self):
        """Test that velocity status endpoint returns correct data."""
        from httpx import AsyncClient, ASGITransport
        from app.main import app

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"X-API-Key": "test-key"}

            resp = await client.post(
                "/v1/billing/wallets/sponsor",
                json={
                    "sponsor_name": "Test",
                    "email": "t@t.com",
                    "initial_credits": 10000,
                },
                headers=headers,
            )
            wallet_id = resp.json()["wallet_id"]

            velocity_resp = await client.get(
                f"/v1/billing/wallets/{wallet_id}/velocity",
                headers=headers,
            )

            assert velocity_resp.status_code == 200
            data = velocity_resp.json()
            assert data["wallet_id"] == wallet_id
            assert "hourly_spent" in data
            assert "hourly_limit" in data
            assert "daily_spent" in data
            assert "daily_limit" in data
            assert "velocity_alerts" in data


class TestVelocityFreezeStatusGuard:
    """Auto-freeze must not clobber a stronger wallet control state."""

    @staticmethod
    async def _seed_wallet(status: str) -> str:
        import uuid

        from app.db.database import get_session_factory
        from app.db.models import WalletModel

        wallet_id = f"agt-vel-{uuid.uuid4().hex[:12]}"
        factory = get_session_factory()
        async with factory() as session:
            async with session.begin():
                session.add(
                    WalletModel(
                        wallet_id=wallet_id,
                        wallet_type="agent",
                        owner_name="velocity freeze guard probe",
                        email=f"{wallet_id}@example.com",
                        balance=Decimal("100"),
                        status=status,
                        # A tiny cap plus pre-loaded spend and a saturated alert
                        # counter make the next charge trip the freeze branch.
                        hourly_limit=Decimal("1"),
                        daily_limit=Decimal("1000000"),
                        hourly_spent=Decimal("5"),
                        velocity_alerts_triggered=10_000,
                    )
                )
        return wallet_id

    @staticmethod
    async def _status(wallet_id: str) -> str:
        from app.db.database import get_session_factory
        from app.db.models import WalletModel

        factory = get_session_factory()
        async with factory() as session:
            wallet = await session.get(WalletModel, wallet_id)
            assert wallet is not None
            return wallet.status

    @pytest.mark.anyio
    @pytest.mark.parametrize("protected_status", ["closed", "suspended"])
    async def test_freeze_does_not_clobber_stronger_status(
        self, clean_database, protected_status
    ):
        """A velocity trip must not downgrade a closed/suspended wallet.

        Overwriting a stronger control state with ``frozen`` would let an
        operator later lift the freeze and restore spendability the stronger
        control had permanently removed.
        """
        wallet_id = await self._seed_wallet(protected_status)

        result = await VelocityMonitor().check_and_record_charge(
            wallet_id, Decimal("1")
        )

        # The anomaly is still detected, but no freeze transition or downstream
        # freeze notification is owed when a stronger status already owns the
        # wallet.
        assert result.alert_triggered is True
        assert result.should_freeze is False
        assert await self._status(wallet_id) == protected_status

    @pytest.mark.anyio
    @pytest.mark.parametrize("spendable_status", ["active", "pending_kyc"])
    async def test_freeze_applies_to_every_spendable_status(
        self,
        clean_database,
        spendable_status,
    ):
        """The anomaly control freezes every status billing permits to spend."""
        wallet_id = await self._seed_wallet(spendable_status)

        result = await VelocityMonitor().check_and_record_charge(
            wallet_id, Decimal("1")
        )

        assert result.should_freeze is True
        assert await self._status(wallet_id) == "frozen"


async def _seed_freeze_ready_wallet(
    *,
    status: str = "active",
    velocity_alerts_triggered: int | None = None,
    hourly_spent: Decimal = Decimal("5"),
    hourly_limit: Decimal = Decimal("1"),
    daily_spent: Decimal | None = None,
    daily_limit: Decimal = Decimal("1000000"),
) -> str:
    """Provision a wallet and set conditions for the next velocity check."""
    if velocity_alerts_triggered is None:
        velocity_alerts_triggered = get_settings().VELOCITY_FREEZE_THRESHOLD

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        provisioned = await provision_agent_wallet(client)
    wallet_id: str = provisioned["agent_wallet_id"]

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            wallet = await session.get(WalletModel, wallet_id)
            assert wallet is not None
            assert wallet.status == "active"
            wallet.status = status
            wallet.hourly_limit = hourly_limit
            wallet.daily_limit = daily_limit
            wallet.hourly_spent = hourly_spent
            if daily_spent is not None:
                wallet.daily_spent = daily_spent
            wallet.velocity_alerts_triggered = velocity_alerts_triggered
    return wallet_id


async def _table_counts(wallet_id: str) -> tuple[int, int, int]:
    factory = get_session_factory()
    async with factory() as session:
        alerts = (
            await session.execute(
                select(func.count())
                .select_from(BillingAlertModel)
                .where(BillingAlertModel.wallet_id == wallet_id)
            )
        ).scalar_one()
        audits = (
            await session.execute(
                select(func.count())
                .select_from(ControlPlaneAuditEventModel)
                .where(
                    ControlPlaneAuditEventModel.wallet_id == wallet_id,
                    ControlPlaneAuditEventModel.event == "wallet.frozen.spend_velocity",
                )
            )
        ).scalar_one()
        # Narrow telemetry to this wallet via payload when other wallets may
        # share the process.
        telemetry_rows = (
            (
                await session.execute(
                    select(TelemetryEventModel).where(
                        TelemetryEventModel.source == "velocity_monitor"
                    )
                )
            )
            .scalars()
            .all()
        )
        wallet_telemetry = 0
        for row in telemetry_rows:
            if not row.payload_json:
                continue
            payload = json.loads(row.payload_json)
            if payload.get("wallet_id") == wallet_id:
                wallet_telemetry += 1
        return int(alerts), int(audits), wallet_telemetry


@pytest.mark.anyio
async def test_auto_freeze_writes_billing_alert_in_same_transaction(clean_database):
    wallet_id = await _seed_freeze_ready_wallet()
    result = await VelocityMonitor().check_and_record_charge(wallet_id, Decimal("1"))

    assert result.freeze_applied is True
    assert result.freeze_record is not None
    assert result.freeze_record.billing_alert_id.startswith("vfa-")

    factory = get_session_factory()
    async with factory() as session:
        alert = await session.get(
            BillingAlertModel, result.freeze_record.billing_alert_id
        )
        wallet = await session.get(WalletModel, wallet_id)
    assert wallet is not None and wallet.status == "frozen"
    assert alert is not None
    assert alert.wallet_id == wallet_id
    assert alert.alert_type == "anomalous_spend"
    assert alert.severity == "critical"
    assert "spend_velocity" in alert.message


@pytest.mark.anyio
async def test_auto_freeze_writes_audit_and_telemetry_after_commit(clean_database):
    wallet_id = await _seed_freeze_ready_wallet()
    result = await VelocityMonitor().check_and_record_charge(wallet_id, Decimal("1"))
    assert result.freeze_record is not None

    factory = get_session_factory()
    async with factory() as session:
        audit = await session.get(
            ControlPlaneAuditEventModel, result.freeze_record.audit_event_id
        )
        telemetry = (
            (
                await session.execute(
                    select(TelemetryEventModel).where(
                        TelemetryEventModel.source == "velocity_monitor"
                    )
                )
            )
            .scalars()
            .all()
        )

    assert audit is not None
    assert audit.event == "wallet.frozen.spend_velocity"
    assert audit.chain_hash is not None
    assert audit.signature is not None
    assert audit.ok is False
    assert audit.error == "spend_velocity"

    matching = [
        row
        for row in telemetry
        if row.payload_json
        and json.loads(row.payload_json).get("wallet_id") == wallet_id
    ]
    assert len(matching) == 1
    row = matching[0]
    assert row.event_type == "custom"
    assert row.source == "velocity_monitor"
    payload = json.loads(row.payload_json or "{}")
    assert payload["wallet_id"] == wallet_id
    assert payload["freeze_reason"] == "spend_velocity"


@pytest.mark.anyio
async def test_repeated_velocity_hits_on_frozen_wallet_do_not_add_rows(
    clean_database, caplog
):
    wallet_id = await _seed_freeze_ready_wallet()
    monitor = VelocityMonitor()
    first = await monitor.check_and_record_charge(wallet_id, Decimal("1"))
    assert first.freeze_applied is True
    assert first.freeze_record is not None
    assert await _table_counts(wallet_id) == (1, 1, 1)

    for _ in range(5):
        again = await monitor.check_and_record_charge(wallet_id, Decimal("1"))
        assert again.freeze_applied is False
        assert again.should_freeze is False

    await monitor.notify_committed_freeze(wallet_id)
    assert await _table_counts(wallet_id) == (1, 1, 1)

    factory = get_session_factory()
    async with factory() as session:
        original = await session.get(
            ControlPlaneAuditEventModel, first.freeze_record.audit_event_id
        )
        assert original is not None
        original_created_at = original.created_at
        original_chain_hash = original.chain_hash

    with caplog.at_level(logging.ERROR, logger="app.services.velocity_monitor"):
        await monitor.notify_committed_freeze(wallet_id, freeze=first.freeze_record)
    assert await _table_counts(wallet_id) == (1, 1, 1)
    assert not [
        record
        for record in caplog.records
        if record.name == "app.services.velocity_monitor"
        and record.levelno >= logging.ERROR
    ]
    async with factory() as session:
        repeated = await session.get(
            ControlPlaneAuditEventModel, first.freeze_record.audit_event_id
        )
        assert repeated is not None
        assert repeated.created_at == original_created_at
        assert repeated.chain_hash == original_chain_hash


@pytest.mark.anyio
@pytest.mark.parametrize("protected_status", ["closed", "suspended"])
async def test_freeze_not_applied_to_stronger_status_writes_nothing(
    clean_database, protected_status
):
    wallet_id = await _seed_freeze_ready_wallet(status=protected_status)
    result = await VelocityMonitor().check_and_record_charge(wallet_id, Decimal("1"))

    assert result.freeze_applied is False
    assert result.should_freeze is False
    assert result.freeze_record is None
    assert await _table_counts(wallet_id) == (0, 0, 0)


@pytest.mark.anyio
async def test_velocity_alert_below_freeze_threshold_writes_nothing(clean_database):
    # Over-limit with alerts below freeze threshold: alert only, no freeze rows.
    wallet_id = await _seed_freeze_ready_wallet(velocity_alerts_triggered=0)
    result = await VelocityMonitor().check_and_record_charge(wallet_id, Decimal("1"))

    assert result.alert_triggered is True
    assert result.should_freeze is False
    assert result.freeze_applied is False
    assert await _table_counts(wallet_id) == (0, 0, 0)


@pytest.mark.anyio
async def test_audit_write_failure_does_not_break_freeze_or_charge(
    clean_database, monkeypatch, caplog
):
    wallet_id = await _seed_freeze_ready_wallet()

    async def boom(**_kwargs):
        raise RuntimeError("audit_write_forced_failure")

    monkeypatch.setattr(
        "app.services.audit_log.record_audit_event",
        boom,
    )

    with caplog.at_level(logging.ERROR, logger="app.services.velocity_monitor"):
        result = await VelocityMonitor().check_and_record_charge(
            wallet_id, Decimal("1")
        )

    assert result.freeze_applied is True
    assert result.freeze_record is not None

    factory = get_session_factory()
    async with factory() as session:
        wallet = await session.get(WalletModel, wallet_id)
        alert = await session.get(
            BillingAlertModel, result.freeze_record.billing_alert_id
        )
    assert wallet is not None and wallet.status == "frozen"
    assert alert is not None
    # Telemetry still written even when audit fails.
    assert await _table_counts(wallet_id) == (1, 0, 1)
    assert any(
        "spend_velocity freeze audit" in record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR
    )


@pytest.mark.anyio
async def test_billing_alert_failure_rolls_back_freeze(clean_database, monkeypatch):
    wallet_id = await _seed_freeze_ready_wallet()

    async def boom(*_args, **_kwargs):
        raise RuntimeError("billing_alert_forced_failure")

    monkeypatch.setattr(
        velocity_monitor_module,
        "_insert_freeze_billing_alert",
        boom,
    )

    with pytest.raises(RuntimeError, match="billing_alert_forced_failure"):
        await VelocityMonitor().check_and_record_charge(wallet_id, Decimal("1"))

    factory = get_session_factory()
    async with factory() as session:
        wallet = await session.get(WalletModel, wallet_id)
    assert wallet is not None
    assert wallet.status == "active"
    assert await _table_counts(wallet_id) == (0, 0, 0)


@pytest.mark.anyio
async def test_standalone_and_governed_paths_both_record(clean_database):
    monitor = VelocityMonitor()

    standalone_id = await _seed_freeze_ready_wallet()
    standalone = await monitor.check_and_record_charge(standalone_id, Decimal("1"))
    assert standalone.freeze_applied is True
    assert await _table_counts(standalone_id) == (1, 1, 1)

    governed_id = await _seed_freeze_ready_wallet()
    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            governed = await monitor.check_and_record_charge(
                governed_id,
                Decimal("1"),
                session=session,
            )
    assert governed.freeze_applied is True
    assert governed.freeze_record is not None
    # Governed path leaves post-commit notification to the caller.
    assert await _table_counts(governed_id) == (1, 0, 0)
    await monitor.notify_committed_freeze(governed_id, freeze=governed.freeze_record)
    assert await _table_counts(governed_id) == (1, 1, 1)


@pytest.mark.anyio
async def test_alerts_listing_still_works_after_freeze(clean_database):
    wallet_id = await _seed_freeze_ready_wallet()
    result = await VelocityMonitor().check_and_record_charge(wallet_id, Decimal("1"))
    assert result.freeze_applied is True

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            f"/v1/billing/alerts?wallet_id={wallet_id}",
            headers={"X-API-Key": "test-key"},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    alerts = body["alerts"] if isinstance(body, dict) and "alerts" in body else body
    assert any(
        a.get("alert_type") == "anomalous_spend" and a.get("wallet_id") == wallet_id
        for a in alerts
    )


@pytest.mark.anyio
async def test_telemetry_write_failure_does_not_break_freeze_or_charge(
    clean_database, monkeypatch, caplog
):
    """A telemetry insert failure must not undo a committed spend_velocity freeze."""
    wallet_id = await _seed_freeze_ready_wallet()
    original_insert = velocity_monitor_module._dialect_insert

    def insert_or_boom(session):
        insert = original_insert(session)

        def wrapped(model):
            if model is TelemetryEventModel:
                raise RuntimeError("telemetry_write_forced_failure")
            return insert(model)

        return wrapped

    monkeypatch.setattr(velocity_monitor_module, "_dialect_insert", insert_or_boom)

    with caplog.at_level(logging.ERROR, logger="app.services.velocity_monitor"):
        result = await VelocityMonitor().check_and_record_charge(
            wallet_id, Decimal("1")
        )

    assert result.freeze_applied is True
    assert result.freeze_record is not None

    factory = get_session_factory()
    async with factory() as session:
        wallet = await session.get(WalletModel, wallet_id)
        alert = await session.get(
            BillingAlertModel, result.freeze_record.billing_alert_id
        )
        audit = await session.get(
            ControlPlaneAuditEventModel, result.freeze_record.audit_event_id
        )
    assert wallet is not None and wallet.status == "frozen"
    assert alert is not None
    assert audit is not None
    # Audit still written even when telemetry fails.
    assert await _table_counts(wallet_id) == (1, 1, 0)
    assert any(
        "spend_velocity freeze telemetry" in record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR
    )


@pytest.mark.anyio
async def test_daily_limit_freeze_records_daily_metadata(clean_database):
    """A daily-cap freeze must record daily spend, not the hourly counters."""
    wallet_id = await _seed_freeze_ready_wallet(
        hourly_spent=Decimal("0"),
        hourly_limit=Decimal("1000000"),
        daily_spent=Decimal("5"),
        daily_limit=Decimal("1"),
    )
    result = await VelocityMonitor().check_and_record_charge(wallet_id, Decimal("1"))

    assert result.freeze_applied is True
    assert result.exceeded_limit == "daily"
    assert result.freeze_record is not None
    assert result.freeze_record.exceeded_limit == "daily"
    assert result.freeze_record.current_spend == Decimal("6")
    assert result.freeze_record.limit == Decimal("1")

    factory = get_session_factory()
    async with factory() as session:
        alert = await session.get(
            BillingAlertModel, result.freeze_record.billing_alert_id
        )
        audit = await session.get(
            ControlPlaneAuditEventModel, result.freeze_record.audit_event_id
        )
        telemetry_rows = (
            (
                await session.execute(
                    select(TelemetryEventModel).where(
                        TelemetryEventModel.source == "velocity_monitor"
                    )
                )
            )
            .scalars()
            .all()
        )

    assert alert is not None
    assert "daily spend" in alert.message
    assert audit is not None
    metadata = json.loads(audit.metadata_json or "{}")
    assert metadata["exceeded_limit"] == "daily"
    assert Decimal(metadata["current_spend"]) == Decimal("6")
    assert Decimal(metadata["limit"]) == Decimal("1")

    matching = [
        row
        for row in telemetry_rows
        if row.payload_json
        and json.loads(row.payload_json).get("wallet_id") == wallet_id
    ]
    assert len(matching) == 1
    payload = json.loads(matching[0].payload_json or "{}")
    assert payload["exceeded_limit"] == "daily"
    assert Decimal(payload["current_spend"]) == Decimal("6")
    assert Decimal(payload["limit"]) == Decimal("1")
