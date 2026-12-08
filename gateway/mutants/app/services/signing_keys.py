from __future__ import annotations

import logging

import base64
import binascii
import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import Settings, get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import SigningKeyModel


logger = logging.getLogger(__name__)
from mutmut.mutation.trampoline import wrap_in_trampoline as _mutmut_mutated, MutantDict


from mutmut.mutation.trampoline import get_class_attribute as _mutmut_get_class_attribute


class SigningKeyError(RuntimeError):
    """Raised when trust-plane signing or verification cannot proceed."""
mutants_xǁSigningKeyUnavailableErrorǁ__init____mutmut: MutantDict = {}  # type: ignore # mutmut generated


class SigningKeyUnavailableError(SigningKeyError):
    """The configured signing key cannot sign, found before any effect.

    Raised only by :meth:`SigningKeyService.assert_ready_to_sign`, which the
    governed pipelines call before they reserve budget or charge a wallet.
    Nothing has been recorded when this is raised, so a caller may retry the
    same idempotency key (on a replica whose key can sign). It is deliberately
    its own type: a plain :class:`SigningKeyError` raised after a charge must
    never be read as retryable. ``cause`` keeps the underlying reason for the
    server log; the wire only ever carries ``reason``.
    """

    reason = "signing_key_unavailable"

    @_mutmut_mutated(mutants_xǁSigningKeyUnavailableErrorǁ__init____mutmut)
    def __init__(self, cause: str) -> None:
        self.cause = cause
        super().__init__(self.reason)

    def xǁSigningKeyUnavailableErrorǁ__init____mutmut_orig(self, cause: str) -> None:
        self.cause = cause
        super().__init__(self.reason)

    def xǁSigningKeyUnavailableErrorǁ__init____mutmut_1(self, cause: str) -> None:
        self.cause = None
        super().__init__(self.reason)

    def xǁSigningKeyUnavailableErrorǁ__init____mutmut_2(self, cause: str) -> None:
        self.cause = cause
        super().__init__(None)

mutants_xǁSigningKeyUnavailableErrorǁ__init____mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyUnavailableError, 'xǁSigningKeyUnavailableErrorǁ__init____mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyUnavailableErrorǁ__init____mutmut['xǁSigningKeyUnavailableErrorǁ__init____mutmut_1'] = _mutmut_get_class_attribute(SigningKeyUnavailableError, 'xǁSigningKeyUnavailableErrorǁ__init____mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyUnavailableErrorǁ__init____mutmut['xǁSigningKeyUnavailableErrorǁ__init____mutmut_2'] = _mutmut_get_class_attribute(SigningKeyUnavailableError, 'xǁSigningKeyUnavailableErrorǁ__init____mutmut_2') # type: ignore # mutmut generated


# Names the exact byte-level contract :func:`canonical_json` implements, so an
# independent verifier can state which rules it was written against. Bump only
# when the bytes a signature covers change shape — never for additive fields,
# which are already handled by signing them only when present.
RECEIPT_CANONICALIZATION = "awi-canonical-json/1"
mutants_x__decode_private_key__mutmut: MutantDict = {}  # type: ignore # mutmut generated


