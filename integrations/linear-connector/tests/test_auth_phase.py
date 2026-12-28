"""OAuth scope and phase gating checks."""

from __future__ import annotations

import pytest

from amw_linear.auth import (
    PHASE1_SCOPES,
    PHASE2_SCOPES,
    AuthConfig,
    ConnectorPhase,
    assert_phase_allows_tool,
    default_auth_config,
    scopes_for_phase,
)
from amw_linear.errors import AuthConfigError, ForbiddenFieldError, PhaseGatedError
from amw_linear.tools import list_tools


def test_phase1_scopes() -> None:
    assert scopes_for_phase(ConnectorPhase.PHASE1) == PHASE1_SCOPES
    assert "comments:create" not in PHASE1_SCOPES
    assert "write" not in PHASE1_SCOPES


def test_phase2_scopes_add_comments() -> None:
    assert scopes_for_phase(ConnectorPhase.PHASE2) == PHASE2_SCOPES
    assert "comments:create" in PHASE2_SCOPES


def test_default_actor_is_app() -> None:
    config = default_auth_config()
    assert config.actor == "app"
    assert config.block_create_as_user is True


def test_phase1_rejects_comments_scope() -> None:
    with pytest.raises(AuthConfigError, match="comments:create"):
        AuthConfig(
            phase=ConnectorPhase.PHASE1,
            scopes=frozenset({"read", "issues:create", "comments:create"}),
        )


def test_phase2_requires_full_scope_set() -> None:
    with pytest.raises(AuthConfigError, match="missing required"):
        AuthConfig(
            phase=ConnectorPhase.PHASE2,
            scopes=frozenset({"read", "issues:create"}),
        )


def test_phase1_gates_phase2_tools() -> None:
    config = default_auth_config(phase=ConnectorPhase.PHASE1)
    assert config.allows_tool("linear.issue.create")
    assert config.allows_tool("linear.issue.update")
    assert not config.allows_tool("linear.comment.create")
    assert not config.allows_tool("linear.issue.set_status")
    with pytest.raises(PhaseGatedError):
        assert_phase_allows_tool(config, "linear.comment.create")


def test_phase2_lists_all_tools() -> None:
    config = default_auth_config(phase=ConnectorPhase.PHASE2)
    names = {tool.name for tool in list_tools(config)}
    assert names == {
        "linear.issue.create",
        "linear.issue.update",
        "linear.comment.create",
        "linear.issue.set_status",
    }


def test_phase1_tool_list_excludes_phase2() -> None:
    config = default_auth_config(phase=ConnectorPhase.PHASE1)
    names = {tool.name for tool in list_tools(config)}
    assert names == {"linear.issue.create", "linear.issue.update"}


def test_reject_create_as_user_in_auth_layer() -> None:
    config = default_auth_config()
    with pytest.raises(ForbiddenFieldError, match="createAsUser"):
        config.reject_blocked_fields({"title": "x", "createAsUser": "u-1"})
