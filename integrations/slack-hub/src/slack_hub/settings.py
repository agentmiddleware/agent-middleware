"""Environment contract for the host hub.

URL normalization follows ``gateway/app/core/db_urls.py`` (postgres scheme to
the SQLAlchemy asyncpg driver). The gateway package is not imported.
"""

from __future__ import annotations

import importlib
import json
import os
import re
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_TEST_PREFIX = "TEST-ONLY-"


def as_sqlalchemy_url(url: str) -> str:
    """Return a URL suitable for SQLAlchemy ``create_async_engine``.

    Railway often sets ``postgres://`` or ``postgresql://``. Async SQLAlchemy
    needs ``postgresql+asyncpg://``. Same mapping as gateway ``as_sqlalchemy_url``.
    """
    trimmed = (url or "").strip()
    if not trimmed:
        return trimmed
    marker = "://"
    index = trimmed.find(marker)
    if index == -1:
        return trimmed
    scheme = trimmed[: index + len(marker)].lower()
    rest = trimmed[index + len(marker) :]
    if scheme == "postgresql+asyncpg://":
        return scheme + rest
    if scheme in ("postgres://", "postgresql://"):
        return "postgresql+asyncpg://" + rest
    return trimmed


def _parse_jsonish(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        return stripped
    if stripped[0] in "[{":
        return json.loads(stripped)
    return value


class ChannelRule(BaseModel):
    org_id: str
    slack_connect: bool
    bots: list[str] = Field(default_factory=list)


class WorkerBot(BaseModel):
    slack_bot_id: str
    # Slack's mention picker identifies the bot user, not the bot itself.
    slack_user_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_]+$")
    requires_approval: bool = False
    token_env: str
    # Scope the HTTP worker credential independently of the Slack bot identity.
    amw_tenant_id: str | None = None


class FallbackBinding(BaseModel):
    org_id: str = Field(min_length=1)
    bot_id: str = Field(min_length=1)


class OrgRule(BaseModel):
    auto_approve_max_credits: Decimal = Decimal("1000000")


