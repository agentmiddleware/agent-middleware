"""Offline reference-staging policy. No service clients, secrets or mutations."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID


@dataclass(frozen=True)
class Target:
    project: UUID
    environment: UUID
    # Each approved service is pinned to exactly one deployment.
    deployments: tuple[tuple[UUID, UUID], ...]
    database_service: UUID


@dataclass(frozen=True)
class Coverage:
    target: Target
    staffed_from: datetime
    staffed_until: datetime
    deadline: datetime
    budget_cents: int
    max_sample_age: timedelta
    slack_channel: str


@dataclass(frozen=True)
class Backup:
    target: Target
    captured_at: datetime
    expires_at: datetime
    ciphertext_verified: bool


@dataclass(frozen=True)
class Sample:
    target: Target
    observed_at: datetime
    states: tuple[tuple[UUID, str], ...]
    spend_cents: int | None
    backup: Backup | None


@dataclass(frozen=True)
class Plan:
    faults: tuple[str, ...]
    stop_candidates: tuple[UUID, ...]


def _utc(value):
    return isinstance(value, datetime) and value.utcoffset() == timedelta(0)


def _check_target(expected, actual):
    services = {service for service, _ in expected.deployments}
    deployments = {deployment for _, deployment in expected.deployments}
    ids = services | deployments | {expected.project, expected.environment}
    if (
        len(expected.deployments) != 4
        or len(services) != 4
        or len(deployments) != 4
        or not all(isinstance(value, UUID) and value.int for value in ids)
        or expected.database_service not in services
        or expected != actual
    ):
        raise ValueError("unconfirmed staging target")
    return deployments


def plan(coverage: Coverage, sample: Sample, now: datetime) -> Plan:
    """Plan only. Target ambiguity requires manual escalation, never a guess."""
    deployments = _check_target(coverage.target, sample.target)
    states = dict(sample.states)
    if (
        len(sample.states) != len(states)
        or set(states) != deployments
        or any(state not in ("RUNNING", "STOPPED") for state in states.values())
    ):
        raise ValueError("unconfirmed deployment states")
    if not _utc(now):
        raise ValueError("UTC clock required")
    if not (
        _utc(sample.observed_at)
        and isinstance(coverage.max_sample_age, timedelta)
        and timedelta(0) <= now - sample.observed_at <= coverage.max_sample_age
        and coverage.max_sample_age > timedelta(0)
    ):
        raise ValueError("refresh staging inventory before planning")

    faults = []
    if not isinstance(coverage.slack_channel, str) or not re.fullmatch(
        r"[CG][A-Z0-9]+", coverage.slack_channel
    ):
        faults.append("unconfirmed_slack_route")
    if not (
        _utc(coverage.staffed_from)
        and _utc(coverage.staffed_until)
        and coverage.staffed_from <= now < coverage.staffed_until
    ):
        faults.append("outside_staffed_window")
    if not _utc(coverage.deadline) or now >= coverage.deadline:
        faults.append("deadline")
    if not (
        type(sample.spend_cents) is int
        and type(coverage.budget_cents) is int
        and 0 <= sample.spend_cents < coverage.budget_cents
    ):
        faults.append("budget_unknown_or_exhausted")
    backup = sample.backup
    if not (
        backup
        and backup.target == coverage.target
        and backup.ciphertext_verified is True
        and _utc(backup.captured_at)
        and _utc(backup.expires_at)
        and backup.captured_at <= sample.observed_at
        and now - backup.captured_at < timedelta(hours=1)
        and backup.expires_at - backup.captured_at == timedelta(days=7)
    ):
        faults.append("backup_missing_or_unverified")
    running = tuple(sorted(d for d, state in states.items() if state == "RUNNING"))
    return Plan(tuple(faults), running if faults else ())


@dataclass(frozen=True)
class Acknowledgement:
    coverage: Coverage
    plan: Plan
    timestamp: str


def acknowledge(coverage: Coverage, current: Plan, response: dict) -> Acknowledgement:
    """Accept only Slack chat.postMessage acknowledgement on the pinned route."""
    ts = response.get("ts")
    if not (
        current.faults
        and "unconfirmed_slack_route" not in current.faults
        and response.get("ok") is True
        and response.get("channel") == coverage.slack_channel
        and isinstance(ts, str)
        and re.fullmatch(r"[1-9][0-9]*\.[0-9]{6}", ts)
    ):
        raise ValueError("Slack delivery unconfirmed")
    return Acknowledgement(coverage, current, ts)


def alert_due(coverage: Coverage, current: Plan, last: Acknowledgement | None) -> bool:
    """Keep only the last confirmed alert. Clear it on a fault-free sample."""
    return bool(current.faults) and not (
        last and last.coverage == coverage and last.plan == current
    )
