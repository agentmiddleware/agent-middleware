"""
Central configuration for Agent Middleware API.
All settings are loaded from environment variables for zero-GUI deployment.
"""

import json
from decimal import Decimal
from enum import Enum
from typing import Any
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache


class DuplicateGuardMode(str, Enum):
    """Cross-key duplicate detection enforcement mode.

    ``auto`` is the configured default: read-only tools are logged, every
    other tool is enforced. Explicit modes apply to every tool without
    an override. ``protect_pending`` only blocks unresolved attempts.
    """

    OFF = "off"
    LOG = "log"
    ENFORCE = "enforce"
    PROTECT_PENDING = "protect_pending"
    AUTO = "auto"


def parse_duplicate_guard_overrides(raw: str) -> dict[str, DuplicateGuardMode]:
    """Parse ``MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES``.

    The value is a JSON object of public tool id to ``log`` or ``enforce``.
    An empty string means no overrides. ``off``, ``auto`` and ``protect_pending``
    are global modes only.
    """
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES is not valid JSON"
        ) from exc
    if not isinstance(parsed, dict):
        raise ValueError("MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES must be a JSON object")
    overrides: dict[str, DuplicateGuardMode] = {}
    for key, value in parsed.items():
        if not isinstance(key, str) or not key or key != key.strip():
            raise ValueError(
                "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES keys must be non-empty tool ids"
            )
        if value not in (
            DuplicateGuardMode.LOG.value,
            DuplicateGuardMode.ENFORCE.value,
        ):
            raise ValueError(
                "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES values must be "
                "'log' or 'enforce'"
            )
        overrides[key] = DuplicateGuardMode(value)
    return overrides


def effective_duplicate_guard_mode(
    configured: DuplicateGuardMode | str,
    honors_idempotency_key: bool | None = None,
    *,
    read_only: bool = False,
    overrides_raw: str = "",
    tool_name: str = "",
) -> DuplicateGuardMode:
    """Mode that applies to one tool.

    A per-tool override wins, including over a global ``off``. Otherwise
    ``off`` and ``log`` escalate to ``enforce`` when the tool declares that it
    does not honor keys. Other explicit modes (``protect_pending``,
    ``enforce``) apply directly and are not escalated.
    ``auto`` (the default) is resolved after that escalation check: it logs a
    tool the operator registry marks ``read_only`` and enforces every other
    tool. So ``auto`` plus ``honors_idempotency_key=False`` plus
    ``read_only=True`` stays ``log`` (read_only wins for ``auto``). Callers
    must pass ``read_only=False`` for an unknown or unannotated tool.
    """
    overrides = parse_duplicate_guard_overrides(overrides_raw)
    if tool_name in overrides:
        return overrides[tool_name]
    mode = (
        configured
        if isinstance(configured, DuplicateGuardMode)
        else DuplicateGuardMode(str(configured))
    )
    if honors_idempotency_key is False and mode in (
        DuplicateGuardMode.OFF,
        DuplicateGuardMode.LOG,
    ):
        return DuplicateGuardMode.ENFORCE
    if mode is DuplicateGuardMode.AUTO:
        if read_only:
            return DuplicateGuardMode.LOG
        return DuplicateGuardMode.ENFORCE
    return mode


