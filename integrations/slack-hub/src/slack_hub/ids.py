"""Identifiers for hub rows.

Receipt IDs are minted by the AMW gateway (``rcpt-`` plus 16 hex characters,
the shape used in ``gateway/app/services/receipts.py``). This module only
checks that shape. The hub never mints a receipt ID.
"""

from __future__ import annotations

import re
import secrets
import time
import uuid

_RECEIPT_ID = re.compile(r"^rcpt-[0-9a-f]{16}$")
_DECISION_ID = re.compile(r"^pol-[0-9a-f]{16}$")
# Button values and the tasks primary key. Hyphenated, lowercase, uuid4.
_TASK_ID = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


def new_id(prefix: str) -> str:
    """Return ``prefix_<time hex><random>`` so rows sort by creation time."""
    millis = int(time.time() * 1000)
    return f"{prefix}_{millis:012x}{secrets.token_hex(8)}"


def new_task_id() -> str:
    """Hyphenated uuid4. This is the only task id shape the hub mints."""
    return str(uuid.uuid4())


def is_task_id(value: str | None) -> bool:
    """True when ``value`` is a hyphenated lowercase uuid."""
    if not value:
        return False
    return _TASK_ID.fullmatch(value) is not None


def new_decision_id() -> str:
    """Policy decision id, same ``pol-<16 hex>`` shape as gateway policy decisions."""
    return f"pol-{uuid.uuid4().hex[:16]}"


def is_receipt_id(value: str | None) -> bool:
    """True when ``value`` has the gateway receipt ID shape. Does not mint one."""
    if not value:
        return False
    return _RECEIPT_ID.fullmatch(value) is not None


def is_decision_id(value: str | None) -> bool:
    if not value:
        return False
    return _DECISION_ID.fullmatch(value) is not None
