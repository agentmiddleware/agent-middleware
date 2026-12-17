"""Operator-pinned, single-use authorizations for opt-in upstream tools.

The authorizer grants exactly one operation. The executor countersigns that
grant to prove origin. Only the operation identity is used for deduplication:
two grants can differ in every credential and still name the same operation.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hashlib
import json
import re
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col

from app.core.config import get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.intent_models import IntentBindingModel
from app.db.models import McpDispatchAttemptModel
from app.services.jcs import dumps

_AUTHORITY = {
    "principal",
    "authorizer",
    "executor",
    "audience",
    "policy_hash",
    "provider_target",
    "upstream_origin",
    "upstream_tool_name",
    "kid",
    "executor_kid",
}
_POLICY = _AUTHORITY | {"public_key", "executor_public_key"}
_GRANT = _AUTHORITY | {
    "version",
    "alg",
    "wallet_id",
    "key_id",
    "permit_id",
    "tool",
    "effect_hash",
    "business_operation_id",
    "intent_hash",
    "nbf",
    "exp",
    "maxUses",
    "nonce",
}
_EPOCH = datetime(1970, 1, 1)


class IntentError(ValueError):
    """Only expose a typed denial, never a signature, payload or competing ID."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class VerifiedIntent:
    business_operation_id: str
    intent_hash: str
    authorization_hash: str
    policy_fingerprint: str
    expires_at: datetime
    header: str = field(repr=False)
    upstream_origin: str
    upstream_tool_name: str

    def matches_route(self, service: dict[str, Any] | None) -> bool:
        return bool(
            service
            and service.get("execution_backend") == "upstream_mcp"
            and service.get("upstream_origin") == self.upstream_origin
            and service.get("upstream_tool_name") == self.upstream_tool_name
        )


def _decode(value: str) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("invalid base64url")
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if base64.urlsafe_b64encode(raw).decode().rstrip("=") != value:
        raise ValueError("noncanonical base64url")
    return raw


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate property")
        result[k] = v
    return result


def _hash(value: Any) -> str:
    return hashlib.sha256(dumps(value)).hexdigest()


def logical_intent_hash(
    principal: str, provider_target: str, business_operation_id: str
) -> str:
    """Stable across new authorizations, wallet keys, tool aliases and nonces."""
    return _hash(["amw-intent-v1", principal, provider_target, business_operation_id])


def parse_intent_policy(
    policy: dict[str, str],
) -> tuple[Ed25519PublicKey, Ed25519PublicKey, str]:
    """Use the same policy and key checks at upstream startup and invocation."""
    try:
        if (
            set(policy) != _POLICY
            or not all(v and v.strip() == v for v in policy.values())
            or policy["public_key"] == policy["executor_public_key"]
            or not re.fullmatch("[0-9a-f]{64}", policy["policy_hash"])
        ):
            raise ValueError
        issuer = Ed25519PublicKey.from_public_bytes(_decode(policy["public_key"]))
        executor = Ed25519PublicKey.from_public_bytes(
            _decode(policy["executor_public_key"])
        )
        return issuer, executor, _hash(policy)
    except ValueError:
        raise IntentError("intent_policy_invalid") from None


def verify_intent(
    *,
    header: str | None,
    tool_name: str,
    wallet_id: str,
    permit_id: str | None,
    key_id: str | None,
    arguments: dict[str, Any],
) -> VerifiedIntent | None:
    """Check the signed origin and exact invocation before accessing any permit."""
    policy = get_settings().MCP_INTENT_POLICIES.get(tool_name)
    if policy is None:
        if header is not None:
            raise IntentError("intent_policy_invalid")
        return None
    if not header:
        raise IntentError("intent_required")
    issuer, executor, policy_fingerprint = parse_intent_policy(policy)

    try:
        if len(header) > 8192:
            raise ValueError
        envelope = json.loads(
            _decode(header).decode("utf-8"), object_pairs_hook=_unique
        )
        if not isinstance(envelope, dict) or set(envelope) != {
            "grant",
            "signature",
            "origin_signature",
        }:
            raise ValueError
        grant = envelope["grant"]
        if not isinstance(grant, dict) or set(grant) != _GRANT:
            raise ValueError
        if grant["version"] != "amw-intent-v1" or grant["alg"] != "Ed25519":
            raise ValueError
        signed = dumps(grant)
        issuer.verify(_decode(envelope["signature"]), signed)
    except (ValueError, InvalidSignature, RecursionError, TypeError):
        raise IntentError("intent_invalid") from None

    try:
        executor.verify(
            _decode(envelope["origin_signature"]),
            dumps(["amw-origin-v1", grant, envelope["signature"]]),
        )
    except (ValueError, InvalidSignature):
        raise IntentError("agent_origin_unverified") from None

    if any(grant[k] != policy[k] for k in _AUTHORITY):
        raise IntentError("intent_binding_mismatch")
    if not key_id or not wallet_id or not permit_id:
        raise IntentError("intent_binding_mismatch")
    try:
        effect_hash = _hash(arguments)
        if any(type(grant[k]) is not int for k in ("nbf", "exp", "maxUses")):
            raise ValueError
        if grant["maxUses"] != 1:
            raise ValueError
        for k in ("business_operation_id", "nonce"):
            value = grant[k]
            if (
                not isinstance(value, str)
                or not value.strip()
                or value != value.strip()
            ):
                raise ValueError
        start = _EPOCH + timedelta(seconds=grant["nbf"])
        expiry = _EPOCH + timedelta(seconds=grant["exp"])
    except (ValueError, OverflowError, RecursionError):
        raise IntentError("intent_invalid") from None
    if not start <= utc_now() < expiry:
        raise IntentError("intent_expired")

    op = grant["business_operation_id"]
    ref = logical_intent_hash(policy["principal"], policy["provider_target"], op)
    if (
        grant["intent_hash"] != ref
        or grant["effect_hash"] != effect_hash
        or grant["tool"] != tool_name
        or grant["wallet_id"] != wallet_id
        or grant["key_id"] != key_id
        or grant["permit_id"] != permit_id
    ):
        raise IntentError("intent_binding_mismatch")
    return VerifiedIntent(
        op,
        ref,
        hashlib.sha256(signed).hexdigest(),
        policy_fingerprint,
        expiry,
        header,
        policy["upstream_origin"],
        policy["upstream_tool_name"],
    )


