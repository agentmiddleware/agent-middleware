"""Advisory tool admission and per-credential receipt reconciliation."""

from __future__ import annotations

from decimal import Decimal
import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.auth import AuthContext, get_auth_context
from app.core.config import DuplicateGuardMode, get_settings
from app.core.runtime_mode import SERVICE_NAMES, is_simulation
from app.db.database import get_session_factory
from app.db.models import WalletModel
from app.routers.mcp import (
    ToolPermissionDenied,
    _assert_replay_iga_access,
    _ensure_local_mcp_tools_registered,
    _header_idempotency_key_sources,
    _intent_header,
)
from app.schemas.billing import ServiceCategory
from app.services.action_permits import (
    action_execution_identity,
    canonical_action_payload,
    validate_action_request,
)
from app.services.intents import IntentError, intent_in_use, verify_intent
from app.services.jcs import dumps
from app.services.jev_guard_metadata import (
    jev_audit_id,
    load_jev_guard_metadata,
    load_legacy_jev_escalation,
)
from app.services.mcp_dispatch_attempts import find_blocking_duplicate
from app.services.operation_binding import OperationBindingError, operation_projection
from app.services.service_registry import get_service_registry
from app.services.tool_diagnostics import (
    guard_snapshot,
    invocation_diagnostics,
    permit_snapshot,
    reason_code,
    wallet_snapshot,
)
from app.services.wallet_status import SPENDABLE_WALLET_STATUSES
from app.trust import (
    APPROVAL_STATUS_APPROVED,
    APPROVAL_STATUS_PENDING,
    GOVERNED_MCP_IDEMPOTENCY_ENDPOINT,
    HumanApprovalError,
    HumanApprovalUnavailableError,
    InvalidIdempotencyKeyError,
    evaluate_wallet_policy,
    get_agent_money,
    get_human_approval_service,
    get_idempotency_service,
    is_releasable_denial,
    get_permit_service,
    get_receipt_service,
    recipient_binding_matches,
    resolve_client_idempotency_key,
    sha256_hex,
    tool_price,
)
from app.trust.evidence import build_receipt_evidence

router = APIRouter(prefix="/v1", tags=["Tool diagnostics"])


class ToolPreflightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    tool: str = Field(min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)
    permit_id: str = Field(min_length=1, max_length=64)
    wallet_id: str | None = None
    idempotency_key: str | None = None


class ToolPreflightResponse(BaseModel):
    advisory: Literal[True] = True
    tool: str
    permit_id: str
    wallet_id: str
    decision: Literal[
        "deny", "would_dispatch", "replay", "approval_required", "in_progress"
    ] = "deny"
    reason_code: str | None = None
    estimated_credits: Decimal | None = None
    wallet: dict[str, Any] | None = None
    permit: dict[str, Any] | None = None
    duplicate_guard: dict[str, Any] | None = None

    def deny(self, reason: str | None) -> ToolPreflightResponse:
        self.reason_code = reason_code(reason or "permit_denied")
        return self


def _caller_wallet(auth: AuthContext) -> str:
    if auth.is_bootstrap_admin or not auth.wallet_id or not auth.key_id:
        raise HTTPException(status_code=403, detail="wallet_scoped_key_required")
    return auth.wallet_id


