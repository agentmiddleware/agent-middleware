"""Typed adapter errors for the Linear connector scaffold."""

from __future__ import annotations


class AdapterError(Exception):
    """Base adapter error with a stable reason code for tool results."""

    reason_code: str = "linear_adapter_error"

    def __init__(self, message: str, *, reason_code: str | None = None) -> None:
        super().__init__(message)
        if reason_code is not None:
            self.reason_code = reason_code
        self.message = message


class MissingMetaError(AdapterError):
    reason_code = "linear_meta_missing"


class SchemaValidationError(AdapterError):
    reason_code = "linear_schema_invalid"


class ForbiddenFieldError(AdapterError):
    reason_code = "linear_forbidden_field"


class TargetNotAllowedError(AdapterError):
    reason_code = "linear_target_not_allowed"


class PhaseGatedError(AdapterError):
    reason_code = "linear_phase_gated"


class AuthConfigError(AdapterError):
    reason_code = "linear_auth_config_invalid"
