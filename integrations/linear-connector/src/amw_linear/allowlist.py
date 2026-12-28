"""Adapter-side team/project allowlist enforcement.

Gateway permits currently lack team/project allowlist fields, so the Linear
adapter enforces an operator-configured allowlist before any mutation.

Creates check ``teamId`` / ``projectId`` in arguments. Updates, comments, and
status changes require a prior Linear read of the issue's team (and optional
project) because those fields are not always present in the write arguments.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .errors import TargetNotAllowedError


class AllowlistConfig(BaseModel):
    """Configurable allowlist of Linear team and project ids."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed_team_ids: frozenset[str] = Field(default_factory=frozenset)
    allowed_project_ids: frozenset[str] = Field(default_factory=frozenset)
    # When empty, project constraints are not enforced (team-only mode).
    enforce_projects: bool = False

    def is_configured(self) -> bool:
        return bool(self.allowed_team_ids) or (
            self.enforce_projects and bool(self.allowed_project_ids)
        )


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    team_id: str
    project_id: str | None = None


class TargetAllowlist:
    def __init__(self, config: AllowlistConfig) -> None:
        self._config = config

    @property
    def config(self) -> AllowlistConfig:
        return self._config

    def check_team(self, team_id: str) -> None:
        if not self._config.allowed_team_ids:
            raise TargetNotAllowedError(
                "team allowlist is empty; refusing all Linear targets",
                reason_code="linear_target_not_allowed",
            )
        if team_id not in self._config.allowed_team_ids:
            raise TargetNotAllowedError(
                f"teamId {team_id!r} is not on the allowlist",
                reason_code="linear_target_not_allowed",
            )

    def check_project(self, project_id: str | None) -> None:
        if not self._config.enforce_projects:
            return
        if project_id is None:
            return
        if not self._config.allowed_project_ids:
            raise TargetNotAllowedError(
                "project allowlist is empty while enforce_projects is true",
                reason_code="linear_target_not_allowed",
            )
        if project_id not in self._config.allowed_project_ids:
            raise TargetNotAllowedError(
                f"projectId {project_id!r} is not on the allowlist",
                reason_code="linear_target_not_allowed",
            )

    def check_resolved(self, target: ResolvedTarget) -> None:
        self.check_team(target.team_id)
        self.check_project(target.project_id)


def check_create_targets(
    allowlist: TargetAllowlist,
    arguments: Mapping[str, Any],
) -> ResolvedTarget:
    team_id = arguments.get("teamId")
    if not isinstance(team_id, str) or not team_id:
        raise TargetNotAllowedError(
            "create requires teamId for allowlist enforcement",
            reason_code="linear_target_not_allowed",
        )
    project_raw = arguments.get("projectId")
    project_id = project_raw if isinstance(project_raw, str) and project_raw else None
    target = ResolvedTarget(team_id=team_id, project_id=project_id)
    allowlist.check_resolved(target)
    return target
