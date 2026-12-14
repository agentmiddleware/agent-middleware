"""Operator visibility for the optional governance pilots."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.core.auth import AuthContext, get_auth_context
from app.core.config import DuplicateGuardMode, Settings, get_settings

router = APIRouter(prefix="/v1/pilot", tags=["Operations"])


def enabled(settings: Settings) -> bool:
    return bool(
        settings.MCP_UPSTREAM_DUPLICATE_GUARD
        in (DuplicateGuardMode.ENFORCE, DuplicateGuardMode.PROTECT_PENDING)
        or settings.MCP_RELEASE_EFFECT_FREE_DENIALS
        or settings.MCP_INTENT_POLICIES
        or settings.OUTCOMES_ENABLED
        or settings.TRANSPARENCY_ENABLED
    )


@router.get("/status")
async def status(auth: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    """Aggregate review backlogs and duplicate refusals across this deployment."""
    if not enabled(get_settings()):
        raise HTTPException(404, "pilot_disabled")
    auth.require_bootstrap_admin()
    from app.services.pilot_metrics import pilot_status

    return await pilot_status()