async def intent_in_use(verified_intent: VerifiedIntent | None) -> bool:
    """Read-only preflight hint. The unique insertion owns the decision."""
    if verified_intent is None:
        return False
    async with get_session_factory()() as session:
        return (
            await session.get(IntentBindingModel, verified_intent.intent_hash)
            is not None
        )


def check_binding(
    intent: VerifiedIntent | None,
    attempt: McpDispatchAttemptModel,
    arguments: dict[str, Any] | None,
    business_operation_id: str | None,
) -> None:
    """Recheck at preparation with the locked permit and actual route."""
    verified = verify_intent(
        header=intent.header if intent else None,
        tool_name=attempt.public_tool_id,
        wallet_id=attempt.wallet_id,
        permit_id=attempt.permit_id,
        key_id=attempt.key_id,
        arguments=arguments if arguments is not None else {},
    )
    if verified is None:
        return
    if (
        intent != verified
        or business_operation_id != verified.business_operation_id
        or verified.upstream_origin != attempt.upstream_origin
        or verified.upstream_tool_name != attempt.upstream_tool_name
    ):
        raise IntentError("intent_binding_mismatch")
    attempt.intent_ref = verified.intent_hash


async def reserve_intent(
    session: AsyncSession, attempt_id: str, intent: VerifiedIntent
) -> None:
    """Called after the attempt insert in the same transaction, before debit."""
    if utc_now() >= intent.expires_at:
        raise IntentError("intent_expired")
    insert = (
        pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    )
    stmt = (
        insert(IntentBindingModel)
        .values(
            intent_hash=intent.intent_hash,
            attempt_id=attempt_id,
            authorization_hash=intent.authorization_hash,
            policy_fingerprint=intent.policy_fingerprint,
            reserved_at=utc_now(),
            expires_at=intent.expires_at,
        )
        .on_conflict_do_nothing(index_elements=["intent_hash"])
        .returning(col(IntentBindingModel.intent_hash))
    )
    if (await session.execute(stmt)).scalar_one_or_none() is None:
        # Propagate out of session.begin() to roll back permit, call slot and attempt.
        raise IntentError("intent_already_used")


async def binding_matches(
    session: AsyncSession,
    attempt: McpDispatchAttemptModel,
    intent: VerifiedIntent | None,
) -> bool:
    """Never adopt an older grant under a new authorization on commit recovery."""
    if intent is None:
        return (
            attempt.intent_ref is None
            and attempt.public_tool_id not in get_settings().MCP_INTENT_POLICIES
        )
    if intent.intent_hash != attempt.intent_ref:
        return False
    binding = await session.get(IntentBindingModel, intent.intent_hash)
    return (
        binding is not None
        and binding.attempt_id == attempt.attempt_id
        and binding.authorization_hash == intent.authorization_hash
        and binding.policy_fingerprint == intent.policy_fingerprint
        and binding.expires_at == intent.expires_at
        and utc_now() < binding.expires_at
        and binding.consumed_at is None
    )


async def transition_intent(
    session: AsyncSession,
    attempt: McpDispatchAttemptModel,
    *,
    consume: bool,
) -> None:
    """Advance only inside a successful dispatch CAS or proven effect-free abort."""
    policy = get_settings().MCP_INTENT_POLICIES.get(attempt.public_tool_id)
    if attempt.intent_ref is None:
        if consume and policy is not None:
            raise IntentError("intent_required")
        return
    binding = await session.get(
        IntentBindingModel, attempt.intent_ref, with_for_update=True
    )
    if (
        binding is None
        or binding.attempt_id != attempt.attempt_id
        or binding.consumed_at is not None
    ):
        raise IntentError("intent_binding_mismatch")
    if consume:
        if not policy or binding.policy_fingerprint != _hash(policy):
            raise IntentError("intent_policy_invalid")
        now = utc_now()
        if now >= binding.expires_at:
            raise IntentError("intent_expired")
        binding.consumed_at = now
    else:
        await session.delete(binding)
        await session.flush()


def execution_reference(payload: dict[str, Any] | None) -> str | None:
    """Allow opaque transaction hashes, UUIDs or provider object identifiers only."""
    meta = payload.get("_meta") if payload else None
    value = (
        meta.get("io.agentmiddleware/execution_ref") if isinstance(meta, dict) else None
    )
    if isinstance(value, str) and re.fullmatch(
        r"(?:(?:0x)?[0-9a-fA-F]{32,128}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|(?:re|evt)_[0-9a-zA-Z]{1,100})",
        value,
    ):
        return value
    return None