@_mutmut_mutated(mutants_x__decode_private_key__mutmut)
def _decode_private_key(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(configured, validate=True)
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("invalid_trust_signing_private_key") from exc


def x__decode_private_key__mutmut_orig(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(configured, validate=True)
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("invalid_trust_signing_private_key") from exc


def x__decode_private_key__mutmut_1(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = None
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("invalid_trust_signing_private_key") from exc


def x__decode_private_key__mutmut_2(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(None, validate=True)
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("invalid_trust_signing_private_key") from exc


def x__decode_private_key__mutmut_3(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(configured, validate=None)
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("invalid_trust_signing_private_key") from exc


def x__decode_private_key__mutmut_4(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(validate=True)
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("invalid_trust_signing_private_key") from exc


def x__decode_private_key__mutmut_5(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(configured, )
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("invalid_trust_signing_private_key") from exc


def x__decode_private_key__mutmut_6(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(configured, validate=False)
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("invalid_trust_signing_private_key") from exc


def x__decode_private_key__mutmut_7(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(configured, validate=True)
        return Ed25519PrivateKey.from_private_bytes(None)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("invalid_trust_signing_private_key") from exc


def x__decode_private_key__mutmut_8(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(configured, validate=True)
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError(None) from exc


def x__decode_private_key__mutmut_9(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(configured, validate=True)
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("XXinvalid_trust_signing_private_keyXX") from exc


def x__decode_private_key__mutmut_10(configured: str) -> Ed25519PrivateKey:
    """Decode strict base64 Ed25519 seed material without exposing it."""

    try:
        raw = base64.b64decode(configured, validate=True)
        return Ed25519PrivateKey.from_private_bytes(raw)
    except (binascii.Error, ValueError) as exc:
        raise SigningKeyError("INVALID_TRUST_SIGNING_PRIVATE_KEY") from exc

mutants_x__decode_private_key__mutmut['_mutmut_orig'] = x__decode_private_key__mutmut_orig # type: ignore # mutmut generated
mutants_x__decode_private_key__mutmut['x__decode_private_key__mutmut_1'] = x__decode_private_key__mutmut_1 # type: ignore # mutmut generated
mutants_x__decode_private_key__mutmut['x__decode_private_key__mutmut_2'] = x__decode_private_key__mutmut_2 # type: ignore # mutmut generated
mutants_x__decode_private_key__mutmut['x__decode_private_key__mutmut_3'] = x__decode_private_key__mutmut_3 # type: ignore # mutmut generated
mutants_x__decode_private_key__mutmut['x__decode_private_key__mutmut_4'] = x__decode_private_key__mutmut_4 # type: ignore # mutmut generated
mutants_x__decode_private_key__mutmut['x__decode_private_key__mutmut_5'] = x__decode_private_key__mutmut_5 # type: ignore # mutmut generated
mutants_x__decode_private_key__mutmut['x__decode_private_key__mutmut_6'] = x__decode_private_key__mutmut_6 # type: ignore # mutmut generated
mutants_x__decode_private_key__mutmut['x__decode_private_key__mutmut_7'] = x__decode_private_key__mutmut_7 # type: ignore # mutmut generated
mutants_x__decode_private_key__mutmut['x__decode_private_key__mutmut_8'] = x__decode_private_key__mutmut_8 # type: ignore # mutmut generated
mutants_x__decode_private_key__mutmut['x__decode_private_key__mutmut_9'] = x__decode_private_key__mutmut_9 # type: ignore # mutmut generated
mutants_x__decode_private_key__mutmut['x__decode_private_key__mutmut_10'] = x__decode_private_key__mutmut_10 # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut: MutantDict = {}  # type: ignore # mutmut generated


@_mutmut_mutated(mutants_x_validate_signing_key_configuration__mutmut)
def validate_signing_key_configuration(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("trust_signing_private_key_required")
    return "ephemeral"


def x_validate_signing_key_configuration__mutmut_orig(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("trust_signing_private_key_required")
    return "ephemeral"


def x_validate_signing_key_configuration__mutmut_1(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = None
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("trust_signing_private_key_required")
    return "ephemeral"


def x_validate_signing_key_configuration__mutmut_2(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings and get_settings()
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("trust_signing_private_key_required")
    return "ephemeral"


def x_validate_signing_key_configuration__mutmut_3(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    configured = None
    if configured:
        _decode_private_key(configured)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("trust_signing_private_key_required")
    return "ephemeral"


def x_validate_signing_key_configuration__mutmut_4(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(None)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("trust_signing_private_key_required")
    return "ephemeral"


def x_validate_signing_key_configuration__mutmut_5(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "XXloadedXX"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("trust_signing_private_key_required")
    return "ephemeral"


def x_validate_signing_key_configuration__mutmut_6(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "LOADED"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("trust_signing_private_key_required")
    return "ephemeral"


def x_validate_signing_key_configuration__mutmut_7(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError(None)
    return "ephemeral"


def x_validate_signing_key_configuration__mutmut_8(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("XXtrust_signing_private_key_requiredXX")
    return "ephemeral"


def x_validate_signing_key_configuration__mutmut_9(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("TRUST_SIGNING_PRIVATE_KEY_REQUIRED")
    return "ephemeral"


def x_validate_signing_key_configuration__mutmut_10(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("trust_signing_private_key_required")
    return "XXephemeralXX"


def x_validate_signing_key_configuration__mutmut_11(settings: Settings | None = None) -> str:
    """Validate configured signing material without touching durable state.

    Returns a non-secret state for startup logs and dependency health. The
    configured value must be strict base64 that decodes to the 32-byte seed
    accepted by ``Ed25519PrivateKey.from_private_bytes``.
    """

    settings = settings or get_settings()
    configured = settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
    if configured:
        _decode_private_key(configured)
        return "loaded"
    if settings.TRUST_MODE_ENABLED:
        raise SigningKeyError("trust_signing_private_key_required")
    return "EPHEMERAL"

mutants_x_validate_signing_key_configuration__mutmut['_mutmut_orig'] = x_validate_signing_key_configuration__mutmut_orig # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut['x_validate_signing_key_configuration__mutmut_1'] = x_validate_signing_key_configuration__mutmut_1 # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut['x_validate_signing_key_configuration__mutmut_2'] = x_validate_signing_key_configuration__mutmut_2 # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut['x_validate_signing_key_configuration__mutmut_3'] = x_validate_signing_key_configuration__mutmut_3 # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut['x_validate_signing_key_configuration__mutmut_4'] = x_validate_signing_key_configuration__mutmut_4 # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut['x_validate_signing_key_configuration__mutmut_5'] = x_validate_signing_key_configuration__mutmut_5 # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut['x_validate_signing_key_configuration__mutmut_6'] = x_validate_signing_key_configuration__mutmut_6 # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut['x_validate_signing_key_configuration__mutmut_7'] = x_validate_signing_key_configuration__mutmut_7 # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut['x_validate_signing_key_configuration__mutmut_8'] = x_validate_signing_key_configuration__mutmut_8 # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut['x_validate_signing_key_configuration__mutmut_9'] = x_validate_signing_key_configuration__mutmut_9 # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut['x_validate_signing_key_configuration__mutmut_10'] = x_validate_signing_key_configuration__mutmut_10 # type: ignore # mutmut generated
mutants_x_validate_signing_key_configuration__mutmut['x_validate_signing_key_configuration__mutmut_11'] = x_validate_signing_key_configuration__mutmut_11 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut: MutantDict = {}  # type: ignore # mutmut generated


@_mutmut_mutated(mutants_x__normalize_for_canonical__mutmut)
def _normalize_for_canonical(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_orig(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_1(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = None
        return format(normalized, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_2(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(None, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_3(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, None)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_4(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format("f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_5(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, )
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_6(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, "XXfXX")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_7(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, "F")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_8(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, "f")
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_9(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = None
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_10(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=None)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_11(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(None).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_12(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(None): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_13(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(None) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(v) for v in value]
    return value


def x__normalize_for_canonical__mutmut_14(value: Any) -> Any:
    """Map Decimal/datetime to strings; leave JSON-native types alone.

    Shared by the current JCS serializer so typed pre-map matches RFC 8785
    Appendix D/E style before JCS emission.
    """
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return format(normalized, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_for_canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_canonical(None) for v in value]
    return value

mutants_x__normalize_for_canonical__mutmut['_mutmut_orig'] = x__normalize_for_canonical__mutmut_orig # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_1'] = x__normalize_for_canonical__mutmut_1 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_2'] = x__normalize_for_canonical__mutmut_2 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_3'] = x__normalize_for_canonical__mutmut_3 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_4'] = x__normalize_for_canonical__mutmut_4 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_5'] = x__normalize_for_canonical__mutmut_5 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_6'] = x__normalize_for_canonical__mutmut_6 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_7'] = x__normalize_for_canonical__mutmut_7 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_8'] = x__normalize_for_canonical__mutmut_8 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_9'] = x__normalize_for_canonical__mutmut_9 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_10'] = x__normalize_for_canonical__mutmut_10 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_11'] = x__normalize_for_canonical__mutmut_11 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_12'] = x__normalize_for_canonical__mutmut_12 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_13'] = x__normalize_for_canonical__mutmut_13 # type: ignore # mutmut generated
mutants_x__normalize_for_canonical__mutmut['x__normalize_for_canonical__mutmut_14'] = x__normalize_for_canonical__mutmut_14 # type: ignore # mutmut generated
mutants_x_canonical_json__mutmut: MutantDict = {}  # type: ignore # mutmut generated


@_mutmut_mutated(mutants_x_canonical_json__mutmut)
def canonical_json(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Serialize a payload into RFC 8785 (JCS) JSON before hashing or signing.

    ``Decimal`` and ``datetime`` values are mapped to strings first (RFC 8785
    Appendix D/E style), then the JSON-native tree is emitted with strict JCS
    rules: ECMAScript number serialization, UTF-16BE key order, UTF-8 strings.
    ``ensure_ascii`` and ``allow_nan`` are retained for call-site compatibility;
    JCS has fixed rules for both (UTF-8 string contents; NaN/Infinity rejected).
    """
    from app.services.jcs import dumps_text

    del ensure_ascii, allow_nan  # JCS has fixed rules; kwargs kept for API compat.
    return dumps_text(_normalize_for_canonical(payload))


def x_canonical_json__mutmut_orig(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Serialize a payload into RFC 8785 (JCS) JSON before hashing or signing.

    ``Decimal`` and ``datetime`` values are mapped to strings first (RFC 8785
    Appendix D/E style), then the JSON-native tree is emitted with strict JCS
    rules: ECMAScript number serialization, UTF-16BE key order, UTF-8 strings.
    ``ensure_ascii`` and ``allow_nan`` are retained for call-site compatibility;
    JCS has fixed rules for both (UTF-8 string contents; NaN/Infinity rejected).
    """
    from app.services.jcs import dumps_text

    del ensure_ascii, allow_nan  # JCS has fixed rules; kwargs kept for API compat.
    return dumps_text(_normalize_for_canonical(payload))


def x_canonical_json__mutmut_1(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = False,
    allow_nan: bool = True,
) -> str:
    """Serialize a payload into RFC 8785 (JCS) JSON before hashing or signing.

    ``Decimal`` and ``datetime`` values are mapped to strings first (RFC 8785
    Appendix D/E style), then the JSON-native tree is emitted with strict JCS
    rules: ECMAScript number serialization, UTF-16BE key order, UTF-8 strings.
    ``ensure_ascii`` and ``allow_nan`` are retained for call-site compatibility;
    JCS has fixed rules for both (UTF-8 string contents; NaN/Infinity rejected).
    """
    from app.services.jcs import dumps_text

    del ensure_ascii, allow_nan  # JCS has fixed rules; kwargs kept for API compat.
    return dumps_text(_normalize_for_canonical(payload))


def x_canonical_json__mutmut_2(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = False,
) -> str:
    """Serialize a payload into RFC 8785 (JCS) JSON before hashing or signing.

    ``Decimal`` and ``datetime`` values are mapped to strings first (RFC 8785
    Appendix D/E style), then the JSON-native tree is emitted with strict JCS
    rules: ECMAScript number serialization, UTF-16BE key order, UTF-8 strings.
    ``ensure_ascii`` and ``allow_nan`` are retained for call-site compatibility;
    JCS has fixed rules for both (UTF-8 string contents; NaN/Infinity rejected).
    """
    from app.services.jcs import dumps_text

    del ensure_ascii, allow_nan  # JCS has fixed rules; kwargs kept for API compat.
    return dumps_text(_normalize_for_canonical(payload))


def x_canonical_json__mutmut_3(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Serialize a payload into RFC 8785 (JCS) JSON before hashing or signing.

    ``Decimal`` and ``datetime`` values are mapped to strings first (RFC 8785
    Appendix D/E style), then the JSON-native tree is emitted with strict JCS
    rules: ECMAScript number serialization, UTF-16BE key order, UTF-8 strings.
    ``ensure_ascii`` and ``allow_nan`` are retained for call-site compatibility;
    JCS has fixed rules for both (UTF-8 string contents; NaN/Infinity rejected).
    """
    from app.services.jcs import dumps_text

    del ensure_ascii, allow_nan  # JCS has fixed rules; kwargs kept for API compat.
    return dumps_text(None)


def x_canonical_json__mutmut_4(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Serialize a payload into RFC 8785 (JCS) JSON before hashing or signing.

    ``Decimal`` and ``datetime`` values are mapped to strings first (RFC 8785
    Appendix D/E style), then the JSON-native tree is emitted with strict JCS
    rules: ECMAScript number serialization, UTF-16BE key order, UTF-8 strings.
    ``ensure_ascii`` and ``allow_nan`` are retained for call-site compatibility;
    JCS has fixed rules for both (UTF-8 string contents; NaN/Infinity rejected).
    """
    from app.services.jcs import dumps_text

    del ensure_ascii, allow_nan  # JCS has fixed rules; kwargs kept for API compat.
    return dumps_text(_normalize_for_canonical(None))

mutants_x_canonical_json__mutmut['_mutmut_orig'] = x_canonical_json__mutmut_orig # type: ignore # mutmut generated
mutants_x_canonical_json__mutmut['x_canonical_json__mutmut_1'] = x_canonical_json__mutmut_1 # type: ignore # mutmut generated
mutants_x_canonical_json__mutmut['x_canonical_json__mutmut_2'] = x_canonical_json__mutmut_2 # type: ignore # mutmut generated
mutants_x_canonical_json__mutmut['x_canonical_json__mutmut_3'] = x_canonical_json__mutmut_3 # type: ignore # mutmut generated
mutants_x_canonical_json__mutmut['x_canonical_json__mutmut_4'] = x_canonical_json__mutmut_4 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut: MutantDict = {}  # type: ignore # mutmut generated


@_mutmut_mutated(mutants_x_legacy_canonical_json__mutmut)
def legacy_canonical_json(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_orig(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_1(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = False,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_2(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = False,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_3(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = None
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_4(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(None, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_5(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, None)
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_6(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format("f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_7(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, )
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_8(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "XXfXX")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_9(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "F")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_10(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is not None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_11(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = None
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_12(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=None)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_13(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(None).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_14(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(None): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_15(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(None) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_16(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(None)}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_17(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(None) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_18(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        None,
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_19(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=None,
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_20(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=None,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_21(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=None,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_22(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=None,
    )


def x_legacy_canonical_json__mutmut_23(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_24(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_25(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_26(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_27(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        )


def x_legacy_canonical_json__mutmut_28(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(None),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_29(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=("XX,XX", ":"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_30(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", "XX:XX"),
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )


def x_legacy_canonical_json__mutmut_31(
    payload: dict[str, Any],
    *,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    """Pre-JCS serializer used by receipts signed before the RFC 8785 cutover.

    Matches the historical ``json.dumps(..., sort_keys=True, separators=(',',
    ':'), ensure_ascii=True)`` path so those signatures still verify. New
    signatures must use :func:`canonical_json` only.
    """

    def normalize(value: Any) -> Any:
        if isinstance(value, Decimal):
            normalized = value.normalize()
            return format(normalized, "f")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value

    return json.dumps(
        normalize(payload),
        separators=(",", ":"),
        sort_keys=False,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )

mutants_x_legacy_canonical_json__mutmut['_mutmut_orig'] = x_legacy_canonical_json__mutmut_orig # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_1'] = x_legacy_canonical_json__mutmut_1 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_2'] = x_legacy_canonical_json__mutmut_2 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_3'] = x_legacy_canonical_json__mutmut_3 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_4'] = x_legacy_canonical_json__mutmut_4 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_5'] = x_legacy_canonical_json__mutmut_5 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_6'] = x_legacy_canonical_json__mutmut_6 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_7'] = x_legacy_canonical_json__mutmut_7 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_8'] = x_legacy_canonical_json__mutmut_8 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_9'] = x_legacy_canonical_json__mutmut_9 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_10'] = x_legacy_canonical_json__mutmut_10 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_11'] = x_legacy_canonical_json__mutmut_11 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_12'] = x_legacy_canonical_json__mutmut_12 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_13'] = x_legacy_canonical_json__mutmut_13 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_14'] = x_legacy_canonical_json__mutmut_14 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_15'] = x_legacy_canonical_json__mutmut_15 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_16'] = x_legacy_canonical_json__mutmut_16 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_17'] = x_legacy_canonical_json__mutmut_17 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_18'] = x_legacy_canonical_json__mutmut_18 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_19'] = x_legacy_canonical_json__mutmut_19 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_20'] = x_legacy_canonical_json__mutmut_20 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_21'] = x_legacy_canonical_json__mutmut_21 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_22'] = x_legacy_canonical_json__mutmut_22 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_23'] = x_legacy_canonical_json__mutmut_23 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_24'] = x_legacy_canonical_json__mutmut_24 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_25'] = x_legacy_canonical_json__mutmut_25 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_26'] = x_legacy_canonical_json__mutmut_26 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_27'] = x_legacy_canonical_json__mutmut_27 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_28'] = x_legacy_canonical_json__mutmut_28 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_29'] = x_legacy_canonical_json__mutmut_29 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_30'] = x_legacy_canonical_json__mutmut_30 # type: ignore # mutmut generated
mutants_x_legacy_canonical_json__mutmut['x_legacy_canonical_json__mutmut_31'] = x_legacy_canonical_json__mutmut_31 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut: MutantDict = {}  # type: ignore # mutmut generated


@_mutmut_mutated(mutants_x_signing_message_candidates__mutmut)
def signing_message_candidates(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_orig(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_1(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(None).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_2(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode(None)).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_3(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(None).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_4(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("XXutf-8XX")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_5(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("UTF-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_6(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode(None)
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_7(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(None).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_8(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("XXutf-8XX")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_9(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("UTF-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_10(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = None
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_11(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = None
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_12(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(None, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_13(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, None)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_14(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_15(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, )
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_16(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_17(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(None)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_18(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "XXpayload_hashXX" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_19(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "PAYLOAD_HASH" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_20(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" not in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_21(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = None
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_22(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k == "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_23(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "XXpayload_hashXX"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_24(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "PAYLOAD_HASH"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_25(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = None
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_26(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["XXpayload_hashXX"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_27(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["PAYLOAD_HASH"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_28(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(None, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_29(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, None)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_30(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_31(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, )
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_32(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                break
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_33(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = None
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_34(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(None, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_35(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, None)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_36(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_37(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, )
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_38(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_39(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(None)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_40(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = None
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_41(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = None
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_42(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message in seen:
            seen.add(message)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_43(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(None)
            unique.append(message)
    return unique


def x_signing_message_candidates__mutmut_44(payload: dict[str, Any]) -> list[bytes]:
    """Return UTF-8 message bytes to try when verifying a signature.

    Prefer current JCS bytes; fall back to the pre-JCS ``json.dumps`` form so
    historical float / non-ASCII signatures keep verifying after the cutover.

    Two ``payload_hash`` layouts are tried when that field is present:

    * **as-is** — keep the caller's embedded hash. Audit signing hashes the
      event body first, then ``sign_payload_with_key_id`` adds ``alg`` / ``kid``
      without replacing the hash; rebuilding over those fields would break
      chain verify.
    * **rebuilt** — recompute the hash under the same serializer that emits
      the message. ``ReceiptService`` / ``PermitService``
      ``_verification_payload`` always re-embed a fresh JCS hash; without a
      per-layout rebuild, the legacy candidate would never match a pre-cutover
      receipt/permit signature.
    """
    from app.services.jcs import CanonicalizationError

    def _hash_with(serializer: Any, body: dict[str, Any]) -> str:
        return hashlib.sha256(serializer(body).encode("utf-8")).hexdigest()

    def _try(serializer: Any, body: dict[str, Any]) -> bytes | None:
        try:
            return serializer(body).encode("utf-8")
        except (CanonicalizationError, TypeError, ValueError):
            return None

    candidates: list[bytes] = []
    for serializer in (canonical_json, legacy_canonical_json):
        message = _try(serializer, payload)
        if message is not None:
            candidates.append(message)
        if "payload_hash" in payload:
            # Rebuild under this serializer; catch errors so a JCS failure
            # cannot abort before the legacy serializer is tried.
            try:
                rebuilt = {k: v for k, v in payload.items() if k != "payload_hash"}
                rebuilt["payload_hash"] = _hash_with(serializer, rebuilt)
            except (CanonicalizationError, TypeError, ValueError):
                continue
            message = _try(serializer, rebuilt)
            if message is not None:
                candidates.append(message)
    seen: set[bytes] = set()
    unique: list[bytes] = []
    for message in candidates:
        if message not in seen:
            seen.add(message)
            unique.append(None)
    return unique

mutants_x_signing_message_candidates__mutmut['_mutmut_orig'] = x_signing_message_candidates__mutmut_orig # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_1'] = x_signing_message_candidates__mutmut_1 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_2'] = x_signing_message_candidates__mutmut_2 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_3'] = x_signing_message_candidates__mutmut_3 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_4'] = x_signing_message_candidates__mutmut_4 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_5'] = x_signing_message_candidates__mutmut_5 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_6'] = x_signing_message_candidates__mutmut_6 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_7'] = x_signing_message_candidates__mutmut_7 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_8'] = x_signing_message_candidates__mutmut_8 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_9'] = x_signing_message_candidates__mutmut_9 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_10'] = x_signing_message_candidates__mutmut_10 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_11'] = x_signing_message_candidates__mutmut_11 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_12'] = x_signing_message_candidates__mutmut_12 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_13'] = x_signing_message_candidates__mutmut_13 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_14'] = x_signing_message_candidates__mutmut_14 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_15'] = x_signing_message_candidates__mutmut_15 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_16'] = x_signing_message_candidates__mutmut_16 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_17'] = x_signing_message_candidates__mutmut_17 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_18'] = x_signing_message_candidates__mutmut_18 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_19'] = x_signing_message_candidates__mutmut_19 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_20'] = x_signing_message_candidates__mutmut_20 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_21'] = x_signing_message_candidates__mutmut_21 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_22'] = x_signing_message_candidates__mutmut_22 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_23'] = x_signing_message_candidates__mutmut_23 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_24'] = x_signing_message_candidates__mutmut_24 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_25'] = x_signing_message_candidates__mutmut_25 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_26'] = x_signing_message_candidates__mutmut_26 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_27'] = x_signing_message_candidates__mutmut_27 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_28'] = x_signing_message_candidates__mutmut_28 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_29'] = x_signing_message_candidates__mutmut_29 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_30'] = x_signing_message_candidates__mutmut_30 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_31'] = x_signing_message_candidates__mutmut_31 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_32'] = x_signing_message_candidates__mutmut_32 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_33'] = x_signing_message_candidates__mutmut_33 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_34'] = x_signing_message_candidates__mutmut_34 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_35'] = x_signing_message_candidates__mutmut_35 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_36'] = x_signing_message_candidates__mutmut_36 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_37'] = x_signing_message_candidates__mutmut_37 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_38'] = x_signing_message_candidates__mutmut_38 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_39'] = x_signing_message_candidates__mutmut_39 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_40'] = x_signing_message_candidates__mutmut_40 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_41'] = x_signing_message_candidates__mutmut_41 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_42'] = x_signing_message_candidates__mutmut_42 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_43'] = x_signing_message_candidates__mutmut_43 # type: ignore # mutmut generated
mutants_x_signing_message_candidates__mutmut['x_signing_message_candidates__mutmut_44'] = x_signing_message_candidates__mutmut_44 # type: ignore # mutmut generated
mutants_x_sha256_hex__mutmut: MutantDict = {}  # type: ignore # mutmut generated


@_mutmut_mutated(mutants_x_sha256_hex__mutmut)
def sha256_hex(payload: dict[str, Any] | str | bytes) -> str:
    """Hash with the current JCS serializer (new writes only)."""
    if isinstance(payload, dict):
        data = canonical_json(payload).encode()
    elif isinstance(payload, str):
        data = payload.encode()
    else:
        data = payload
    return hashlib.sha256(data).hexdigest()


def x_sha256_hex__mutmut_orig(payload: dict[str, Any] | str | bytes) -> str:
    """Hash with the current JCS serializer (new writes only)."""
    if isinstance(payload, dict):
        data = canonical_json(payload).encode()
    elif isinstance(payload, str):
        data = payload.encode()
    else:
        data = payload
    return hashlib.sha256(data).hexdigest()


def x_sha256_hex__mutmut_1(payload: dict[str, Any] | str | bytes) -> str:
    """Hash with the current JCS serializer (new writes only)."""
    if isinstance(payload, dict):
        data = None
    elif isinstance(payload, str):
        data = payload.encode()
    else:
        data = payload
    return hashlib.sha256(data).hexdigest()


def x_sha256_hex__mutmut_2(payload: dict[str, Any] | str | bytes) -> str:
    """Hash with the current JCS serializer (new writes only)."""
    if isinstance(payload, dict):
        data = canonical_json(None).encode()
    elif isinstance(payload, str):
        data = payload.encode()
    else:
        data = payload
    return hashlib.sha256(data).hexdigest()


def x_sha256_hex__mutmut_3(payload: dict[str, Any] | str | bytes) -> str:
    """Hash with the current JCS serializer (new writes only)."""
    if isinstance(payload, dict):
        data = canonical_json(payload).encode()
    elif isinstance(payload, str):
        data = None
    else:
        data = payload
    return hashlib.sha256(data).hexdigest()


def x_sha256_hex__mutmut_4(payload: dict[str, Any] | str | bytes) -> str:
    """Hash with the current JCS serializer (new writes only)."""
    if isinstance(payload, dict):
        data = canonical_json(payload).encode()
    elif isinstance(payload, str):
        data = payload.encode()
    else:
        data = None
    return hashlib.sha256(data).hexdigest()


def x_sha256_hex__mutmut_5(payload: dict[str, Any] | str | bytes) -> str:
    """Hash with the current JCS serializer (new writes only)."""
    if isinstance(payload, dict):
        data = canonical_json(payload).encode()
    elif isinstance(payload, str):
        data = payload.encode()
    else:
        data = payload
    return hashlib.sha256(None).hexdigest()

mutants_x_sha256_hex__mutmut['_mutmut_orig'] = x_sha256_hex__mutmut_orig # type: ignore # mutmut generated
mutants_x_sha256_hex__mutmut['x_sha256_hex__mutmut_1'] = x_sha256_hex__mutmut_1 # type: ignore # mutmut generated
mutants_x_sha256_hex__mutmut['x_sha256_hex__mutmut_2'] = x_sha256_hex__mutmut_2 # type: ignore # mutmut generated
mutants_x_sha256_hex__mutmut['x_sha256_hex__mutmut_3'] = x_sha256_hex__mutmut_3 # type: ignore # mutmut generated
mutants_x_sha256_hex__mutmut['x_sha256_hex__mutmut_4'] = x_sha256_hex__mutmut_4 # type: ignore # mutmut generated
mutants_x_sha256_hex__mutmut['x_sha256_hex__mutmut_5'] = x_sha256_hex__mutmut_5 # type: ignore # mutmut generated
mutants_x_payload_hash_matches__mutmut: MutantDict = {}  # type: ignore # mutmut generated


@_mutmut_mutated(mutants_x_payload_hash_matches__mutmut)
def payload_hash_matches(payload: dict[str, Any], expected: str) -> bool:
    """True if ``expected`` matches JCS or pre-JCS bytes of ``payload``.

    Used when matching a stored ``payload_hash`` that may predate the RFC 8785
    cutover (floats / non-ASCII differ between the two serializers).
    """
    for message in signing_message_candidates(payload):
        if hashlib.sha256(message).hexdigest() == expected:
            return True
    return False


def x_payload_hash_matches__mutmut_orig(payload: dict[str, Any], expected: str) -> bool:
    """True if ``expected`` matches JCS or pre-JCS bytes of ``payload``.

    Used when matching a stored ``payload_hash`` that may predate the RFC 8785
    cutover (floats / non-ASCII differ between the two serializers).
    """
    for message in signing_message_candidates(payload):
        if hashlib.sha256(message).hexdigest() == expected:
            return True
    return False


def x_payload_hash_matches__mutmut_1(payload: dict[str, Any], expected: str) -> bool:
    """True if ``expected`` matches JCS or pre-JCS bytes of ``payload``.

    Used when matching a stored ``payload_hash`` that may predate the RFC 8785
    cutover (floats / non-ASCII differ between the two serializers).
    """
    for message in signing_message_candidates(None):
        if hashlib.sha256(message).hexdigest() == expected:
            return True
    return False


def x_payload_hash_matches__mutmut_2(payload: dict[str, Any], expected: str) -> bool:
    """True if ``expected`` matches JCS or pre-JCS bytes of ``payload``.

    Used when matching a stored ``payload_hash`` that may predate the RFC 8785
    cutover (floats / non-ASCII differ between the two serializers).
    """
    for message in signing_message_candidates(payload):
        if hashlib.sha256(None).hexdigest() == expected:
            return True
    return False


def x_payload_hash_matches__mutmut_3(payload: dict[str, Any], expected: str) -> bool:
    """True if ``expected`` matches JCS or pre-JCS bytes of ``payload``.

    Used when matching a stored ``payload_hash`` that may predate the RFC 8785
    cutover (floats / non-ASCII differ between the two serializers).
    """
    for message in signing_message_candidates(payload):
        if hashlib.sha256(message).hexdigest() != expected:
            return True
    return False


def x_payload_hash_matches__mutmut_4(payload: dict[str, Any], expected: str) -> bool:
    """True if ``expected`` matches JCS or pre-JCS bytes of ``payload``.

    Used when matching a stored ``payload_hash`` that may predate the RFC 8785
    cutover (floats / non-ASCII differ between the two serializers).
    """
    for message in signing_message_candidates(payload):
        if hashlib.sha256(message).hexdigest() == expected:
            return False
    return False


def x_payload_hash_matches__mutmut_5(payload: dict[str, Any], expected: str) -> bool:
    """True if ``expected`` matches JCS or pre-JCS bytes of ``payload``.

    Used when matching a stored ``payload_hash`` that may predate the RFC 8785
    cutover (floats / non-ASCII differ between the two serializers).
    """
    for message in signing_message_candidates(payload):
        if hashlib.sha256(message).hexdigest() == expected:
            return True
    return True

mutants_x_payload_hash_matches__mutmut['_mutmut_orig'] = x_payload_hash_matches__mutmut_orig # type: ignore # mutmut generated
mutants_x_payload_hash_matches__mutmut['x_payload_hash_matches__mutmut_1'] = x_payload_hash_matches__mutmut_1 # type: ignore # mutmut generated
mutants_x_payload_hash_matches__mutmut['x_payload_hash_matches__mutmut_2'] = x_payload_hash_matches__mutmut_2 # type: ignore # mutmut generated
mutants_x_payload_hash_matches__mutmut['x_payload_hash_matches__mutmut_3'] = x_payload_hash_matches__mutmut_3 # type: ignore # mutmut generated
mutants_x_payload_hash_matches__mutmut['x_payload_hash_matches__mutmut_4'] = x_payload_hash_matches__mutmut_4 # type: ignore # mutmut generated
mutants_x_payload_hash_matches__mutmut['x_payload_hash_matches__mutmut_5'] = x_payload_hash_matches__mutmut_5 # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ__init____mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_public_key_b64__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁoffline_key_identity__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut: MutantDict = {}  # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut: MutantDict = {}  # type: ignore # mutmut generated


class SigningKeyService:
    """Ed25519 signing helper with DB-backed public key metadata."""

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁ__init____mutmut)
    def __init__(self) -> None:
        self._settings = get_settings()
        self._private_key: Ed25519PrivateKey | None = None
        self._key_id = self._settings.TRUST_SIGNING_KEY_ID

    def xǁSigningKeyServiceǁ__init____mutmut_orig(self) -> None:
        self._settings = get_settings()
        self._private_key: Ed25519PrivateKey | None = None
        self._key_id = self._settings.TRUST_SIGNING_KEY_ID

    def xǁSigningKeyServiceǁ__init____mutmut_1(self) -> None:
        self._settings = None
        self._private_key: Ed25519PrivateKey | None = None
        self._key_id = self._settings.TRUST_SIGNING_KEY_ID

    def xǁSigningKeyServiceǁ__init____mutmut_2(self) -> None:
        self._settings = get_settings()
        self._private_key: Ed25519PrivateKey | None = ""
        self._key_id = self._settings.TRUST_SIGNING_KEY_ID

    def xǁSigningKeyServiceǁ__init____mutmut_3(self) -> None:
        self._settings = get_settings()
        self._private_key: Ed25519PrivateKey | None = None
        self._key_id = None

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut)
    def _load_private_key(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_orig(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_1(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = None
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_2(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = None
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_3(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(None)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_4(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError(None)

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_5(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("XXtrust_signing_private_key_requiredXX")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_6(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("TRUST_SIGNING_PRIVATE_KEY_REQUIRED")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_7(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = None
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_8(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = None
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_9(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            None, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_10(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, None
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_11(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_12(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_13(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = None
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_14(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(None).hexdigest()[:16]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_15(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:17]
        self._key_id = f"{self._settings.TRUST_SIGNING_KEY_ID}-ephemeral-{fingerprint}"
        return self._private_key

    def xǁSigningKeyServiceǁ_load_private_key__mutmut_16(self) -> Ed25519PrivateKey:
        if self._private_key:
            return self._private_key

        configured = self._settings.TRUST_SIGNING_PRIVATE_KEY_B64.strip()
        if configured:
            self._private_key = _decode_private_key(configured)
            return self._private_key

        if self._settings.TRUST_MODE_ENABLED:
            raise SigningKeyError("trust_signing_private_key_required")

        # Development/test fallback is deliberately process-ephemeral. It lets
        # local tests verify signatures without silently persisting a private key.
        self._private_key = Ed25519PrivateKey.generate()
        # Content-address the ephemeral key's id so a restart (or a second
        # instance) publishes its distinct public key under its own key_id
        # instead of overwriting the durable metadata a previous ephemeral key
        # signed under. Old signatures keep verifying against their own stored
        # public key rather than being silently invalidated.
        raw_public = self._private_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        fingerprint = hashlib.sha256(raw_public).hexdigest()[:16]
        self._key_id = None
        return self._private_key

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁ_public_key_b64__mutmut)
    def _public_key_b64(self) -> str:
        public_key = self._load_private_key().public_key()
        raw = public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def xǁSigningKeyServiceǁ_public_key_b64__mutmut_orig(self) -> str:
        public_key = self._load_private_key().public_key()
        raw = public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def xǁSigningKeyServiceǁ_public_key_b64__mutmut_1(self) -> str:
        public_key = None
        raw = public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def xǁSigningKeyServiceǁ_public_key_b64__mutmut_2(self) -> str:
        public_key = self._load_private_key().public_key()
        raw = None
        return base64.b64encode(raw).decode()

    def xǁSigningKeyServiceǁ_public_key_b64__mutmut_3(self) -> str:
        public_key = self._load_private_key().public_key()
        raw = public_key.public_bytes(None, PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def xǁSigningKeyServiceǁ_public_key_b64__mutmut_4(self) -> str:
        public_key = self._load_private_key().public_key()
        raw = public_key.public_bytes(Encoding.Raw, None)
        return base64.b64encode(raw).decode()

    def xǁSigningKeyServiceǁ_public_key_b64__mutmut_5(self) -> str:
        public_key = self._load_private_key().public_key()
        raw = public_key.public_bytes(PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def xǁSigningKeyServiceǁ_public_key_b64__mutmut_6(self) -> str:
        public_key = self._load_private_key().public_key()
        raw = public_key.public_bytes(Encoding.Raw, )
        return base64.b64encode(raw).decode()

    def xǁSigningKeyServiceǁ_public_key_b64__mutmut_7(self) -> str:
        public_key = self._load_private_key().public_key()
        raw = public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)
        return base64.b64encode(None).decode()

    @staticmethod
    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut)
    def _assert_public_key_mapping(
        key: SigningKeyModel,
        public_key_b64: str,
    ) -> None:
        """Reject attempts to bind existing key metadata to new key material."""

        if key.public_key_b64 != public_key_b64:
            raise SigningKeyError("signing_key_id_public_key_mismatch")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_orig(
        key: SigningKeyModel,
        public_key_b64: str,
    ) -> None:
        """Reject attempts to bind existing key metadata to new key material."""

        if key.public_key_b64 != public_key_b64:
            raise SigningKeyError("signing_key_id_public_key_mismatch")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_1(
        key: SigningKeyModel,
        public_key_b64: str,
    ) -> None:
        """Reject attempts to bind existing key metadata to new key material."""

        if key.public_key_b64 == public_key_b64:
            raise SigningKeyError("signing_key_id_public_key_mismatch")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_2(
        key: SigningKeyModel,
        public_key_b64: str,
    ) -> None:
        """Reject attempts to bind existing key metadata to new key material."""

        if key.public_key_b64 != public_key_b64:
            raise SigningKeyError(None)

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_3(
        key: SigningKeyModel,
        public_key_b64: str,
    ) -> None:
        """Reject attempts to bind existing key metadata to new key material."""

        if key.public_key_b64 != public_key_b64:
            raise SigningKeyError("XXsigning_key_id_public_key_mismatchXX")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_4(
        key: SigningKeyModel,
        public_key_b64: str,
    ) -> None:
        """Reject attempts to bind existing key metadata to new key material."""

        if key.public_key_b64 != public_key_b64:
            raise SigningKeyError("SIGNING_KEY_ID_PUBLIC_KEY_MISMATCH")

    @staticmethod
    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut)
    def _assert_key_not_disabled(key: SigningKeyModel) -> None:
        """Keep explicit key revocation terminal for future signing."""

        if key.status == "disabled":
            raise SigningKeyError("signing_key_disabled")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_orig(key: SigningKeyModel) -> None:
        """Keep explicit key revocation terminal for future signing."""

        if key.status == "disabled":
            raise SigningKeyError("signing_key_disabled")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_1(key: SigningKeyModel) -> None:
        """Keep explicit key revocation terminal for future signing."""

        if key.status != "disabled":
            raise SigningKeyError("signing_key_disabled")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_2(key: SigningKeyModel) -> None:
        """Keep explicit key revocation terminal for future signing."""

        if key.status == "XXdisabledXX":
            raise SigningKeyError("signing_key_disabled")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_3(key: SigningKeyModel) -> None:
        """Keep explicit key revocation terminal for future signing."""

        if key.status == "DISABLED":
            raise SigningKeyError("signing_key_disabled")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_4(key: SigningKeyModel) -> None:
        """Keep explicit key revocation terminal for future signing."""

        if key.status == "disabled":
            raise SigningKeyError(None)

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_5(key: SigningKeyModel) -> None:
        """Keep explicit key revocation terminal for future signing."""

        if key.status == "disabled":
            raise SigningKeyError("XXsigning_key_disabledXX")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_6(key: SigningKeyModel) -> None:
        """Keep explicit key revocation terminal for future signing."""

        if key.status == "disabled":
            raise SigningKeyError("SIGNING_KEY_DISABLED")

    @staticmethod
    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut)
    def _assert_configured_key_can_sign(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_orig(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_1(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(None)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_2(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" and (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_3(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status != "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_4(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "XXretiredXX" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_5(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "RETIRED" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_6(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" or key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_7(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status != "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_8(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "XXactiveXX" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_9(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "ACTIVE" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_10(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_11(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError(None)
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_12(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("XXsigning_key_retiredXX")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_13(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("SIGNING_KEY_RETIRED")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_14(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status == "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_15(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "XXactiveXX":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_16(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "ACTIVE":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("signing_key_status_invalid")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_17(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError(None)

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_18(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("XXsigning_key_status_invalidXX")

    @staticmethod
    def xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_19(key: SigningKeyModel) -> None:
        """Refuse a configured key that may no longer sign new objects.

        ``disabled`` is terminal for signing and verification. ``retired``
        means the key stopped signing new objects at a rotation
        (``spec/key-set-v0.1.md``); its row stays published so older
        signatures keep verifying. Neither is ever flipped back to ``active``
        by a signer: a replica still configured with a retired key id refuses
        with ``signing_key_retired`` until it is redeployed with the new key id
        and key material. Only ``rotate_active_key_metadata`` reactivates a
        row, and only the explicit target of a rotation.
        """

        SigningKeyService._assert_key_not_disabled(key)
        if key.status == "retired" or (
            key.status == "active" and key.retired_at is not None
        ):
            raise SigningKeyError("signing_key_retired")
        if key.status != "active":
            # Not "signing_key_not_active": that reason is the refund path's
            # restart signal for a rotation landing mid-attempt, and an unknown
            # status would only repeat on every restart.
            raise SigningKeyError("SIGNING_KEY_STATUS_INVALID")

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁensure_active_key__mutmut)
    async def ensure_active_key(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_orig(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_1(self) -> SigningKeyModel:
        factory = None
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_2(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = None
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_3(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = None
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_4(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                None
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_5(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    None
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_6(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(None).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_7(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(None, SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_8(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], None)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_9(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_10(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], )
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_11(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id != self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_12(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = None
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_13(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(None, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_14(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, None)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_15(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_16(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, )
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_17(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(None)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_18(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = None
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_19(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=None,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_20(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=None,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_21(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status=None,
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_22(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=None,
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_23(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_24(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_25(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_26(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_27(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="XXactiveXX",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_28(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="ACTIVE",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_29(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(None)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_30(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = None
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_31(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        None
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_32(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            None
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_33(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(None).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_34(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                None,
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_35(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                None,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_36(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_37(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_38(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id != self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_39(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(None, public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_40(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, None)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_41(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(public_key_b64)
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_42(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, )
                self._assert_configured_key_can_sign(key)
            return key

    async def xǁSigningKeyServiceǁensure_active_key__mutmut_43(self) -> SigningKeyModel:
        factory = get_session_factory()
        public_key_b64 = self._public_key_b64()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.key_id == self._key_id)
                )
            )
            key = result.scalar_one_or_none()
            # An existing row is only ever read here, never rewritten: an
            # active key signs with no write, and a retired, disabled or
            # mismatched one refuses. Only a key id with no row yet is
            # inserted, as active (the first-time bootstrap below).
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(key)
                return key
            key = SigningKeyModel(
                key_id=self._key_id,
                public_key_b64=public_key_b64,
                status="active",
                activated_at=utc_now(),
            )
            session.add(key)
            try:
                await session.commit()
            except IntegrityError:
                # A concurrent writer created the row first; adopt theirs.
                await session.rollback()
                key = (
                    await session.execute(
                        select(SigningKeyModel).where(
                            cast(
                                ColumnElement[bool],
                                SigningKeyModel.key_id == self._key_id,
                            )
                        )
                    )
                ).scalar_one()
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_configured_key_can_sign(None)
            return key

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut)
    async def assert_ready_to_sign(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                "signing_key_unavailable cause=%s key_id=%s", exc, self._key_id
            )
            raise SigningKeyUnavailableError(str(exc)) from exc

    async def xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_orig(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                "signing_key_unavailable cause=%s key_id=%s", exc, self._key_id
            )
            raise SigningKeyUnavailableError(str(exc)) from exc

    async def xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_1(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                None, exc, self._key_id
            )
            raise SigningKeyUnavailableError(str(exc)) from exc

    async def xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_2(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                "signing_key_unavailable cause=%s key_id=%s", None, self._key_id
            )
            raise SigningKeyUnavailableError(str(exc)) from exc

    async def xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_3(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                "signing_key_unavailable cause=%s key_id=%s", exc, None
            )
            raise SigningKeyUnavailableError(str(exc)) from exc

    async def xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_4(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                exc, self._key_id
            )
            raise SigningKeyUnavailableError(str(exc)) from exc

    async def xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_5(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                "signing_key_unavailable cause=%s key_id=%s", self._key_id
            )
            raise SigningKeyUnavailableError(str(exc)) from exc

    async def xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_6(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                "signing_key_unavailable cause=%s key_id=%s", exc, )
            raise SigningKeyUnavailableError(str(exc)) from exc

    async def xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_7(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                "XXsigning_key_unavailable cause=%s key_id=%sXX", exc, self._key_id
            )
            raise SigningKeyUnavailableError(str(exc)) from exc

    async def xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_8(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                "SIGNING_KEY_UNAVAILABLE CAUSE=%S KEY_ID=%S", exc, self._key_id
            )
            raise SigningKeyUnavailableError(str(exc)) from exc

    async def xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_9(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                "signing_key_unavailable cause=%s key_id=%s", exc, self._key_id
            )
            raise SigningKeyUnavailableError(None) from exc

    async def xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_10(self) -> None:
        """Fail before any effect when the configured key cannot sign.

        Runs the same resolution every signature runs (``ensure_active_key``)
        and converts its refusal into :class:`SigningKeyUnavailableError`.
        Governed pipelines call this before reserving budget or charging, so a
        replica whose key is disabled, mismatched or otherwise unusable refuses
        while nothing has moved, instead of charging and then failing to sign
        the audit event and receipt.
        """

        try:
            await self.ensure_active_key()
        except SigningKeyError as exc:
            # The one place the underlying reason is written down: callers
            # answer with the canned ``signing_key_unavailable`` only.
            logger.warning(
                "signing_key_unavailable cause=%s key_id=%s", exc, self._key_id
            )
            raise SigningKeyUnavailableError(str(None)) from exc

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut)
    async def configured_key_problem(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = self._public_key_b64()
        key = await self.get_public_key(self._key_id)
        if key is None:
            return None
        try:
            self._assert_public_key_mapping(key, public_key_b64)
            self._assert_configured_key_can_sign(key)
        except SigningKeyError as exc:
            return str(exc)
        return None

    async def xǁSigningKeyServiceǁconfigured_key_problem__mutmut_orig(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = self._public_key_b64()
        key = await self.get_public_key(self._key_id)
        if key is None:
            return None
        try:
            self._assert_public_key_mapping(key, public_key_b64)
            self._assert_configured_key_can_sign(key)
        except SigningKeyError as exc:
            return str(exc)
        return None

    async def xǁSigningKeyServiceǁconfigured_key_problem__mutmut_1(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = None
        key = await self.get_public_key(self._key_id)
        if key is None:
            return None
        try:
            self._assert_public_key_mapping(key, public_key_b64)
            self._assert_configured_key_can_sign(key)
        except SigningKeyError as exc:
            return str(exc)
        return None

    async def xǁSigningKeyServiceǁconfigured_key_problem__mutmut_2(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = self._public_key_b64()
        key = None
        if key is None:
            return None
        try:
            self._assert_public_key_mapping(key, public_key_b64)
            self._assert_configured_key_can_sign(key)
        except SigningKeyError as exc:
            return str(exc)
        return None

    async def xǁSigningKeyServiceǁconfigured_key_problem__mutmut_3(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = self._public_key_b64()
        key = await self.get_public_key(None)
        if key is None:
            return None
        try:
            self._assert_public_key_mapping(key, public_key_b64)
            self._assert_configured_key_can_sign(key)
        except SigningKeyError as exc:
            return str(exc)
        return None

    async def xǁSigningKeyServiceǁconfigured_key_problem__mutmut_4(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = self._public_key_b64()
        key = await self.get_public_key(self._key_id)
        if key is not None:
            return None
        try:
            self._assert_public_key_mapping(key, public_key_b64)
            self._assert_configured_key_can_sign(key)
        except SigningKeyError as exc:
            return str(exc)
        return None

    async def xǁSigningKeyServiceǁconfigured_key_problem__mutmut_5(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = self._public_key_b64()
        key = await self.get_public_key(self._key_id)
        if key is None:
            return None
        try:
            self._assert_public_key_mapping(None, public_key_b64)
            self._assert_configured_key_can_sign(key)
        except SigningKeyError as exc:
            return str(exc)
        return None

    async def xǁSigningKeyServiceǁconfigured_key_problem__mutmut_6(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = self._public_key_b64()
        key = await self.get_public_key(self._key_id)
        if key is None:
            return None
        try:
            self._assert_public_key_mapping(key, None)
            self._assert_configured_key_can_sign(key)
        except SigningKeyError as exc:
            return str(exc)
        return None

    async def xǁSigningKeyServiceǁconfigured_key_problem__mutmut_7(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = self._public_key_b64()
        key = await self.get_public_key(self._key_id)
        if key is None:
            return None
        try:
            self._assert_public_key_mapping(public_key_b64)
            self._assert_configured_key_can_sign(key)
        except SigningKeyError as exc:
            return str(exc)
        return None

    async def xǁSigningKeyServiceǁconfigured_key_problem__mutmut_8(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = self._public_key_b64()
        key = await self.get_public_key(self._key_id)
        if key is None:
            return None
        try:
            self._assert_public_key_mapping(key, )
            self._assert_configured_key_can_sign(key)
        except SigningKeyError as exc:
            return str(exc)
        return None

    async def xǁSigningKeyServiceǁconfigured_key_problem__mutmut_9(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = self._public_key_b64()
        key = await self.get_public_key(self._key_id)
        if key is None:
            return None
        try:
            self._assert_public_key_mapping(key, public_key_b64)
            self._assert_configured_key_can_sign(None)
        except SigningKeyError as exc:
            return str(exc)
        return None

    async def xǁSigningKeyServiceǁconfigured_key_problem__mutmut_10(self) -> str | None:
        """Why the configured key cannot sign, by the same rule signing uses.

        Read-only: applies ``_assert_public_key_mapping`` and
        ``_assert_configured_key_can_sign`` to the stored row and returns the
        refusal reason, or ``None`` when the key can sign (or has no row yet,
        which the first signature creates). Readiness uses this so it can
        never report ``up`` for a key that ``ensure_active_key`` refuses.
        """

        public_key_b64 = self._public_key_b64()
        key = await self.get_public_key(self._key_id)
        if key is None:
            return None
        try:
            self._assert_public_key_mapping(key, public_key_b64)
            self._assert_configured_key_can_sign(key)
        except SigningKeyError as exc:
            return str(None)
        return None

    async def get_active_key(self) -> SigningKeyModel:
        """Return the current active public metadata, creating it if needed."""

        return await self.ensure_active_key()

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut)
    async def list_public_keys(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_orig(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_1(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = None
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_2(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = None
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_3(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                None
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_4(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    None
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_5(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(None).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_6(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(None, SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_7(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], None)
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_8(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_9(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], )
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_10(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status == "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_11(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "XXdisabledXX")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_12(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "DISABLED")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_13(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = None
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_14(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(None)
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_15(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=None,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_16(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=None,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_17(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_18(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_19(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: None,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_20(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at and key.created_at,
            reverse=True,
        )
        return keys

    async def xǁSigningKeyServiceǁlist_public_keys__mutmut_21(self) -> list[SigningKeyModel]:
        """Return every published public key, newest activation first.

        Retired keys stay in the list on purpose: a receipt signed under a
        retired key must remain verifiable for as long as the receipt is
        evidence. Only ``disabled`` keys are excluded, mirroring
        :meth:`verify_payload`, which refuses them.
        """

        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(
                select(SigningKeyModel).where(
                    cast(ColumnElement[bool], SigningKeyModel.status != "disabled")
                )
            )
            keys = list(result.scalars())
        # Sort in Python so the ordering is identical on SQLite and PostgreSQL
        # regardless of how each backend collates NULL activated_at.
        keys.sort(
            key=lambda key: key.activated_at or key.created_at,
            reverse=False,
        )
        return keys

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁget_public_key__mutmut)
    async def get_public_key(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_orig(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_1(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = None
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_2(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=None)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_3(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(None)
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_4(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(None)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_5(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(None, SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_6(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], None))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_7(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_8(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], ))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_9(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id != key_id))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_10(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=False)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_11(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=True)
        )
        if session is None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_12(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(None)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_13(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = None
        async with factory() as owned_session:
            result = await owned_session.execute(query)
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_14(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = None
            return result.scalar_one_or_none()

    async def xǁSigningKeyServiceǁget_public_key__mutmut_15(
        self,
        key_id: str,
        *,
        session: AsyncSession | None = None,
    ) -> SigningKeyModel | None:
        # Refresh caller-owned identity-map rows so disabling a key cannot
        # retain a cached active verdict inside a larger transaction.
        query = (
            select(SigningKeyModel)
            .where(cast(ColumnElement[bool], SigningKeyModel.key_id == key_id))
            .execution_options(populate_existing=True)
        )
        if session is not None:
            return (await session.execute(query)).scalar_one_or_none()
        factory = get_session_factory()
        async with factory() as owned_session:
            result = await owned_session.execute(None)
            return result.scalar_one_or_none()

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut)
    async def retire_key_metadata(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_orig(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_1(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = None
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_2(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = None
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_3(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(None, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_4(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, None)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_5(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_6(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, )
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_7(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_8(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError(None)
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_9(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("XXsigning_key_not_foundXX")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_10(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("SIGNING_KEY_NOT_FOUND")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_11(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status == "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_12(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "XXdisabledXX":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_13(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "DISABLED":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_14(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = None
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_15(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "XXretiredXX"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_16(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "RETIRED"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_17(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = None
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_18(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(None)
            await session.commit()
            await session.refresh(key)
            return key

    async def xǁSigningKeyServiceǁretire_key_metadata__mutmut_19(self, key_id: str) -> SigningKeyModel:
        """Retire public-key metadata without disabling historical verification."""

        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, key_id)
            if not key:
                raise SigningKeyError("signing_key_not_found")
            if key.status != "disabled":
                key.status = "retired"
                key.retired_at = utc_now()
            session.add(key)
            await session.commit()
            await session.refresh(None)
            return key

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut)
    async def rotate_active_key_metadata(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_orig(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_1(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_2(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError(None)

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_3(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("XXsigning_key_id_requiredXX")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_4(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("SIGNING_KEY_ID_REQUIRED")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_5(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = None
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_6(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = None
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_7(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = None
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_8(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = None
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_9(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = None
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_10(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = None
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_11(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(None, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_12(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, None)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_13(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_14(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, )
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_15(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(None, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_16(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, None)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_17(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_18(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, )
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_19(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(None)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_20(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id == new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_21(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = None
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_22(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(None, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_23(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, None)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_24(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_25(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, )
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_26(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old or old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_27(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status == "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_28(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "XXdisabledXX":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_29(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "DISABLED":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_30(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = None
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_31(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "XXretiredXX"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_32(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "RETIRED"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_33(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = None
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_34(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(None)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_35(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = None
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_36(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "XXactiveXX"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_37(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "ACTIVE"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_38(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = None
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_39(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = ""
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_40(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = None
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_41(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=None,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_42(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=None,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_43(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status=None,
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_44(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=None,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_45(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_46(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_47(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_48(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_49(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="XXactiveXX",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_50(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="ACTIVE",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_51(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(None)
            await session.commit()
            await session.refresh(key)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_52(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(None)

        self._key_id = new_key_id
        return key

    async def xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_53(self, new_key_id: str) -> SigningKeyModel:
        """
        Move future signatures to a new key id while preserving old public metadata.

        This intentionally rotates metadata only. Private-key rotation through
        environment configuration must pair new key material with a new key id;
        reusing an existing id for different material is rejected so historical
        signatures remain verifiable.
        """

        if not new_key_id.strip():
            raise SigningKeyError("signing_key_id_required")

        old_key = await self.ensure_active_key()
        new_key_id = new_key_id.strip()
        now = utc_now()
        public_key_b64 = self._public_key_b64()
        factory = get_session_factory()
        async with factory() as session:
            key = await session.get(SigningKeyModel, new_key_id)
            if key:
                self._assert_public_key_mapping(key, public_key_b64)
                self._assert_key_not_disabled(key)

            if old_key.key_id != new_key_id:
                old = await session.get(SigningKeyModel, old_key.key_id)
                if old and old.status != "disabled":
                    old.status = "retired"
                    old.retired_at = now
                    session.add(old)

            if key:
                key.status = "active"
                key.activated_at = now
                key.retired_at = None
            else:
                key = SigningKeyModel(
                    key_id=new_key_id,
                    public_key_b64=public_key_b64,
                    status="active",
                    activated_at=now,
                )
            session.add(key)
            await session.commit()
            await session.refresh(key)

        self._key_id = None
        return key

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁsign_payload__mutmut)
    async def sign_payload(self, payload: dict[str, Any]) -> tuple[str, str, str]:
        key = await self.ensure_active_key()
        return self.sign_payload_with_key_id(payload, key.key_id)

    async def xǁSigningKeyServiceǁsign_payload__mutmut_orig(self, payload: dict[str, Any]) -> tuple[str, str, str]:
        key = await self.ensure_active_key()
        return self.sign_payload_with_key_id(payload, key.key_id)

    async def xǁSigningKeyServiceǁsign_payload__mutmut_1(self, payload: dict[str, Any]) -> tuple[str, str, str]:
        key = None
        return self.sign_payload_with_key_id(payload, key.key_id)

    async def xǁSigningKeyServiceǁsign_payload__mutmut_2(self, payload: dict[str, Any]) -> tuple[str, str, str]:
        key = await self.ensure_active_key()
        return self.sign_payload_with_key_id(None, key.key_id)

    async def xǁSigningKeyServiceǁsign_payload__mutmut_3(self, payload: dict[str, Any]) -> tuple[str, str, str]:
        key = await self.ensure_active_key()
        return self.sign_payload_with_key_id(payload, None)

    async def xǁSigningKeyServiceǁsign_payload__mutmut_4(self, payload: dict[str, Any]) -> tuple[str, str, str]:
        key = await self.ensure_active_key()
        return self.sign_payload_with_key_id(key.key_id)

    async def xǁSigningKeyServiceǁsign_payload__mutmut_5(self, payload: dict[str, Any]) -> tuple[str, str, str]:
        key = await self.ensure_active_key()
        return self.sign_payload_with_key_id(payload, )

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut)
    async def validate_prepared_signing_key(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_orig(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_1(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = None
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_2(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            None,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_3(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            None,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_4(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=None,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_5(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=None,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_6(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_7(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_8(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_9(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_10(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=False,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_11(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=False,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_12(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is not None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_13(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError(None)
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_14(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("XXsigning_key_not_foundXX")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_15(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("SIGNING_KEY_NOT_FOUND")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_16(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(None, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_17(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, None)
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_18(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_19(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, )
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_20(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(None)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_21(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" and key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_22(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status == "active" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_23(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "XXactiveXX" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_24(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "ACTIVE" or key.retired_at is not None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_25(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is None:
            raise SigningKeyError("signing_key_not_active")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_26(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError(None)
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_27(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("XXsigning_key_not_activeXX")
        return key

    async def xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_28(
        self,
        key_id: str,
        *,
        session: AsyncSession,
    ) -> SigningKeyModel:
        """Lock and revalidate a pre-provisioned key before caller-owned signing."""
        key = await session.get(
            SigningKeyModel,
            key_id,
            with_for_update=True,
            populate_existing=True,
        )
        if key is None:
            raise SigningKeyError("signing_key_not_found")
        self._assert_public_key_mapping(key, self._public_key_b64())
        self._assert_key_not_disabled(key)
        if key.status != "active" or key.retired_at is not None:
            raise SigningKeyError("SIGNING_KEY_NOT_ACTIVE")
        return key

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁoffline_key_identity__mutmut)
    def offline_key_identity(self) -> tuple[str, str]:
        """Return ``(key_id, public_key_b64)`` for the configured key, no DB.

        Offline signers (``amw replay``) publish this pair next to what they
        sign so verifiers can check it without the gateway's key table.
        """
        public_key_b64 = self._public_key_b64()
        return self._key_id, public_key_b64

    def xǁSigningKeyServiceǁoffline_key_identity__mutmut_orig(self) -> tuple[str, str]:
        """Return ``(key_id, public_key_b64)`` for the configured key, no DB.

        Offline signers (``amw replay``) publish this pair next to what they
        sign so verifiers can check it without the gateway's key table.
        """
        public_key_b64 = self._public_key_b64()
        return self._key_id, public_key_b64

    def xǁSigningKeyServiceǁoffline_key_identity__mutmut_1(self) -> tuple[str, str]:
        """Return ``(key_id, public_key_b64)`` for the configured key, no DB.

        Offline signers (``amw replay``) publish this pair next to what they
        sign so verifiers can check it without the gateway's key table.
        """
        public_key_b64 = None
        return self._key_id, public_key_b64

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut)
    def sign_payload_with_key_id(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_orig(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_1(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = None
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_2(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(None)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_3(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault(None, "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_4(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", None)
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_5(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_6(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", )
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_7(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("XXalgXX", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_8(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("ALG", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_9(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "XXEd25519XX")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_10(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_11(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "ED25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_12(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault(None, key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_13(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", None)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_14(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault(key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_15(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", )
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_16(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("XXkidXX", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_17(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("KID", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_18(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = None
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_19(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(None)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_20(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault(None, payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_21(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", None)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_22(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault(payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_23(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", )
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_24(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("XXpayload_hashXX", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_25(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("PAYLOAD_HASH", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_26(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = None
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_27(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            None
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_28(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(None).encode()
        )
        return base64.b64encode(signature).decode(), key_id, payload_hash

    def xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_29(
        self,
        payload: dict[str, Any],
        key_id: str,
    ) -> tuple[str, str, str]:
        """Sign with an already-provisioned key id, without touching the DB.

        Use when the active key has been ensured beforehand and the caller is
        holding an open transaction (so a nested ``ensure_active_key`` write
        would otherwise contend for the connection / lock).
        """
        signing_payload = dict(payload)
        signing_payload.setdefault("alg", "Ed25519")
        signing_payload.setdefault("kid", key_id)
        payload_hash = sha256_hex(signing_payload)
        signing_payload.setdefault("payload_hash", payload_hash)
        signature = self._load_private_key().sign(
            canonical_json(signing_payload).encode()
        )
        return base64.b64encode(None).decode(), key_id, payload_hash

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁverify_payload__mutmut)
    async def verify_payload(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_orig(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_1(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = None
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_2(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(None, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_3(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=None)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_4(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_5(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, )
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_6(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key and key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_7(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_8(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status != "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_9(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "XXdisabledXX":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_10(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "DISABLED":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_11(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return True
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_12(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = None
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_13(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                None
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_14(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(None, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_15(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=None)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_16(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_17(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, )
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_18(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=False)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_19(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = None
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_20(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(None, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_21(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=None)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_22(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_23(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, )
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_24(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=False)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_25(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(None):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_26(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(None, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_27(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, None)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_28(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_29(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, )
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_30(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return False
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_31(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    break
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_32(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return True
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return False

    async def xǁSigningKeyServiceǁverify_payload__mutmut_33(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> bool:
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return False
        # Verification must fail closed on malformed stored data, not raise. The
        # base64 decodes and key construction were outside the try, so a bad
        # signature/public-key with wrong padding or length raised
        # binascii.Error / ValueError and surfaced as HTTP 500 from
        # /v1/receipts/verify and /v1/audit/verify-chain instead of a clean
        # "invalid" verdict — a single corrupt row could mask tampering behind a
        # 500. Treat any decode/key/verify failure as "not verified".
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            # Try JCS first, then the pre-cutover json.dumps form. Without the
            # legacy branch, every receipt whose signed floats / non-ASCII
            # strings differ under RFC 8785 would fail closed after deploy.
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return True
                except InvalidSignature:
                    continue
            return False
        except (binascii.Error, InvalidSignature, ValueError, TypeError):
            return True

    @_mutmut_mutated(mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut)
    async def matching_canonical_json(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_orig(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_1(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = None
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_2(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(None, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_3(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=None)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_4(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_5(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, )
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_6(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key and key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_7(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_8(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status != "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_9(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "XXdisabledXX":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_10(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "DISABLED":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_11(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = None
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_12(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                None
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_13(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(None, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_14(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=None)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_15(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_16(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, )
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_17(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=False)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_18(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = None
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_19(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(None, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_20(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=None)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_21(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_22(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, )
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_23(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=False)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_24(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(None):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_25(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(None, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_26(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, None)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_27(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_28(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, )
                    return message.decode("utf-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_29(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode(None)
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_30(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("XXutf-8XX")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_31(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("UTF-8")
                except InvalidSignature:
                    continue
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

    async def xǁSigningKeyServiceǁmatching_canonical_json__mutmut_32(
        self,
        payload: dict[str, Any],
        *,
        signature: str,
        key_id: str,
        session: AsyncSession | None = None,
    ) -> str | None:
        """Return the canonical text whose bytes verify under ``key_id``.

        Used by receipt export so published signing input matches the bytes the
        signature actually covers (current JCS or pre-JCS legacy).
        """
        key = await self.get_public_key(key_id, session=session)
        if not key or key.status == "disabled":
            return None
        try:
            public_key = Ed25519PublicKey.from_public_bytes(
                base64.b64decode(key.public_key_b64, validate=True)
            )
            sig = base64.b64decode(signature, validate=True)
            for message in signing_message_candidates(payload):
                try:
                    public_key.verify(sig, message)
                    return message.decode("utf-8")
                except InvalidSignature:
                    break
            return None
        except (binascii.Error, ValueError, TypeError):
            return None

mutants_xǁSigningKeyServiceǁ__init____mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ__init____mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ__init____mutmut['xǁSigningKeyServiceǁ__init____mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ__init____mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ__init____mutmut['xǁSigningKeyServiceǁ__init____mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ__init____mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ__init____mutmut['xǁSigningKeyServiceǁ__init____mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ__init____mutmut_3') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_10') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_11'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_11') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_12'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_12') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_13'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_13') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_14'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_14') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_15'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_15') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_load_private_key__mutmut['xǁSigningKeyServiceǁ_load_private_key__mutmut_16'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_load_private_key__mutmut_16') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁ_public_key_b64__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_public_key_b64__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_public_key_b64__mutmut['xǁSigningKeyServiceǁ_public_key_b64__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_public_key_b64__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_public_key_b64__mutmut['xǁSigningKeyServiceǁ_public_key_b64__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_public_key_b64__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_public_key_b64__mutmut['xǁSigningKeyServiceǁ_public_key_b64__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_public_key_b64__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_public_key_b64__mutmut['xǁSigningKeyServiceǁ_public_key_b64__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_public_key_b64__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_public_key_b64__mutmut['xǁSigningKeyServiceǁ_public_key_b64__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_public_key_b64__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_public_key_b64__mutmut['xǁSigningKeyServiceǁ_public_key_b64__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_public_key_b64__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_public_key_b64__mutmut['xǁSigningKeyServiceǁ_public_key_b64__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_public_key_b64__mutmut_7') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut['xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut['xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut['xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut['xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_public_key_mapping__mutmut_4') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut['xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut['xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut['xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut['xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut['xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut['xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_key_not_disabled__mutmut_6') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_10') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_11'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_11') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_12'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_12') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_13'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_13') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_14'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_14') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_15'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_15') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_16'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_16') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_17'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_17') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_18'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_18') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut['xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_19'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁ_assert_configured_key_can_sign__mutmut_19') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_10') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_11'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_11') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_12'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_12') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_13'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_13') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_14'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_14') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_15'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_15') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_16'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_16') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_17'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_17') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_18'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_18') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_19'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_19') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_20'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_20') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_21'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_21') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_22'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_22') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_23'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_23') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_24'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_24') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_25'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_25') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_26'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_26') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_27'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_27') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_28'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_28') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_29'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_29') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_30'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_30') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_31'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_31') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_32'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_32') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_33'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_33') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_34'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_34') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_35'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_35') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_36'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_36') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_37'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_37') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_38'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_38') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_39'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_39') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_40'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_40') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_41'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_41') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_42'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_42') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁensure_active_key__mutmut['xǁSigningKeyServiceǁensure_active_key__mutmut_43'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁensure_active_key__mutmut_43') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut['xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut['xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut['xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut['xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut['xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut['xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut['xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut['xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut['xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁassert_ready_to_sign__mutmut['xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁassert_ready_to_sign__mutmut_10') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁconfigured_key_problem__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut['xǁSigningKeyServiceǁconfigured_key_problem__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁconfigured_key_problem__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut['xǁSigningKeyServiceǁconfigured_key_problem__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁconfigured_key_problem__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut['xǁSigningKeyServiceǁconfigured_key_problem__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁconfigured_key_problem__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut['xǁSigningKeyServiceǁconfigured_key_problem__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁconfigured_key_problem__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut['xǁSigningKeyServiceǁconfigured_key_problem__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁconfigured_key_problem__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut['xǁSigningKeyServiceǁconfigured_key_problem__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁconfigured_key_problem__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut['xǁSigningKeyServiceǁconfigured_key_problem__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁconfigured_key_problem__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut['xǁSigningKeyServiceǁconfigured_key_problem__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁconfigured_key_problem__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut['xǁSigningKeyServiceǁconfigured_key_problem__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁconfigured_key_problem__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁconfigured_key_problem__mutmut['xǁSigningKeyServiceǁconfigured_key_problem__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁconfigured_key_problem__mutmut_10') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_10') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_11'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_11') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_12'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_12') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_13'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_13') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_14'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_14') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_15'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_15') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_16'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_16') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_17'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_17') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_18'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_18') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_19'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_19') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_20'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_20') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁlist_public_keys__mutmut['xǁSigningKeyServiceǁlist_public_keys__mutmut_21'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁlist_public_keys__mutmut_21') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁget_public_key__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_10') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_11'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_11') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_12'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_12') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_13'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_13') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_14'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_14') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁget_public_key__mutmut['xǁSigningKeyServiceǁget_public_key__mutmut_15'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁget_public_key__mutmut_15') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_10') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_11'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_11') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_12'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_12') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_13'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_13') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_14'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_14') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_15'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_15') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_16'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_16') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_17'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_17') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_18'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_18') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁretire_key_metadata__mutmut['xǁSigningKeyServiceǁretire_key_metadata__mutmut_19'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁretire_key_metadata__mutmut_19') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_10') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_11'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_11') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_12'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_12') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_13'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_13') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_14'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_14') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_15'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_15') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_16'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_16') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_17'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_17') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_18'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_18') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_19'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_19') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_20'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_20') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_21'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_21') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_22'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_22') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_23'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_23') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_24'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_24') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_25'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_25') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_26'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_26') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_27'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_27') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_28'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_28') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_29'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_29') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_30'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_30') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_31'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_31') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_32'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_32') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_33'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_33') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_34'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_34') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_35'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_35') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_36'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_36') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_37'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_37') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_38'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_38') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_39'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_39') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_40'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_40') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_41'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_41') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_42'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_42') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_43'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_43') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_44'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_44') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_45'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_45') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_46'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_46') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_47'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_47') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_48'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_48') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_49'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_49') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_50'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_50') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_51'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_51') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_52'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_52') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut['xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_53'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁrotate_active_key_metadata__mutmut_53') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁsign_payload__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload__mutmut['xǁSigningKeyServiceǁsign_payload__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload__mutmut['xǁSigningKeyServiceǁsign_payload__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload__mutmut['xǁSigningKeyServiceǁsign_payload__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload__mutmut['xǁSigningKeyServiceǁsign_payload__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload__mutmut['xǁSigningKeyServiceǁsign_payload__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload__mutmut_5') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_10') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_11'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_11') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_12'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_12') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_13'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_13') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_14'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_14') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_15'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_15') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_16'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_16') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_17'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_17') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_18'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_18') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_19'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_19') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_20'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_20') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_21'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_21') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_22'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_22') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_23'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_23') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_24'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_24') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_25'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_25') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_26'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_26') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_27'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_27') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut['xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_28'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁvalidate_prepared_signing_key__mutmut_28') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁoffline_key_identity__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁoffline_key_identity__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁoffline_key_identity__mutmut['xǁSigningKeyServiceǁoffline_key_identity__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁoffline_key_identity__mutmut_1') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_10') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_11'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_11') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_12'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_12') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_13'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_13') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_14'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_14') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_15'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_15') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_16'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_16') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_17'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_17') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_18'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_18') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_19'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_19') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_20'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_20') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_21'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_21') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_22'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_22') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_23'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_23') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_24'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_24') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_25'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_25') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_26'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_26') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_27'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_27') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_28'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_28') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut['xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_29'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁsign_payload_with_key_id__mutmut_29') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁverify_payload__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_10') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_11'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_11') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_12'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_12') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_13'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_13') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_14'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_14') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_15'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_15') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_16'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_16') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_17'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_17') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_18'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_18') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_19'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_19') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_20'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_20') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_21'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_21') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_22'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_22') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_23'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_23') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_24'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_24') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_25'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_25') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_26'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_26') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_27'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_27') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_28'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_28') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_29'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_29') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_30'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_30') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_31'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_31') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_32'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_32') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁverify_payload__mutmut['xǁSigningKeyServiceǁverify_payload__mutmut_33'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁverify_payload__mutmut_33') # type: ignore # mutmut generated

mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['_mutmut_orig'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_orig') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_1'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_1') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_2'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_2') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_3'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_3') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_4'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_4') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_5'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_5') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_6'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_6') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_7'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_7') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_8'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_8') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_9'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_9') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_10'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_10') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_11'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_11') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_12'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_12') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_13'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_13') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_14'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_14') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_15'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_15') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_16'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_16') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_17'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_17') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_18'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_18') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_19'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_19') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_20'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_20') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_21'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_21') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_22'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_22') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_23'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_23') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_24'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_24') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_25'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_25') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_26'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_26') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_27'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_27') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_28'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_28') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_29'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_29') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_30'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_30') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_31'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_31') # type: ignore # mutmut generated
mutants_xǁSigningKeyServiceǁmatching_canonical_json__mutmut['xǁSigningKeyServiceǁmatching_canonical_json__mutmut_32'] = _mutmut_get_class_attribute(SigningKeyService, 'xǁSigningKeyServiceǁmatching_canonical_json__mutmut_32') # type: ignore # mutmut generated


_signing_key_service: SigningKeyService | None = None
mutants_x_get_signing_key_service__mutmut: MutantDict = {}  # type: ignore # mutmut generated


@_mutmut_mutated(mutants_x_get_signing_key_service__mutmut)
def get_signing_key_service() -> SigningKeyService:
    global _signing_key_service
    if _signing_key_service is None:
        _signing_key_service = SigningKeyService()
    return _signing_key_service


def x_get_signing_key_service__mutmut_orig() -> SigningKeyService:
    global _signing_key_service
    if _signing_key_service is None:
        _signing_key_service = SigningKeyService()
    return _signing_key_service


def x_get_signing_key_service__mutmut_1() -> SigningKeyService:
    global _signing_key_service
    if _signing_key_service is not None:
        _signing_key_service = SigningKeyService()
    return _signing_key_service


def x_get_signing_key_service__mutmut_2() -> SigningKeyService:
    global _signing_key_service
    if _signing_key_service is None:
        _signing_key_service = None
    return _signing_key_service

mutants_x_get_signing_key_service__mutmut['_mutmut_orig'] = x_get_signing_key_service__mutmut_orig # type: ignore # mutmut generated
mutants_x_get_signing_key_service__mutmut['x_get_signing_key_service__mutmut_1'] = x_get_signing_key_service__mutmut_1 # type: ignore # mutmut generated
mutants_x_get_signing_key_service__mutmut['x_get_signing_key_service__mutmut_2'] = x_get_signing_key_service__mutmut_2 # type: ignore # mutmut generated
