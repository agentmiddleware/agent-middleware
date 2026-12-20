"""Stable hub error codes.

Names match the host API. Slack's Events API still receives HTTP 200 for
ignored events; these statuses are for the coordinator API and for internal
control flow that the events handler translates into a 200 body.
"""

from __future__ import annotations

from typing import Any

# code -> HTTP status. Keep this table aligned with SPEC section 7.
ERROR_STATUS: dict[str, int] = {
    "slack_signature_missing": 401,
    "slack_signature_invalid": 401,
    "slack_timestamp_out_of_window": 401,
    "fallback_signature_invalid": 401,
    "fallback_timestamp_out_of_window": 401,
    "fallback_nonce_replayed": 401,
    "fallback_key_unknown": 401,
    "unauthorized": 401,
    "not_allowlisted": 403,
    "installation_not_found": 403,
    "org_not_allowed": 403,
    "channel_not_allowed": 403,
    "requester_not_allowed": 403,
    "bot_not_allowed": 403,
    "worker_dispatch_forbidden": 403,
    "approver_not_allowed": 403,
    "approver_is_requester": 403,
    "not_found": 404,
    "task_not_found": 404,
    "invalid_transition": 409,
    "state_conflict": 409,
    "idempotency_conflict": 409,
    "thread_already_bound": 409,
    "task_not_dispatchable": 409,
    "budget_exceeded": 402,
    "turn_limit_exceeded": 409,
    "deadline_exceeded": 409,
    "rate_limited": 429,
    "validation_error": 422,
    "provider_error": 502,
    "provider_timeout": 504,
    "db_unavailable": 503,
}


class HubError(Exception):
    """Domain error with a stable code and an HTTP status."""

    def __init__(
        self,
        code: str,
        http_status: int | None = None,
        detail: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        if code not in ERROR_STATUS and http_status is None:
            raise KeyError(f"unknown hub error code: {code}")
        self.code = code
        self.http_status = http_status if http_status is not None else ERROR_STATUS[code]
        self.detail = detail or code.replace("_", " ")
        self.details = details or {}
        super().__init__(self.detail)

    def body(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.detail, "details": self.details}}