@router.post("/tools/preflight")
async def preflight_tool(
    body: ToolPreflightRequest,
    request: Request,
    auth: AuthContext = Depends(get_auth_context),
) -> ToolPreflightResponse:
    """Evaluate an explicit governed call without reserving authority or calling a tool.

    An estimate is not a grant. The real invocation repeats all checks, including
    its atomic balance, velocity, approval, duplicate and intent checks.
    """
    wallet_id = _caller_wallet(auth)
    if body.wallet_id is not None:
        auth.require_wallet_access(body.wallet_id)
    reply = ToolPreflightResponse(
        tool=body.tool, permit_id=body.permit_id, wallet_id=wallet_id
    )
    if auth.allowed_tools is not None and body.tool not in auth.allowed_tools:
        return reply.deny("key_tool_not_allowed")
    try:
        json.dumps(body.arguments, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        return reply.deny("invalid_params")
    try:
        sources = _header_idempotency_key_sources(request)
        if body.idempotency_key is not None:
            sources.append(("idempotency_key", body.idempotency_key))
        key = resolve_client_idempotency_key(sources)
    except InvalidIdempotencyKeyError as exc:
        return reply.deny(exc.reason_code)
    try:
        intent = verify_intent(
            header=_intent_header(request),
            tool_name=body.tool,
            wallet_id=wallet_id,
            permit_id=body.permit_id,
            key_id=auth.key_id,
            arguments=body.arguments,
        )
    except IntentError as exc:
        return reply.deny(exc.reason)

    settings = get_settings()
    _ensure_local_mcp_tools_registered()
    registry = get_service_registry()
    tool = await registry.get(body.tool)
    if intent and not intent.matches_route(tool):
        return reply.deny("intent_binding_mismatch")

    async with get_session_factory()() as session:
        wallet = await session.get(WalletModel, wallet_id)
    if wallet is None:
        return reply.deny("wallet_access_denied")
    reply.wallet = wallet_snapshot(wallet)
    if (
        wallet.tenant == "demo"
        and settings.demo_allowed_tools_list
        and body.tool not in settings.demo_allowed_tools_list
    ):
        return reply.deny("demo_tool_not_allowed")
    try:
        await _assert_replay_iga_access(auth=auth, tool_name=body.tool)
    except ToolPermissionDenied as exc:
        return reply.deny(str(exc))

    permits = get_permit_service()
    access = await permits.validate_replay_access(
        permit_id=body.permit_id,
        wallet_id=wallet_id,
        tool_name=body.tool,
        key_id=auth.key_id,
    )
    permit = access.permit
    if not access.allowed or permit is None:
        return reply.deny(access.reason)
    if intent and intent.business_operation_id != permit.business_operation_id:
        return reply.deny("intent_binding_mismatch")
    reply.permit = permit_snapshot(permit)
    remote = bool(tool and tool.get("execution_backend") == "upstream_mcp")
    if tool:
        contract = registry.get_tool_contract(body.tool)
        reply.duplicate_guard = guard_snapshot(
            permit,
            remote=remote,
            tool_name=body.tool,
            honors_idempotency_key=(
                None if contract is None else contract.honors_idempotency_key
            ),
        )
    arguments = body.arguments

    binding = registry.get_action_binding(tool) if tool else None
    idem = get_idempotency_service()
    if permit.action_contract_version is not None:
        if binding is None:
            return reply.deny("action_tool_binding_required")
        authority = await validate_action_request(
            permit, binding, wallet_id, auth.key_id, body.arguments, "replay"
        )
        if not authority.allowed:
            return reply.deny(authority.reason)
        identity = action_execution_identity(permit, binding)
        # The provider sees the issuer's signed defaults applied to this input.
        arguments = json.loads(canonical_action_payload(binding, wallet_id, arguments))[
            "arguments"
        ]
        if intent is not None and dumps(arguments) != dumps(body.arguments):
            reply.permit = None
            return reply.deny("intent_binding_mismatch")
        prior = await idem.get_action_record(
            wallet_id=wallet_id, internal_key=identity.idempotency_key
        )
        request_payload = dict(identity.request_payload)
        approval_key = identity.idempotency_key
        approval_endpoint = identity.endpoint
    else:
        if not key:
            return reply.deny("idempotency_key_required")
        approval_key = key
        approval_endpoint = GOVERNED_MCP_IDEMPOTENCY_ENDPOINT
        prior = await idem.get_governed_mcp_record(
            wallet_id=wallet_id, idempotency_key=key
        )
        if prior and settings.MCP_RELEASE_EFFECT_FREE_DENIALS:
            async with get_session_factory()() as session:
                if await is_releasable_denial(
                    prior, key_id=auth.key_id, session=session
                ):
                    prior = None
        request_payload = {
            "tool_name": body.tool,
            "arguments": body.arguments,
            "wallet_id": wallet_id,
            "permit_id": body.permit_id,
        }
    if intent is not None:
        request_payload["intent_ref"] = intent.intent_hash
    request_hash = sha256_hex(request_payload)

    if prior:
        if prior.request_hash != request_hash:
            return reply.deny("idempotency_key_reused")
        if not prior.response_json:
            reply.decision = "in_progress"
            reply.reason_code = "idempotency_in_progress"
            return reply
        if binding is None:
            reply.decision = "replay"
            reply.estimated_credits = Decimal(0)
            return reply
    if not prior:
        validation = await permits.validate_for_action(
            permit_id=body.permit_id,
            wallet_id=wallet_id,
            key_id=auth.key_id,
            tool_name=body.tool,
            estimated_credits=Decimal(0),
            arguments=arguments,
        )
        if not validation.allowed:
            return reply.deny(validation.reason)
    if not tool:
        return reply.deny("tool_not_found")
    if binding and permit.action_contract_version is None:
        return reply.deny("action_permit_required")
    if not (
        registry.get_executor(body.tool)
        if remote
        else registry.get_local_func(body.tool)
    ):
        return reply.deny("tool_not_executable")
    try:
        category = ServiceCategory(
            tool.get("category", ServiceCategory.PLATFORM_FEE.value)
        )
        cost = Decimal(0) if prior else tool_price(tool, category)
    except ValueError:
        return reply.deny("policy_cost_invalid")
    reply.estimated_credits = cost
    if not prior:
        priced = await permits.validate_for_action(
            permit_id=body.permit_id,
            wallet_id=wallet_id,
            key_id=auth.key_id,
            tool_name=body.tool,
            estimated_credits=cost,
            arguments=arguments,
        )
        if not priced.allowed:
            return reply.deny(priced.reason)
        if permit.business_operation_id is not None:
            if not remote:
                return reply.deny("operation_binding_invalid")
            try:
                operation_projection(permit, body.tool, arguments)
            except OperationBindingError as exc:
                return reply.deny(exc.reason)
    money = get_agent_money()
    policy = await evaluate_wallet_policy(
        wallet_id=wallet_id,
        tool_name=body.tool,
        service_category=category.value,
        estimated_cost=cost,
        daily_spend_used=await money.get_daily_spend(wallet_id),
        simulation=category.value in SERVICE_NAMES and is_simulation(category.value),
        approval_gate_active=permit.requires_human_approval,
    )
    if not policy.allowed:
        return reply.deny(policy.reason or "policy_denied")
    if prior:
        reply.decision = "replay"
        return reply
    requires_approval = permit.requires_human_approval
    if not requires_approval and settings.JEV_RISK_GUARD == DuplicateGuardMode.ENFORCE:
        # Reuse an escalation for this exact call. Preflight never initiates
        # a risk evaluation or migrates an older checkpoint.
        guard = await load_jev_guard_metadata(
            jev_audit_id(
                wallet_id, approval_endpoint, approval_key, request_hash=request_hash
            ),
            wallet_id,
        )
        if guard is None:
            guard = await load_legacy_jev_escalation(
                wallet_id=wallet_id,
                endpoint=approval_endpoint,
                idempotency_key=approval_key,
                permit_id=permit.permit_id,
                tool=body.tool,
                arguments=arguments,
                estimated_credits=cost,
            )
        requires_approval = guard is not None and guard.get("verdict") == "escalate"
    if requires_approval:
        try:
            approval = await get_human_approval_service().preview_approval(
                wallet_id=wallet_id,
                permit_id=permit.permit_id,
                tool_name=body.tool,
                idempotency_key=approval_key,
                arguments=arguments,
                estimated_credits=cost,
            )
        except (HumanApprovalError, HumanApprovalUnavailableError) as exc:
            return reply.deny(exc.reason)
        if approval is None or approval == APPROVAL_STATUS_PENDING:
            reply.decision = "approval_required"
            reply.reason_code = (
                "human_approval_required"
                if approval is None
                else "human_approval_pending"
            )
            return reply
        if approval != APPROVAL_STATUS_APPROVED:
            return reply.deny(f"human_approval_{approval}")
    if remote and reply.duplicate_guard is not None:
        if permit.recipient_domain and not recipient_binding_matches(
            permit.recipient_domain, tool["upstream_origin"]
        ):
            return reply.deny("permit_recipient_domain_mismatch")
        if permit.aggregate_value_cap is not None:
            return reply.deny("permit_constraint_unsupported_for_upstream")
        guard_mode = DuplicateGuardMode(reply.duplicate_guard["effective"])
        if guard_mode != DuplicateGuardMode.OFF:
            async with get_session_factory()() as session:
                duplicate = await find_blocking_duplicate(
                    session,
                    permit,
                    body.tool,
                    request_hash,
                    pending_only=guard_mode == DuplicateGuardMode.PROTECT_PENDING,
                )
            reply.duplicate_guard["prior_match"] = duplicate is not None
            if duplicate and guard_mode in (
                DuplicateGuardMode.ENFORCE,
                DuplicateGuardMode.PROTECT_PENDING,
            ):
                return reply.deny("duplicate_request_new_key")
    if await intent_in_use(intent):
        return reply.deny("intent_already_used")
    if wallet.status not in SPENDABLE_WALLET_STATUSES:
        return reply.deny(
            "wallet_frozen" if wallet.status == "frozen" else "insufficient_funds"
        )
    if await money.wallet_is_expired(wallet_id):
        return reply.deny("wallet_expired")
    if wallet.balance < cost:
        return reply.deny("insufficient_funds")
    reply.decision = "would_dispatch"
    return reply


@router.get("/audit/invocations/{receipt_id}")
async def invocation_audit(
    receipt_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    """Only the invoking wallet and credential may read this projection."""
    wallet_id = _caller_wallet(auth)
    receipt = await get_receipt_service().get_receipt(receipt_id)
    if (
        not receipt
        or receipt.wallet_id != wallet_id
        or receipt.key_id != auth.key_id
        or (auth.allowed_tools is not None and receipt.tool not in auth.allowed_tools)
    ):
        raise HTTPException(status_code=404, detail="receipt_not_found")
    try:
        await _assert_replay_iga_access(auth=auth, tool_name=receipt.tool)
    except ToolPermissionDenied as exc:
        raise HTTPException(status_code=404, detail="receipt_not_found") from exc
    evidence = await build_receipt_evidence(receipt=receipt, auth=auth)
    ledger = evidence.ledger_entry
    return {
        "receipt_id": receipt.receipt_id,
        "wallet_id": wallet_id,
        "tool": receipt.tool,
        "audit_event_id": receipt.audit_event_id,
        "outcome": receipt.outcome,
        "valid": evidence.valid,
        "verification": {check.name: check.status for check in evidence.checks},
        "ledger_entry": {
            k: ledger[k]
            for k in ("entry_id", "action", "amount", "amount_exact")
            if k in ledger
        }
        if ledger
        else None,
        "diagnostics": await invocation_diagnostics(
            auth,
            tool=receipt.tool,
            permit_id=receipt.permit_id,
            data={"receipt": receipt.model_dump(mode="json")},
        ),
    }
