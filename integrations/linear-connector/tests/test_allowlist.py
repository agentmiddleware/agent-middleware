"""Team/project allowlist allow and deny cases."""

from __future__ import annotations

import pytest

from amw_linear.allowlist import (
    AllowlistConfig,
    ResolvedTarget,
    TargetAllowlist,
    check_create_targets,
)
from amw_linear.errors import TargetNotAllowedError
from tests.helpers import ALLOWED_PROJECT, ALLOWED_TEAM, OTHER_TEAM


@pytest.fixture
def allowlist() -> TargetAllowlist:
    return TargetAllowlist(
        AllowlistConfig(
            allowed_team_ids=frozenset({ALLOWED_TEAM}),
            allowed_project_ids=frozenset({ALLOWED_PROJECT}),
            enforce_projects=True,
        )
    )


def test_create_allow(allowlist: TargetAllowlist) -> None:
    target = check_create_targets(
        allowlist,
        {"teamId": ALLOWED_TEAM, "projectId": ALLOWED_PROJECT, "title": "ok"},
    )
    assert target == ResolvedTarget(team_id=ALLOWED_TEAM, project_id=ALLOWED_PROJECT)


def test_create_deny_team(allowlist: TargetAllowlist) -> None:
    with pytest.raises(TargetNotAllowedError, match="teamId"):
        check_create_targets(
            allowlist,
            {"teamId": OTHER_TEAM, "title": "nope"},
        )


def test_create_deny_project(allowlist: TargetAllowlist) -> None:
    with pytest.raises(TargetNotAllowedError, match="projectId"):
        check_create_targets(
            allowlist,
            {
                "teamId": ALLOWED_TEAM,
                "projectId": "99999999-9999-4999-8999-999999999999",
                "title": "nope",
            },
        )


def test_empty_team_allowlist_denies_all() -> None:
    allowlist = TargetAllowlist(AllowlistConfig(allowed_team_ids=frozenset()))
    with pytest.raises(TargetNotAllowedError, match="empty"):
        allowlist.check_team(ALLOWED_TEAM)


def test_project_enforcement_optional() -> None:
    allowlist = TargetAllowlist(
        AllowlistConfig(
            allowed_team_ids=frozenset({ALLOWED_TEAM}),
            allowed_project_ids=frozenset(),
            enforce_projects=False,
        )
    )
    target = check_create_targets(
        allowlist,
        {
            "teamId": ALLOWED_TEAM,
            "projectId": "99999999-9999-4999-8999-999999999999",
            "title": "ok",
        },
    )
    assert target.team_id == ALLOWED_TEAM


def test_resolved_target_deny(allowlist: TargetAllowlist) -> None:
    with pytest.raises(TargetNotAllowedError):
        allowlist.check_resolved(ResolvedTarget(team_id=OTHER_TEAM, project_id=ALLOWED_PROJECT))