class HubSettings(BaseSettings):
    """Process environment for one hub instance.

    ``HUB_ENV=production`` refuses secrets that start with ``TEST-ONLY-``,
    and requires an HTTPS fallback URL when configured.
    """

    model_config = SettingsConfigDict(env_file=None, extra="ignore", populate_by_name=True)

    database_url: str = Field(
        default="sqlite+aiosqlite:///:memory:",
        validation_alias="DATABASE_URL",
    )
    port: int = Field(default=8000, validation_alias="PORT")
    hub_env: Literal["development", "test", "production"] = Field(
        default="development",
        validation_alias="HUB_ENV",
    )
    slack_signing_secret: str = Field(default="", validation_alias="SLACK_SIGNING_SECRET")
    slack_bot_token: str = Field(default="", validation_alias="SLACK_BOT_TOKEN")
    hub_self_bot_id: str = Field(default="", validation_alias="HUB_SELF_BOT_ID")
    hub_allowed_teams: list[str] = Field(default_factory=list, validation_alias="HUB_ALLOWED_TEAMS")
    hub_allowed_channels: dict[str, ChannelRule] = Field(
        default_factory=dict,
        validation_alias="HUB_ALLOWED_CHANNELS",
    )
    hub_allowed_requesters: dict[str, list[str]] = Field(
        default_factory=dict,
        validation_alias="HUB_ALLOWED_REQUESTERS",
    )
    hub_approvers: dict[str, list[str]] = Field(
        default_factory=dict, validation_alias="HUB_APPROVERS"
    )
    hub_worker_bots: dict[str, WorkerBot] = Field(
        default_factory=dict,
        validation_alias="HUB_WORKER_BOTS",
    )
    hub_org_settings: dict[str, OrgRule] = Field(
        default_factory=dict,
        validation_alias="HUB_ORG_SETTINGS",
    )
    hub_fallback_keys: dict[str, str] = Field(
        default_factory=dict,
        validation_alias="HUB_FALLBACK_KEYS",
    )
    hub_fallback_key_bindings: dict[str, FallbackBinding] = Field(
        default_factory=dict,
        validation_alias="HUB_FALLBACK_KEY_BINDINGS",
    )
    hub_fallback_key_tenants: dict[str, str] = Field(
        default_factory=dict,
        validation_alias="HUB_FALLBACK_KEY_TENANTS",
    )
    hub_fallback_base_url: str = Field(default="", validation_alias="HUB_FALLBACK_BASE_URL")
    slack_hub_base_url: str = Field(default="", validation_alias="SLACK_HUB_BASE_URL")
    hub_slack_replay_window_seconds: int = Field(
        default=300,
        validation_alias="HUB_SLACK_REPLAY_WINDOW_SECONDS",
    )
    hub_approval_ttl_seconds: int = Field(default=3600, validation_alias="HUB_APPROVAL_TTL_SECONDS")
    hub_default_max_turns: int = Field(default=20, ge=1, validation_alias="HUB_DEFAULT_MAX_TURNS")
    hub_default_deadline_seconds: int = Field(
        default=3600,
        ge=1,
        validation_alias="HUB_DEFAULT_DEADLINE_SECONDS",
    )
    hub_default_budget_credits: Decimal = Field(
        default=Decimal("25"),
        validation_alias="HUB_DEFAULT_BUDGET_CREDITS",
    )
    hub_rate_per_minute: int = Field(default=30, ge=1, validation_alias="HUB_RATE_PER_MINUTE")
    hub_limiter: str = Field(default="perf", validation_alias="HUB_LIMITER")
    hub_provider: Literal["grok"] | None = Field(default=None, validation_alias="HUB_PROVIDER")
    grok_api_base: str = Field(default="", validation_alias="GROK_API_BASE")
    grok_model: str = Field(default="", validation_alias="GROK_MODEL")
    grok_api_key: str = Field(default="", validation_alias="GROK_API_KEY")
    amw_gateway_url: str = Field(default="", validation_alias="AMW_GATEWAY_URL")
    amw_api_key: str = Field(default="", validation_alias="AMW_API_KEY")
    amw_issuer_wallet_id: str = Field(default="", validation_alias="AMW_ISSUER_WALLET_ID")
    amw_subject_wallet_id: str = Field(default="", validation_alias="AMW_SUBJECT_WALLET_ID")
    hub_run_dispatcher: bool = Field(default=True, validation_alias="HUB_RUN_DISPATCHER")
    hub_recovery_threshold_seconds: int = Field(
        default=30, validation_alias="HUB_RECOVERY_THRESHOLD_SECONDS"
    )
    hub_recovery_interval_seconds: int = Field(
        default=60, validation_alias="HUB_RECOVERY_INTERVAL_SECONDS"
    )
    hub_idempotency_hmac_key: str = Field(
        default="TEST-ONLY-default-hmac-key-for-tests",
        validation_alias="HUB_IDEMPOTENCY_HMAC_KEY",
    )

    @field_validator("database_url", mode="after")
    @classmethod
    def _normalize_database_url(cls, value: str) -> str:
        return as_sqlalchemy_url(value)

    @field_validator(
        "hub_allowed_teams",
        "hub_allowed_channels",
        "hub_allowed_requesters",
        "hub_approvers",
        "hub_worker_bots",
        "hub_org_settings",
        "hub_fallback_keys",
        "hub_fallback_key_tenants",
        "hub_fallback_key_bindings",
        mode="before",
    )
    @classmethod
    def _parse_json_fields(cls, value: Any) -> Any:
        parsed = _parse_jsonish(value)
        if isinstance(parsed, str) and parsed:
            return [part.strip() for part in parsed.split(",") if part.strip()]
        return parsed

    def require_runtime_adapters(self) -> None:
        """Validate live delivery before allocating pools or leasing work."""
        if self.hub_provider != "grok":
            raise ValueError("set HUB_PROVIDER=grok to enable live delivery")
        base = urlsplit(self.grok_api_base)
        if base.scheme not in {"http", "https"} or not base.hostname:
            raise ValueError("configure GROK_API_BASE for live delivery")
        for name, value in (
            ("GROK_MODEL", self.grok_model),
            ("GROK_API_KEY", self.grok_api_key),
            ("SLACK_BOT_TOKEN", self.slack_bot_token),
        ):
            if value.strip() in {"", "change-me"} or value.strip().startswith(_TEST_PREFIX):
                raise ValueError(f"configure {name} for live delivery")

    @field_validator("hub_worker_bots")
    @classmethod
    def _unique_worker_mentions(cls, workers: dict[str, WorkerBot]) -> dict[str, WorkerBot]:
        reserved = set(workers) | {worker.slack_bot_id for worker in workers.values()}
        for worker in workers.values():
            user_id = worker.slack_user_id
            if user_id is not None:
                if user_id in reserved:
                    raise ValueError("slack_user_id must uniquely identify one worker")
                reserved.add(user_id)
        return workers

    @model_validator(mode="after")
    def _production_guard(self) -> HubSettings:
        if self.hub_env != "production":
            return self
        secrets = [
            self.slack_signing_secret,
            self.slack_bot_token,
            self.grok_api_key,
            self.amw_api_key,
            self.hub_idempotency_hmac_key,
        ]
        for env_name in self.hub_fallback_keys.values():
            secrets.append(os.environ.get(env_name, ""))
        for bot in self.hub_worker_bots.values():
            secrets.append(os.environ.get(bot.token_env, ""))
        for value in secrets:
            if not value.strip() or value == "change-me":
                raise ValueError("production requires configured secrets")
            if value.startswith(_TEST_PREFIX):
                raise ValueError("production rejects secrets that start with TEST-ONLY-")
        if not self.database_url.startswith("postgresql+asyncpg://"):
            raise ValueError("production requires a PostgreSQL hub database")
        if self.hub_provider != "grok":
            raise ValueError("production requires HUB_PROVIDER=grok")
        if self.hub_fallback_base_url and not self.hub_fallback_base_url.lower().startswith(
            "https://"
        ):
            raise ValueError("production fallback base URL must use https")
        gateway = urlsplit(self.amw_gateway_url)
        if gateway.scheme != "https" or not gateway.hostname:
            raise ValueError("production AMW gateway URL must use https with a host")
        if not self.amw_issuer_wallet_id.strip():
            raise ValueError("production requires an AMW issuer wallet")
        limiter = (self.hub_limiter or "perf").strip()
        if limiter in {"fixture", "slack_hub.limits.FixtureLimiter"} or (
            limiter == "perf" and not _perf_limiter_importable()
        ):
            raise ValueError("production rejects the in-memory fixture limiter")
        unbound = [
            key_id
            for key_id in self.hub_fallback_keys
            if not self.hub_fallback_key_tenants.get(key_id)
        ]
        if unbound:
            raise ValueError("production fallback keys must be bound to a tenant")
        if self.hub_fallback_keys.keys() - self.hub_fallback_key_bindings.keys():
            raise ValueError("production fallback keys require an organization and bot binding")
        return self

    def fallback_secret(self, key_id: str) -> str:
        env_name = self.hub_fallback_keys.get(key_id)
        if not env_name:
            return ""
        return os.environ.get(env_name, "")

    def fallback_tenant(self, key_id: str) -> str:
        return self.hub_fallback_key_tenants.get(key_id, "")

    def worker_token(self, bot_id: str) -> str:
        bot = self.hub_worker_bots.get(bot_id)
        if bot is None:
            return ""
        return os.environ.get(bot.token_env, "")

    def task_target(self, target: str) -> str:
        """Resolve picker mentions, retaining legacy bot mentions and worker keys."""
        for key, worker in self.hub_worker_bots.items():
            if target == worker.slack_user_id:
                return key
        return self.bot_id_for_slack(target) or target

    def bot_id_for_slack(self, slack_bot_id: str) -> str | None:
        for bot_id, bot in self.hub_worker_bots.items():
            if bot.slack_bot_id == slack_bot_id:
                return bot_id
        return None

    def auto_approve_max(self, org_id: str) -> Decimal:
        rule = self.hub_org_settings.get(org_id)
        if rule is None:
            return Decimal("1000000")
        return rule.auto_approve_max_credits


def _perf_limiter_importable() -> bool:
    try:
        importlib.import_module("slack_hub.limiter")
    except ModuleNotFoundError:
        return False
    return True


def assert_idempotency_key(value: str | None) -> str:
    """Idempotency keys are 8 to 128 printable ASCII characters."""
    if value is None or re.fullmatch(r"[\x21-\x7e]{8,128}", value) is None:
        from slack_hub.hub_errors import HubError

        raise HubError(
            "validation_error",
            detail="Idempotency-Key must be 8 to 128 printable ASCII characters",
        )
    return value
