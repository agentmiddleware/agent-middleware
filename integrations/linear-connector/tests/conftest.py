"""Shared fixtures for Linear connector unit tests (no network)."""

from __future__ import annotations

import pytest

from amw_linear.allowlist import AllowlistConfig
from amw_linear.auth import ConnectorPhase, default_auth_config
from amw_linear.mcp_handler import LinearConnector
from amw_linear.transport import RecordingTransport
from tests.helpers import ALLOWED_PROJECT, ALLOWED_TEAM, DEDUPE_SECRET


@pytest.fixture
def allowlist_config() -> AllowlistConfig:
    return AllowlistConfig(
        allowed_team_ids=frozenset({ALLOWED_TEAM}),
        allowed_project_ids=frozenset({ALLOWED_PROJECT}),
        enforce_projects=True,
    )


@pytest.fixture
def recording_transport() -> RecordingTransport:
    return RecordingTransport()


@pytest.fixture
def phase1_connector(
    allowlist_config: AllowlistConfig, recording_transport: RecordingTransport
) -> LinearConnector:
    return LinearConnector(
        auth=default_auth_config(phase=ConnectorPhase.PHASE1),
        allowlist=allowlist_config,
        dedupe_secret=DEDUPE_SECRET,
        transport=recording_transport,
    )


@pytest.fixture
def phase2_connector(
    allowlist_config: AllowlistConfig, recording_transport: RecordingTransport
) -> LinearConnector:
    return LinearConnector(
        auth=default_auth_config(phase=ConnectorPhase.PHASE2),
        allowlist=allowlist_config,
        dedupe_secret=DEDUPE_SECRET,
        transport=recording_transport,
    )


@pytest.fixture
def amw_meta() -> dict[str, str]:
    return {
        "io.agentmiddleware/idempotency_key": "partner-key-001",
        "io.agentmiddleware/invocation_id": "inv-001",
        "io.agentmiddleware/wallet_id": "wal-test",
    }
