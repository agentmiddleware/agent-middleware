"""OAuth scope and phase configuration for the Linear connector.

Phase 1 scopes: ``read,issues:create``
Phase 2 scopes: ``read,issues:create,comments:create``

Default actor is ``app``. Agent payloads must never carry ``createAsUser``
or ``displayIconUrl``; those are blocked by schema and by this module.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .errors import AuthConfigError, PhaseGatedError
from .schemas import PHASE1_TOOLS, PHASE2_TOOLS, TOOL_NAMES

PHASE1_SCOPES: Final[frozenset[str]] = frozenset({"read", "issues:create"})
PHASE2_SCOPES: Final[frozenset[str]] = frozenset({"read", "issues:create", "comments:create"})

# Attribution spoofing controls. Create-time client ``id`` is rejected by the
# tool schema layer instead: update/set_status require a target issue ``id``.
BLOCKED_AGENT_FIELDS: Final[frozenset[str]] = frozenset({"createAsUser", "displayIconUrl"})


class ConnectorPhase(StrEnum):
    PHASE1 = "phase1"
    PHASE2 = "phase2"


class AuthConfig(BaseModel):
    """Auth boundary configuration for an AMW-operated Linear adapter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    phase: ConnectorPhase = ConnectorPhase.PHASE1
    actor: str = "app"
    grant_type: str = "client_credentials"
    scopes: frozenset[str] = Field(default_factory=lambda: frozenset(PHASE1_SCOPES))
    block_create_as_user: bool = True

    @field_validator("actor")
    @classmethod
    def _actor_must_be_app_by_default(cls, value: str) -> str:
        if value not in {"app", "user"}:
            raise ValueError("actor must be 'app' or 'user'")
        return value

    @field_validator("grant_type")
    @classmethod
    def _grant_type_allowed(cls, value: str) -> str:
        if value not in {"client_credentials", "authorization_code"}:
            raise ValueError("grant_type must be 'client_credentials' or 'authorization_code'")
        return value

    def model_post_init(self, __context: object) -> None:
        expected = scopes_for_phase(self.phase)
        if not expected.issubset(self.scopes):
            missing = sorted(expected - self.scopes)
            raise AuthConfigError(
                f"scopes missing required entries for {self.phase}: {missing}",
                reason_code="linear_auth_scope_incomplete",
            )
        if self.phase is ConnectorPhase.PHASE1 and "comments:create" in self.scopes:
            # Phase 1 installs must not request comments:create.
            raise AuthConfigError(
                "phase1 must not include comments:create; use phase2",
                reason_code="linear_auth_scope_phase_mismatch",
            )
        if self.actor != "app":
            # Spec proposes actor=app; keep constructible for owner decision
            # staging but mark it as a non-default path.
            pass

    def allows_tool(self, tool_name: str) -> bool:
        if tool_name not in TOOL_NAMES:
            return False
        if tool_name in PHASE1_TOOLS:
            return True
        return self.phase is ConnectorPhase.PHASE2 and tool_name in PHASE2_TOOLS

    def reject_blocked_fields(self, arguments: dict[str, object]) -> None:
        if not self.block_create_as_user:
            return
        present = sorted(BLOCKED_AGENT_FIELDS.intersection(arguments))
        if present:
            from .errors import ForbiddenFieldError

            raise ForbiddenFieldError(
                f"blocked fields present in agent payload: {present}",
                reason_code="linear_forbidden_field",
            )


def scopes_for_phase(phase: ConnectorPhase | str) -> frozenset[str]:
    phase_enum = ConnectorPhase(phase)
    if phase_enum is ConnectorPhase.PHASE1:
        return PHASE1_SCOPES
    return PHASE2_SCOPES


def assert_phase_allows_tool(config: AuthConfig, tool_name: str) -> None:
    if not config.allows_tool(tool_name):
        raise PhaseGatedError(
            f"tool {tool_name!r} is not enabled for {config.phase}",
            reason_code="linear_phase_gated",
        )


def default_auth_config(*, phase: ConnectorPhase = ConnectorPhase.PHASE1) -> AuthConfig:
    return AuthConfig(phase=phase, scopes=scopes_for_phase(phase))
