"""Deterministic UUID v4 idempotency mapping stability and distinctness."""

from __future__ import annotations

import uuid

import pytest

from amw_linear.errors import MissingMetaError
from amw_linear.idempotency import (
    IDEMPOTENCY_META_KEY,
    INVOCATION_ID_META_KEY,
    derive_client_uuid_v4,
    extract_amw_meta,
    tool_supports_client_id,
)
from tests.helpers import DEDUPE_SECRET


def test_extract_meta_requires_both_keys() -> None:
    with pytest.raises(MissingMetaError, match=IDEMPOTENCY_META_KEY):
        extract_amw_meta({INVOCATION_ID_META_KEY: "inv-1"})
    with pytest.raises(MissingMetaError, match=INVOCATION_ID_META_KEY):
        extract_amw_meta({IDEMPOTENCY_META_KEY: "key-1"})
    with pytest.raises(MissingMetaError):
        extract_amw_meta(None)


def test_extract_meta_success() -> None:
    meta = extract_amw_meta(
        {
            IDEMPOTENCY_META_KEY: " key-1 ",
            INVOCATION_ID_META_KEY: " inv-1 ",
            "io.agentmiddleware/wallet_id": " wal-9 ",
        }
    )
    assert meta.idempotency_key == "key-1"
    assert meta.invocation_id == "inv-1"
    assert meta.wallet_scope == "wal-9"


def test_uuid_stable_across_calls() -> None:
    first = derive_client_uuid_v4(
        tool_name="linear.issue.create",
        idempotency_key="same-key",
        dedupe_secret=DEDUPE_SECRET,
        wallet_scope="wal-1",
    )
    second = derive_client_uuid_v4(
        tool_name="linear.issue.create",
        idempotency_key="same-key",
        dedupe_secret=DEDUPE_SECRET,
        wallet_scope="wal-1",
    )
    assert first == second
    parsed = uuid.UUID(first)
    assert parsed.version == 4
    assert parsed.variant == uuid.RFC_4122


def test_uuid_distinct_across_tools() -> None:
    issue_id = derive_client_uuid_v4(
        tool_name="linear.issue.create",
        idempotency_key="same-key",
        dedupe_secret=DEDUPE_SECRET,
        wallet_scope="wal-1",
    )
    comment_id = derive_client_uuid_v4(
        tool_name="linear.comment.create",
        idempotency_key="same-key",
        dedupe_secret=DEDUPE_SECRET,
        wallet_scope="wal-1",
    )
    assert issue_id != comment_id


def test_uuid_distinct_across_keys_and_wallets() -> None:
    base = derive_client_uuid_v4(
        tool_name="linear.issue.create",
        idempotency_key="key-a",
        dedupe_secret=DEDUPE_SECRET,
        wallet_scope="wal-1",
    )
    other_key = derive_client_uuid_v4(
        tool_name="linear.issue.create",
        idempotency_key="key-b",
        dedupe_secret=DEDUPE_SECRET,
        wallet_scope="wal-1",
    )
    other_wallet = derive_client_uuid_v4(
        tool_name="linear.issue.create",
        idempotency_key="key-a",
        dedupe_secret=DEDUPE_SECRET,
        wallet_scope="wal-2",
    )
    assert len({base, other_key, other_wallet}) == 3


def test_update_tools_have_no_client_id() -> None:
    assert tool_supports_client_id("linear.issue.create")
    assert tool_supports_client_id("linear.comment.create")
    assert not tool_supports_client_id("linear.issue.update")
    assert not tool_supports_client_id("linear.issue.set_status")
    with pytest.raises(ValueError, match="at-most-one gateway dispatch"):
        derive_client_uuid_v4(
            tool_name="linear.issue.update",
            idempotency_key="key",
            dedupe_secret=DEDUPE_SECRET,
        )