class McpUpstreamSettings(BaseModel):
    """One named governed upstream MCP server from ``MCP_UPSTREAMS``.

    Mirrors the legacy ``MCP_UPSTREAM_*`` fields one for one. The ``name``
    labels the upstream in logs, health, and configuration errors; the
    ``public_tool_id`` is the namespace under which its tools register, so
    no two upstreams may share one. Unknown keys are rejected so a typo in
    the JSON fails startup instead of silently dropping a setting.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    url: str
    public_tool_id: str
    tool_name: str = ""
    multi_tool_enabled: bool = False
    tool_allowlist: str = ""
    bearer_token: SecretStr = SecretStr("")
    credits_per_call: Decimal = Decimal("0")
    connect_timeout_seconds: float = 5.0
    call_timeout_seconds: float = 30.0
    max_response_bytes: int = 1_048_576


class Settings(BaseSettings):
    """
    Application settings. All values sourced from environment variables.
    Agents authenticate via API keys passed in the X-API-Key header.
    """

    # --- Application ---
    APP_NAME: str = "Agent Middleware API"
    APP_VERSION: str = "1.3.0"
    # Public build provenance. Railway's RAILWAY_GIT_COMMIT_SHA is also
    # recognized by app.core.build_metadata when this explicit value is empty.
    BUILD_COMMIT_SHA: str = ""
    ENVIRONMENT: str = "local"
    DEBUG: bool = False

    # --- Server ---
    # Loopback by default, matching uvicorn's own default bind. DEBUG open
    # mode only serves requests when HOST is an explicit loopback bind, so a
    # shared-interface default would refuse every local open-mode call.
    # Deployments that bind a public interface set HOST explicitly.
    HOST: str = "127.0.0.1"
    PORT: int = 8000
    CORS_ORIGINS: str = ""

    # --- Public URL ---
    # Used for agent manifests and documentation links
    # Set to the deployment's absolute public origin. Keep empty for local
    # instances so receipts and manifests never claim the hosted issuer.
    PUBLIC_URL: str = ""
    # Preserve an established issuer label across API hostname changes.
    # Unset deployments continue to use their configured public origin.
    RECEIPT_ISSUER: str = ""

    # --- Public operator identity ---
    # OpenAPI contact metadata is omitted until real, monitored values are set.
    # Never ship placeholder names or addresses on a public deployment.
    PUBLIC_CONTACT_NAME: str = ""
    PUBLIC_CONTACT_EMAIL: str = ""
    PUBLIC_CONTACT_URL: str = ""

    # --- Durable Runtime State ---
    # Backends: auto, postgres, redis, sqlite, memory
    STATE_BACKEND: str = "auto"
    STATE_NAMESPACE: str = "agent_middleware"
    DATABASE_URL: str = ""
    REDIS_URL: str = ""
    SQLITE_URL: str = ""
    # PostgreSQL row-level security for wallet-scoped tables (migration
    # 048_tenant_rls), ported from the archived agent-middleware-api Settings
    # with the same name, default and validation. "off" (default): the
    # migration creates the policies but leaves RLS disabled, so nothing
    # changes for any client. "enforce": migrating in this mode enables and
    # forces RLS. This gateway does not yet set app.current_wallet_id per
    # transaction, so enforce fails closed for a NOSUPERUSER NOBYPASSRLS
    # runtime role; see docs/schema-048-rollout.md. No effect on SQLite.
    TENANT_RLS_MODE: str = "off"

    # --- Database Pool Settings ---
    # Used for SQLModel/SQLAlchemy async sessions
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10

    # Opt-in only; no automatic usage-event cleanup is scheduled.
    API_KEY_USAGE_RETENTION_DAYS: int | None = Field(default=None, ge=0)

    # --- Authentication ---
    API_KEY_HEADER: str = "X-API-Key"
    # Comma-separated list of valid API keys (use a secrets manager in production)
    VALID_API_KEYS: str = ""
    # Comma-separated static development/training keys for local testing.
    # Deliberately exempt from the rotation runbook (docs/api-key-rotation.md)
    # so recorded trainings, notebooks, and local fixtures keep working.
    # Honored only in local-compatible environments; production-like
    # environments refuse to boot when this is set (see
    # app.core.trust_mode.validate_trust_mode_guardrails). Entries must carry
    # the amw_dev_ prefix — a rotated amw_live_ key pasted here never
    # authenticates. See docs/static-dev-api-keys.md.
    STATIC_DEV_API_KEYS: str = ""
    # Self-serve dev key provisioning (POST /v1/dev-keys/self-provision):
    # lets an agent against a local instance mint its own wallet-scoped key
    # with no pre-shared secret. Default off (route answers 404). Local-only:
    # production-like environments refuse to boot when this is true, and the
    # handler independently fails closed there. See docs/static-dev-api-keys.md.
    ENABLE_DEV_KEY_SELF_PROVISION: bool = False

    # --- Self-serve demo tenant (POST /v1/demo/keys) ---
    ENABLE_DEMO_TENANT: bool = False
    DEMO_ALLOWED_TOOLS: str = ""
    DEMO_KEY_TTL_DAYS: int | None = None
    DEMO_KEY_MAX_USES: int | None = None
    DEMO_WALLET_CREDITS: Decimal = Decimal("1000")
    DEMO_WALLET_DAILY_LIMIT: Decimal | None = None
    DEMO_MAX_PERMIT_CREDITS: Decimal | None = None
    DEMO_MAX_PERMIT_TTL_MINUTES: int | None = None
    DEMO_AUTO_PERMIT_MAX_CREDITS: Decimal = Decimal("5")
    DEMO_AUTO_PERMIT_TTL_SECONDS: int = 120
    DEMO_ISSUE_PER_IP_PER_DAY: int = 3
    DEMO_ISSUE_GLOBAL_PER_HOUR: int = 30
    DEMO_ISSUE_GLOBAL_PER_DAY: int = 200
    DEMO_MAX_LIVE_KEYS: int = 500
    DEMO_ALLOWED_ORIGINS: str = (
        "https://www.thisisatest.tech,"
        "https://thisisatest.tech,"
        "https://www.agentmiddleware.dev,"
        "https://agentmiddleware.dev"
    )

    @field_validator(
        "DEMO_KEY_TTL_DAYS",
        "DEMO_KEY_MAX_USES",
        "DEMO_MAX_PERMIT_TTL_MINUTES",
        "DEMO_AUTO_PERMIT_TTL_SECONDS",
        "DEMO_ISSUE_PER_IP_PER_DAY",
        "DEMO_ISSUE_GLOBAL_PER_HOUR",
        "DEMO_ISSUE_GLOBAL_PER_DAY",
        "DEMO_MAX_LIVE_KEYS",
    )
    @classmethod
    def _validate_demo_ints(cls, value: int | None, info) -> int | None:
        if value is None:
            if info.field_name in (
                "DEMO_KEY_TTL_DAYS",
                "DEMO_KEY_MAX_USES",
                "DEMO_MAX_PERMIT_TTL_MINUTES",
            ):
                return None
            raise ValueError(f"{info.field_name} is required")
        bounds = {
            "DEMO_KEY_TTL_DAYS": (1, 30),
            "DEMO_KEY_MAX_USES": (1, 10_000),
            "DEMO_MAX_PERMIT_TTL_MINUTES": (1, 1_440),
            "DEMO_AUTO_PERMIT_TTL_SECONDS": (1, 600),
            "DEMO_ISSUE_PER_IP_PER_DAY": (1, 1_000),
            "DEMO_ISSUE_GLOBAL_PER_HOUR": (1, 100_000),
            "DEMO_ISSUE_GLOBAL_PER_DAY": (1, 1_000_000),
            "DEMO_MAX_LIVE_KEYS": (1, 100_000),
        }
        low, high = bounds[info.field_name]
        if not low <= value <= high:
            raise ValueError(f"{info.field_name} must be between {low} and {high}")
        return value

    @field_validator(
        "DEMO_WALLET_CREDITS",
        "DEMO_MAX_PERMIT_CREDITS",
        "DEMO_WALLET_DAILY_LIMIT",
        "DEMO_AUTO_PERMIT_MAX_CREDITS",
    )
    @classmethod
    def _validate_demo_credits(cls, value: Decimal | None, info) -> Decimal | None:
        if value is None:
            if info.field_name in (
                "DEMO_MAX_PERMIT_CREDITS",
                "DEMO_WALLET_DAILY_LIMIT",
            ):
                return None
            raise ValueError(f"{info.field_name} is required")
        if not value.is_finite() or value <= 0 or value > Decimal("100000"):
            raise ValueError(
                f"{info.field_name} must be a positive amount up to 100000"
            )
        return value

    @property
    def demo_allowed_tools_list(self) -> list[str]:
        return [t.strip() for t in self.DEMO_ALLOWED_TOOLS.split(",") if t.strip()]

    @staticmethod
    def _csv_tokens(raw: str) -> frozenset[str]:
        return frozenset(part.strip() for part in raw.split(",") if part.strip())

    @property
    def mcp_auto_mint_self_issued_permit_tenants(self) -> frozenset[str]:
        return self._csv_tokens(self.MCP_AUTO_MINT_SELF_ISSUED_PERMIT_TENANTS)

    @property
    def mcp_auto_mint_self_issued_permit_key_ids(self) -> frozenset[str]:
        return self._csv_tokens(self.MCP_AUTO_MINT_SELF_ISSUED_PERMIT_KEY_IDS)

    # --- Enterprise IGA bridge (OIDC -> PolicyBundle) ---
    # JSON object mapping a trusted enterprise OIDC issuer URL to its pinned
    # verification material, e.g.
    #   {"https://example.okta.com/oauth2/default": {
    #      "audience": "api://agent-middleware",
    #      "algorithms": ["RS256"],
    #      "provider": "okta",            # optional; inferred from the host
    #      "jwks": {"keys": [...]}}}      # or "public_key_pem": "-----BEGIN..."
    # Keys are pinned here on purpose: there is NO network JWKS fetch, so a
    # compromised IdP hostname cannot rotate keys under us — rotation is an
    # explicit config change. Parsed lazily and fail-closed by
    # app.core.oidc_iga (malformed JSON raises at use time, never at import).
    # Empty string (the default) disables the IGA layer entirely: no bearer
    # token is ever treated as an enterprise token and every existing auth
    # path is untouched.
    IGA_TRUSTED_ISSUERS: str = ""
    # JSON object mapping an enterprise group/role name to a PolicyBundle
    # grant with optional runtime caps, e.g.
    #   {"payments-ops": {"policy_id": "polb-...", "max_uses": 100,
    #     "velocity_window_seconds": 60, "velocity_max_calls": 10}}
    # Caps are nullable (null = uncapped) and enforced by in-process,
    # per-instance counters in app.core.oidc_iga — PolicyBundle rows carry no
    # such columns by design. Empty string (the default) grants nothing:
    # every enterprise principal is blocked with iga_no_matching_role.
    IGA_GROUP_POLICY_MAP: str = ""

    # --- Proof surfaces ---
    # When false, only CORE_TRUST_ROUTERS (+ MCP) are mounted. Production-like
    # environments must set this false — see validate_trust_mode_guardrails.
    ENABLE_PROOF_SURFACES: bool = False

    # --- Dogfood tool (opt-in executable partner.notes.write) ---
    # When true, registers a safe local notes-write MCP tool so live
    # /mcp/tools.json is non-empty for permit→invoke→receipt dogfood.
    # Default false: no stub pollution. Independent of ENABLE_PROOF_SURFACES.
    ENABLE_DOGFOOD_TOOL: bool = False

    # --- Second dogfood tool (opt-in read-only partner.notes.count) ---
    # When true, registers a second harmless read-only tool for CI to test
    # out-of-scope denial (permit allows first tool, denies second).
    # Default false: only enable in test/CI environments.
    ENABLE_DOGFOOD_SECOND_TOOL: bool = False

    # --- Partner echo tool (opt-in executable partner.echo) ---
    # When true, registers the harmless stateless echo tool from
    # app.partner_mcp as an in-process local MCP tool. For deployments
    # whose single governed-upstream slot already serves another catalog
    # and so cannot point MCP_UPSTREAM_* at the isolated pilot server.
    # Default false: no stub pollution. Independent of
    # ENABLE_PROOF_SURFACES and the dogfood tools.
    ENABLE_PARTNER_ECHO_TOOL: bool = False

    # --- Governed upstream MCP partner tool ---
    # One explicitly configured Streamable HTTP server, with one or more tools, for the
    # design-partner pilot. The adapter fails closed at startup when enabled
    # with incomplete or unsafe configuration.
    MCP_UPSTREAM_ENABLED: bool = False
    # Whether startup fails when the configured upstream tool is missing from,
    # or duplicated in, tools/list. Only 0, false, no or off make it optional:
    # the gateway then starts without the tool and /health/dependencies reports
    # degraded. /health/ready does not check the tool. Any other value,
    # including an empty one, keeps startup fail-closed.
    MCP_UPSTREAM_REQUIRED: bool = True
    MCP_UPSTREAM_URL: str = ""
    MCP_UPSTREAM_TOOL_NAME: str = ""
    MCP_UPSTREAM_PUBLIC_TOOL_ID: str = ""
    MCP_UPSTREAM_MULTI_TOOL_ENABLED: bool = False
    MCP_UPSTREAM_TOOL_ALLOWLIST: str = ""
    MCP_UPSTREAM_BEARER_TOKEN: SecretStr = SecretStr("")
    MCP_UPSTREAM_CREDITS_PER_CALL: Decimal = Decimal("0")
    MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS: float = 5.0
    MCP_UPSTREAM_CALL_TIMEOUT_SECONDS: float = 30.0
    MCP_UPSTREAM_MAX_RESPONSE_BYTES: int = 1_048_576

    # --- Additional named governed upstreams ---
    # JSON array of McpUpstreamSettings objects, e.g.
    #   [{"name": "e2b", "url": "https://.../mcp", "public_tool_id": "e2b",
    #     "multi_tool_enabled": true, "bearer_token": "...",
    #     "credits_per_call": "1"}]
    # Each entry configures one more Streamable HTTP MCP server whose tools
    # register under that entry's own public_tool_id namespace, alongside
    # (never instead of) the legacy MCP_UPSTREAM_* slot above. Empty (the
    # default) keeps exactly the single-upstream behavior. The legacy slot
    # keeps its fail-closed startup semantics; an invalid named entry (bad
    # fields, a repeated name, a shared public_tool_id namespace, or a
    # shared origin) fails that entry only and is logged at startup.
    # Entries are stored raw, exactly as parsed, and validated one by one
    # against McpUpstreamSettings inside build_upstream_configurations:
    # validating them here would let one schema-malformed entry (a missing
    # field, a wrong type) abort Settings construction and take the whole
    # gateway, legacy slot included, down with it.
    MCP_UPSTREAMS: list[Any] = Field(default_factory=list)

    # Independent demo endpoint. Validate its price only when requested so
    # a malformed optional price cannot prevent the primary service starting.
    MCP_DEMO_ECHO_ENABLED: bool = False
    MCP_DEMO_ECHO_URL: str = ""
    MCP_DEMO_ECHO_BEARER_TOKEN: SecretStr = SecretStr("")
    MCP_DEMO_ECHO_CREDITS_PER_CALL: Decimal | str = "0"

    # Cross-key duplicate detection for upstream tools. Modes:
    # - "auto": default. Enforce for tools that are not operator-declared
    #   read-only; log for tools whose registry record has read_only true.
    #   Unknown or unannotated tools are not read-only (fail safe).
    # - "off": disabled (new-key retries with identical request hashes are allowed)
    # - "log": detect and log duplicates but allow them, for every tool
    # - "protect_pending": refuse active and uncertain repeats only
    # - "enforce": refuse duplicate requests with duplicate_request_new_key,
    #   for every tool
    # Per-tool overrides (JSON object of public tool id -> "log"|"enforce")
    # win over this mode. The classification uses the operator registry
    # ``read_only`` flag, the same flag that skips the unkeyed retry key.
    # An upstream readOnlyHint is not consulted.
    MCP_UPSTREAM_DUPLICATE_GUARD: DuplicateGuardMode = DuplicateGuardMode.AUTO
    MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES: str = ""

    @field_validator("MCP_UPSTREAM_REQUIRED", mode="before")
    @classmethod
    def _upstream_optional_only_when_explicit(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower() not in {"0", "false", "no", "off"}
        return value

    @field_validator("MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES")
    @classmethod
    def _validate_duplicate_guard_overrides(cls, value: str) -> str:
        parse_duplicate_guard_overrides(value)
        return value

    MCP_RELEASE_EFFECT_FREE_DENIALS: bool = False
    # Empty maps opt no tool into the pilot. Pilot signing keys are independent
    # of the gateway's own trust-keys document.
    MCP_INTENT_POLICIES: dict[str, dict[str, str]] = Field(default_factory=dict)
    OUTCOMES_ENABLED: bool = False
    OUTCOME_TOOLS: dict[str, str] = Field(default_factory=dict)
    OUTCOME_TRUSTED_SIGNERS: list[dict[str, str]] = Field(default_factory=list)
    OUTCOME_STRIPE_TEST_WALLET_ID: str = ""
    OUTCOME_STRIPE_TEST_KEY: SecretStr | None = None
    TRANSPARENCY_ENABLED: bool = False
    TRANSPARENCY_WITNESS_PUBLIC_KEY_B64: str = ""
    TRANSPARENCY_TSA_CA_FILE: str = ""
    # Probabilistic advisory check; enabling it sends redacted state to TypeSafe.
    JEV_RISK_GUARD: DuplicateGuardMode = DuplicateGuardMode.OFF
    JEV_RISK_GUARD_MODEL: str = "jev-1.13.0"
    JEV_RISK_GUARD_TIMEOUT_SECONDS: float = 1.5
    JEV_RISK_GUARD_TIERS: str = "medium,high"

    @field_validator("JEV_RISK_GUARD")
    @classmethod
    def validate_risk_guard_mode(cls, mode: DuplicateGuardMode) -> DuplicateGuardMode:
        # The risk adviser has neither a tool classification nor a dispatch state.
        if mode not in (
            DuplicateGuardMode.OFF,
            DuplicateGuardMode.LOG,
            DuplicateGuardMode.ENFORCE,
        ):
            raise ValueError("JEV_RISK_GUARD must be one of off, log, enforce")
        return mode

    TYPESAFE_API_KEY: SecretStr = SecretStr("")
    # Optional PostHog product tracking (docs/product-analytics.md). Blank
    # key = tracking off. Declared here so .env entries load.
    POSTHOG_API_KEY: SecretStr = SecretStr("")
    POSTHOG_HOST: str = ""
    # Optional Langfuse OTLP tracing for governed invokes
    # (app.core.langfuse_tracing). Blank keys = tracing off. Declared here
    # so .env entries load the same way as PostHog.
    LANGFUSE_PUBLIC_KEY: SecretStr = SecretStr("")
    LANGFUSE_SECRET_KEY: SecretStr = SecretStr("")
    LANGFUSE_HOST: str = ""
    # Server pepper for HMAC-SHA256 API-key digests. Required in
    # production-like environments (startup refuses to boot without it).
    # See docs/api-key-hashing.md. Never log it.
    API_KEY_HASH_PEPPER: SecretStr = SecretStr("")
    # Distinct wrong keys that may run scrypt per API key row per window. A
    # key string that keeps a real key's public head reaches scrypt; past this
    # budget, only keys still in the verified-key cache are accepted, expired
    # entries included, and every other key is refused without scrypt. 0
    # turns the budget off.
    # See docs/api-key-hashing.md.
    API_KEY_VERIFY_FAILURES_PER_WINDOW: int = Field(default=20, ge=0, le=10000)
    API_KEY_VERIFY_FAILURE_WINDOW_SECONDS: float = Field(default=60.0, gt=0, le=3600)
    TYPESAFE_BASE_URL: str = "https://api.typesafe.ai"
    # Default repeat detection window in seconds. Duplicates outside this window
    # are not detected.
    MCP_UPSTREAM_DUPLICATE_WINDOW_SECONDS: int = Field(default=86400, gt=0, le=31536000)
    # Enable only after all workers can verify and enforce repeat-window permits.
    # Disabling issuance never disables validation of already-issued permits.
    ENABLE_PERMIT_REPEAT_WINDOW_ISSUANCE: bool = False

    # --- Inbound request size ---
    # Ceiling on any request body the API will buffer, enforced for every
    # route by `app.middleware.request_body_limit`. Mirrors the 1 MiB bound
    # already placed on upstream MCP *responses* above: the gateway should not
    # accept more from a caller than it is willing to relay from a tool.
    # The opt-in MCP transports keep their own tighter caps (256 KiB public,
    # 64 KiB partner); this is the floor under everything, `/mcp/messages`
    # included. Raise it only for an operator who has a route that needs it.
    MAX_REQUEST_BODY_BYTES: int = 1_048_576
    # Largest body either MCP transport accepts. Both pre-scan the raw body
    # for JSON nesting depth before parsing, so this bounds that scan as well.
    MCP_MAX_REQUEST_BODY_BYTES: int = Field(default=262_144, ge=1024, le=1_048_576)

    # --- Phase 9: WebAuthn mock (tests/local only) ---
    # When true and py_webauthn is absent, verification can short-circuit.
    # Production-like environments must keep this false.
    WEBAUTHN_ALLOW_MOCK: bool = False

    # --- Trust Plane ---
    # Strict trust mode is the default and the only supported production
    # posture: every governed MCP invocation must present a signed permit,
    # legacy unpermitted calls are denied with `permit_required`, and a
    # signing private key is required.
    #
    # To run a local demo or a legacy integration without permits, set both
    # `TRUST_MODE_ENABLED=false` and `ALLOW_LEGACY_UNPERMITTED_MCP=true`
    # explicitly in the environment. Tools registered with `require_permit`
    # (the dogfood tool, every upstream tool) still refuse an unpermitted call
    # with `permit_required` in that posture. The startup banner in
    # `app.core.trust_mode.warn_if_trust_mode_permissive` makes it loud when
    # this opt-out is in effect, and the
    # `app.core.trust_mode.validate_trust_mode_guardrails` check refuses to
    # boot a production-like environment under any permissive combination.
    TRUST_MODE_ENABLED: bool = True
    ALLOW_LEGACY_UNPERMITTED_MCP: bool = False
    TRUST_SIGNING_KEY_ID: str = "local-dev-ed25519"
    TRUST_SIGNING_PRIVATE_KEY_B64: str = ""

    # --- Standard MCP endpoint (POST /mcp) ---
    # Spec-compliant stateless Streamable HTTP surface for standard MCP
    # clients. When self-issued auto-mint is enabled for the caller,
    # tools/call mints a bounded single-tool permit from the caller's wallet
    # before entering the governed invoke path, so the permit -> meter ->
    # receipt -> audit loop is unchanged. On by default (owner decision); it
    # always requires an API key. Set false to stop serving and advertising it.
    ENABLE_STANDARD_MCP_ENDPOINT: bool = True
    STANDARD_MCP_PERMIT_TTL_SECONDS: int = 120
    # Self-issued single-tool permit on POST /mcp when the caller did not
    # pass a permit id. Off by default for every tenant except demo, which
    # keeps minting under the demo caps. Opt in with the global flag, by
    # listing tenant labels, or by listing API key ids. A caller that is
    # not opted in is refused with self_issued_permit_auto_mint_disabled
    # and must send a permit id (POST /v1/permits) or opt in.
    MCP_AUTO_MINT_SELF_ISSUED_PERMIT: bool = False
    MCP_AUTO_MINT_SELF_ISSUED_PERMIT_TENANTS: str = ""
    MCP_AUTO_MINT_SELF_ISSUED_PERMIT_KEY_IDS: str = ""

    # Unkeyed tools/call retry safety (SEL-484 / G1, MCP issue #3394).
    # A mutating call without a client idempotency key gets a deterministic
    # key derived from wallet, API key, verified enterprise principal, tool and
    # canonical arguments. The window slides from the first call (a retry that
    # crosses a bucket edge still joins it), so a lost-response retry within
    # this many seconds replays the original receipt instead of dispatching
    # again; a refunded pre-dispatch failure is retried, not replayed.
    # Read-only tools get no derived key, so unkeyed read-only calls are
    # refused with idempotency_key_required (SEL-498); there is never a
    # random per-call key. Identical deliberate unkeyed calls inside one
    # window collapse to one dispatch; callers needing repeats must send
    # distinct keys. 0 disables derived keys, so every unkeyed call is
    # refused. The effective window is capped at the auto-permit TTL
    # (STANDARD_MCP_PERMIT_TTL_SECONDS, default 120; lower for demo): a
    # joined slot reuses its auto permit. With defaults the window is 120 s,
    # and a later identical retry runs and bills again.
    MCP_UNKEYED_RETRY_WINDOW_SECONDS: int = 300

    # Seconds the unauthenticated /health/dependencies public report is
    # reused before the probes run again. Each probe hits Postgres, Redis and
    # the dispatch-attempt summary, so without a cache an anonymous caller
    # sets the probe rate. 0 disables the cache (every request probes).
    HEALTH_DEPENDENCIES_CACHE_SECONDS: float = Field(default=15.0, ge=0, le=300)

    # Tools that never get a derived key. Where an unkeyed call would get one
    # (POST /mcp, and the demo auto-permit path on /mcp/messages and
    # /mcp/tools/{service_id}/invoke), a listed tool is refused with
    # idempotency_key_required before any permit, dispatch or debit, so a
    # retry that arrives after the retry window cannot run and bill a second
    # time. Comma-separated tool names exactly as tools/list returns them; "*"
    # lists every tool backed by a configured upstream MCP server. A name that
    # matches no tool has no effect and is logged at startup. Empty (default)
    # keeps the retry window for every mutating tool.
    MCP_IDEMPOTENCY_KEY_REQUIRED_TOOLS: str = ""

    @field_validator("MCP_UNKEYED_RETRY_WINDOW_SECONDS")
    @classmethod
    def _validate_unkeyed_retry_window(cls, value: int) -> int:
        if value < 0:
            raise ValueError(
                "MCP_UNKEYED_RETRY_WINDOW_SECONDS must be >= 0 (0 disables)"
            )
        return value

    # --- Audit chain verification bound ---
    # Upper bound on audit events one verify_audit_chain call may load and
    # walk, per wallet chain. A longer chain yields an explicit partial
    # verdict (complete=false plus a next_after_seq cursor) instead of an
    # unbounded read. Callers may ask for less via `limit`, never more.
    AUDIT_VERIFY_MAX_EVENTS: int = Field(default=1000, ge=1, le=10000)

    # --- Public MCP endpoint (POST /mcp/public) ---
    # Unauthenticated, read-only Streamable HTTP surface for MCP clients
    # that cannot hold an API key (public plugin runtimes such as ChatGPT
    # apps). Serves only verification and discovery tools; nothing behind
    # it can create signing authority, mint permits, debit wallets, change
    # governed tool registration, or reach the governed invoke path. Off by
    # default. Production-like environments refuse to boot with this true
    # (and the handler 404s there even if the flag is set): a stranger must
    # not list governed tools. Receipt verification stays on
    # /.well-known/trust-keys.json.
    ENABLE_PUBLIC_MCP_ENDPOINT: bool = False

    # --- Stripe Payment Processing ---
    STRIPE_SECRET_KEY: str = ""
    STRIPE_WEBHOOK_SECRET: str = ""
    STRIPE_PUBLISHABLE_KEY: str = ""

    # --- KYC Verification ---
    # Require KYC verification before allowing fiat top-ups (default: false for dev)
    KYC_REQUIRED_FOR_TOPUP: bool = False

    # --- Credit Exchange Rate ---
    # Credits minted per $1.00 USD settled (1000 credits = $1.00, 1 credit =
    # $0.001). This is the single source of truth: Stripe settlement mints
    # credits at this rate and /v1/billing/pricing advertises it. Do not
    # re-declare it as a module constant — a second copy silently lets the
    # advertised rate drift from the rate real money converts at.
    EXCHANGE_RATE: Decimal = Decimal("1000.0")

    @field_validator("TENANT_RLS_MODE")
    @classmethod
    def _validate_tenant_rls_mode(cls, value: str) -> str:
        """Only the two documented modes; a typo must not silently mean off."""
        normalized = (value or "").strip().lower()
        if normalized not in {"off", "enforce"}:
            raise ValueError("TENANT_RLS_MODE must be 'off' or 'enforce'")
        return normalized

    @field_validator("EXCHANGE_RATE")
    @classmethod
    def _validate_exchange_rate(cls, value: Decimal) -> Decimal:
        """Refuse a rate that cannot convert settled fiat into credits.

        Credit issuance multiplies settled fiat by this rate, so a zero or
        negative value converts a real payment into no credits (or negative
        ones). Fail at construction rather than at the first settlement.
        NaN and infinities need no check here: pydantic's Decimal parsing
        rejects them before this runs.
        """
        if value <= 0:
            raise ValueError("EXCHANGE_RATE must be a positive decimal")
        return value

    # --- Notification Service ---
    RESEND_API_KEY: str = ""
    SLACK_WEBHOOK_URL: str = ""
    # Sender for Resend email. Empty by default so no placeholder sender ships;
    # set it, to an address the operator controls, together with RESEND_API_KEY.
    ALERT_FROM_EMAIL: str = ""

    # --- Sentinel Human Approval (pauseapi.app) ---
    # Backs the per-permit requires_human_approval gate on governed invokes.
    # Real mode needs both URL and key; used only when
    # SIMULATION_MODE_HUMAN_APPROVAL=false.
    SENTINEL_API_URL: str = ""
    SENTINEL_API_KEY: str = ""
    # Forwarded to Sentinel as timeout_seconds (its magic-link expiry, 1..86400)
    # and enforced locally as the approval's expiry — Sentinel itself never
    # expires a pending approval.
    SENTINEL_APPROVAL_TIMEOUT_SECONDS: int = 300
    # >0: on first invoke, long-poll Sentinel this many seconds for an instant
    # decision before returning human_approval_pending (max 300).
    SENTINEL_WAIT_SECONDS: float = 0.0
    # Comma-separated approver list (email, mailto:, or sms:+E164). Empty defers
    # to the Sentinel tenant's default approvers.
    SENTINEL_APPROVERS: str = ""
    # Sentinel risk_level attached to approval requests: low|medium|high|critical.
    SENTINEL_RISK_LEVEL: str = "high"
    # --- Signed quotes ---
    # How long a signed price quote stays valid. A quote locks the price for
    # exactly one invoke inside this window; long enough for a human hop,
    # short enough to bound exposure to price drift. Clamped to 30..3600.
    QUOTE_TTL_SECONDS: int = 600

    # How long a human has to decide a permit REQUEST (agent asking for
    # authority) before it expires locally. Longer than the invoke gate's
    # window: the agent polls rather than holding an invoke open. Clamped to
    # Sentinel's 1..86400 bound.
    PERMIT_REQUEST_TIMEOUT_SECONDS: int = 3600

    # --- Velocity Monitoring ---
    VELOCITY_HOURLY_LIMIT: Decimal = Decimal("1000.0")
    VELOCITY_DAILY_LIMIT: Decimal = Decimal("10000.0")
    # Reserved: read into VelocityMonitor but used by no check today (there is
    # no standard-deviation detection). Changing it has no effect.
    VELOCITY_ALERT_THRESHOLD: int = 2
    VELOCITY_FREEZE_THRESHOLD: int = 3

    # --- IoT Protocol Bridge ---
    MQTT_BROKER_URL: str = "mqtt://localhost:1883"
    MQTT_DEFAULT_QOS: int = 1
    # Enforce topic-level ACLs to prevent the DJI Romo-style breach pattern
    MQTT_ENFORCE_TOPIC_ACL: bool = True

    # --- Telemetry / Autonomous PM ---
    TELEMETRY_RETENTION_HOURS: int = 168  # 7 days
    AUTO_PR_ENABLED: bool = False
    GIT_REMOTE_URL: str = ""
    GIT_BRANCH_PREFIX: str = "auto-pm/"

    # --- Media Engine ---
    MAX_UPLOAD_SIZE_MB: int = 500
    SUPPORTED_VIDEO_FORMATS: str = "mp4,mov,webm,mkv"
    CAPTION_LANGUAGE: str = "en"

    # --- Rate Limiting ---
    # Authenticated routes use the API key. The unauthenticated public MCP
    # route uses a canonical client IP plus a deployment-wide backstop.
    RATE_LIMIT_PER_MINUTE: int = 120
    # Deployment-wide anonymous ceiling, as a multiple of RATE_LIMIT_PER_MINUTE.
    RATE_LIMIT_ANONYMOUS_GLOBAL_MULTIPLIER: int = Field(default=20, ge=1)
    # Deployment-wide ceiling on requests whose credentials were not accepted,
    # as a multiple of the per-client pre-auth ceiling (ten times
    # RATE_LIMIT_PER_MINUTE). Over it, requests still reach authentication and
    # only a refused credential is answered 429.
    RATE_LIMIT_REJECTED_GLOBAL_MULTIPLIER: int = Field(default=10, ge=1)

    # --- LLM / AI Agent Intelligence ---
    # Provider: openai, azure, anthropic, ollama
    LLM_PROVIDER: str = "openai"
    LLM_API_KEY: str = ""
    LLM_MODEL: str = "gpt-4o"
    LLM_BASE_URL: str = "https://api.openai.com/v1"
    LLM_MAX_TOKENS: int = 4096
    LLM_TEMPERATURE: float = 0.7
    # Azure OpenAI specific
    AZURE_OPENAI_ENDPOINT: str = ""
    AZURE_OPENAI_DEPLOYMENT: str = ""
    # Ollama (local) specific
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "llama3"

    # --- Phase 9: WebAuthn / Passkey ---
    # Relying Party configuration for FIDO2/WebAuthn
    WEBAUTHN_RP_ID: str = "localhost"
    WEBAUTHN_RP_NAME: str = "Agent Middleware API"
    WEBAUTHN_TIMEOUT_MS: int = 60000
    WEBAUTHN_CHALLENGE_EXPIRY: int = 300
    WEBAUTHN_VERIFICATION_VALIDITY: int = 300
    WEBAUTHN_ALLOWED_ORIGINS: str = (
        "https://localhost,http://localhost:8000"  # Comma-separated
    )

    # --- Phase 9: Playwright Bridge ---
    PLAYWRIGHT_HEADLESS: bool = True
    PLAYWRIGHT_BROWSER_TYPE: str = "chromium"
    PLAYWRIGHT_TIMEOUT_MS: int = 30000
    PLAYWRIGHT_MAX_SESSIONS: int = 8
    PLAYWRIGHT_SESSION_TTL_SECONDS: int = 900

    # --- Behavioral Sandbox ---
    # Python execution backend: disabled, docker, or unsafe_host. Docker is the
    # only built-in backend intended to provide an actual process boundary.
    BEHAVIORAL_SANDBOX_PYTHON_BACKEND: str = "disabled"
    BEHAVIORAL_SANDBOX_DOCKER_IMAGE: str = "python:3.12-slim"

    # Legacy local-development escape hatch. Host Python execution is not a
    # production sandbox; keep this false unless an external isolation layer
    # such as a container runtime, gVisor, or Firecracker owns the boundary.
    ALLOW_UNSAFE_HOST_PYTHON_SANDBOX: bool = False

    # Local-development escape hatch for the outbound-URL guard
    # (app.core.url_guard): allows agent-supplied navigation/proxy targets to
    # reach loopback/RFC1918/link-local addresses (e.g. a mock server on
    # localhost). Never enable in production — it re-opens SSRF against
    # cloud metadata endpoints and internal services. Non-http(s) schemes
    # stay blocked regardless.
    ALLOW_PRIVATE_NETWORK_TARGETS: bool = False

    # Directory that AWI upload_file actions may read from. Empty (the
    # default) disables file uploads entirely; when set, requested paths are
    # resolved and must stay inside this directory, so an agent can only
    # upload files that were deliberately staged for it — not arbitrary
    # host files like credentials or keys.
    AWI_UPLOAD_DIR: str = ""

    # --- Phase 9: RAG Engine ---
    RAG_VECTOR_STORE_PATH: str = "./data/awi_vectors"
    RAG_EMBEDDING_MODEL: str = "text-embedding-3-small"
    RAG_EMBEDDING_DIMENSION: int = 1536

    # --- Simulation Mode ---
    # Per-service flag. True = use the frozen mock/synthetic implementation.
    # False is reserved for an explicitly approved real adapter and otherwise
    # raises NotImplementedError. Production-like deployments also disable the
    # proof-surface routers. See docs/PROOF_SURFACES.md.
    SIMULATION_MODE_ORACLE: bool = True
    SIMULATION_MODE_RED_TEAM: bool = True
    SIMULATION_MODE_RTAAS: bool = True
    SIMULATION_MODE_MEDIA_ENGINE: bool = True
    SIMULATION_MODE_IOT_BRIDGE: bool = True
    SIMULATION_MODE_TELEMETRY_PM: bool = True
    SIMULATION_MODE_AGENT_COMMS: bool = True
    SIMULATION_MODE_CONTENT_FACTORY: bool = True
    # Frozen proof-surface categories whose only registered tools are preview
    # stubs (app/services/mcp_phase9_tools.py returns a contract-only response
    # and wires no side effects). They sit in pricing.PROOF_SURFACE_CATEGORIES
    # and their routers are in PROOF_SURFACE_ROUTERS, so the runtime has to
    # report them as simulated: without a flag here a require_real_effects
    # wallet policy would let one of those stubs through as a real effect.
    SIMULATION_MODE_PROTOCOL_GEN: bool = True
    SIMULATION_MODE_SANDBOX: bool = True
    # Human-approval gate. Simulated approvals auto-approve (marked simulated)
    # in local/dev only; production-like environments fail closed instead of
    # honoring a simulated approval. False requires SENTINEL_API_URL + KEY.
    SIMULATION_MODE_HUMAN_APPROVAL: bool = True

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        # Validation errors must never echo the offending input: several
        # settings are credentials (bearer tokens, keys), and a startup
        # traceback carrying one would leak it into logs.
        hide_input_in_errors=True,
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


def public_api_origin() -> str:
    """Absolute public API origin from PUBLIC_URL (empty when unset).

    A local instance must never advertise a guessed public address.
    """
    return (get_settings().PUBLIC_URL or "").strip().rstrip("/")


def receipt_issuer() -> str:
    """Stable label for exported evidence, independent of network routing."""
    return get_settings().RECEIPT_ISSUER.strip().rstrip("/") or public_api_origin()
