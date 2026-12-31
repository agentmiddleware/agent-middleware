"""Shared representation for live and recovered MCP responses."""

from decimal import Decimal
from typing import Any


def receipt_response_payload(receipt: Any) -> dict[str, Any]:
    payload = receipt.model_dump(mode="json")
    charged = payload.get("credits_charged")
    if charged is not None and Decimal(str(charged)) == Decimal("0"):
        payload["credits_charged"] = "0"
    return payload


def stable_receipt_reason(reason: str) -> str:
    """Collapse dynamic denial detail into a stable signed reason code."""
    if reason.startswith("permit_forbidden_field:"):
        return "permit_forbidden_field"
    return reason


def governed_error_payload(
    reason: str,
    receipt: dict[str, Any] | None,
    *,
    extra_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "content": [],
        "isError": True,
        "error": reason,
        "receipt": receipt,
    }
    payload.update(extra_data or {})
    return payload
