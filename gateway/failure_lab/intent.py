"""The signed intent pilot, driven from the lab.

The gateway's opt-in signed intent pilot (docs/intent-pilot.md) lets an
operator pin one authorizer key and one executor key per upstream tool
(``MCP_INTENT_POLICIES``). A caller then sends an ``X-AMW-Intent`` header: an
authorizer-signed grant for one business operation, countersigned by the
executor. The gateway reserves the operation's ``intent_hash`` before the first
dispatch, so a second grant for the same operation cannot dispatch again,
across keys and permits.

The lab plays the authorizer, the executor and the agent, with ephemeral keys
minted per configuration. Nothing here is persisted. The private keys, every
header and both signatures are secrets: they never go into an event, a result
or an option, and :meth:`IntentPilot.secret_values` and
:meth:`SignedIntent.secret_values` hand them to the evidence bundle's exact-
value leak scan.

The ``intent_hash`` is computed from the documented formula
(``sha256(JCS(["amw-intent-v1", principal, provider_target,
business_operation_id]))``) rather than by calling the gateway's function, so
the lab does not merely echo the code it measures. Canonicalisation (RFC 8785)
is the gateway's own JCS module, as in the gateway's tests; a defect there
would affect signer and verifier alike.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import time
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

INTENT_HEADER = "X-AMW-Intent"
INTENT_VERSION = "amw-intent-v1"
#: How long a grant is valid, either side of now. Comfortably longer than a
#: scenario's restart (a few seconds), so expiry never decides the outcome.
GRANT_LIFETIME_SECONDS = 120


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _jcs(value: Any) -> bytes:
    from app.services.jcs import dumps

    return dumps(value)


def _sha256_hex(value: Any) -> str:
    return hashlib.sha256(_jcs(value)).hexdigest()


def _private_encodings(key: Ed25519PrivateKey) -> list[str]:
    raw = key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return [_b64url(raw), base64.b64encode(raw).decode("ascii"), raw.hex()]


def _public_b64url(key: Ed25519PrivateKey) -> str:
    return _b64url(
        key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    )


def intent_hash(
    principal: str, provider_target: str, business_operation_id: str
) -> str:
    """The operation identity the pilot reserves, from the documented formula."""
    return _sha256_hex(
        [INTENT_VERSION, principal, provider_target, business_operation_id]
    )


@dataclass(frozen=True)
class SignedIntent:
    """One ``X-AMW-Intent`` header and the public facts about it."""

    header: str = field(repr=False)
    signature: str = field(repr=False)
    origin_signature: str = field(repr=False)
    permit_id: str
    business_operation_id: str
    intent_hash: str
    #: sha256 of the canonical grant; what the gateway's binding row stores.
    authorization_hash: str
    nbf: int
    exp: int

    def evidence(self) -> dict[str, Any]:
        """Everything except the header and the signatures."""
        return {
            "permit_id": self.permit_id,
            "business_operation_id": self.business_operation_id,
            "intent_hash": self.intent_hash,
            # Published as grant_sha256: the evidence redactor blanks any key
            # naming "authorization", and this is a hash of a public grant.
            "grant_sha256": self.authorization_hash,
            "nbf": self.nbf,
            "exp": self.exp,
        }

    def secret_values(self) -> list[str]:
        # The grant plus both signatures rebuilds the header exactly, so each
        # signature is a secret on its own as well as the header.
        return [self.header, self.signature, self.origin_signature]


@dataclass(frozen=True)
class IntentPilot:
    """An authorizer, an executor and the policy that pins them, for one tool."""

    tool: str
    policy: dict[str, str]
    issuer: Ed25519PrivateKey = field(repr=False)
    executor: Ed25519PrivateKey = field(repr=False)

    @classmethod
    def create(
        cls,
        *,
        tool: str,
        registration: Mapping[str, Any],
        principal: str,
        provider_target: str,
    ) -> IntentPilot:
        """Mint fresh keys and the policy for ``tool``'s registered route.

        The route (origin and upstream tool name) is copied from the gateway's
        own registration, because the pilot refuses a policy that does not
        match the route it is attached to.
        """
        issuer = Ed25519PrivateKey.generate()
        executor = Ed25519PrivateKey.generate()
        authority = {
            "principal": principal,
            "authorizer": "failure-lab-authorizer",
            "executor": "failure-lab-executor",
            "audience": "failure-lab",
            "provider_target": provider_target,
            "upstream_origin": str(registration["upstream_origin"]),
            "upstream_tool_name": str(registration["upstream_tool_name"]),
            "kid": "failure-lab-authorizer-ephemeral",
            "executor_kid": "failure-lab-executor-ephemeral",
            "public_key": _public_b64url(issuer),
            "executor_public_key": _public_b64url(executor),
        }
        policy = {**authority, "policy_hash": _sha256_hex(authority)}
        return cls(tool=tool, policy=policy, issuer=issuer, executor=executor)

    def fingerprint(self) -> str:
        """The policy fingerprint the gateway records on a binding."""
        return _sha256_hex(self.policy)

    def secret_values(self) -> list[str]:
        """Every encoding of both private keys, for the leak scan."""
        return [*_private_encodings(self.issuer), *_private_encodings(self.executor)]

    @contextlib.contextmanager
    def installed(self) -> Iterator[None]:
        """Turn the pilot on for ``tool`` until the block exits.

        Assigns a new mapping on the cached settings object and restores the
        previous one, so no other scenario in the run sees the policy. Refuses
        a tool that already has a policy rather than overwrite one.
        """
        from app.core.config import get_settings

        settings = get_settings()
        previous = settings.MCP_INTENT_POLICIES
        if self.tool in previous:
            raise RuntimeError(f"an intent policy for {self.tool!r} is already set")
        settings.MCP_INTENT_POLICIES = {**previous, self.tool: dict(self.policy)}
        try:
            yield
        finally:
            settings.MCP_INTENT_POLICIES = previous

    def sign(
        self,
        *,
        wallet_id: str,
        key_id: str,
        permit_id: str,
        business_operation_id: str,
        arguments: Mapping[str, Any],
    ) -> SignedIntent:
        """Grant one use of ``business_operation_id`` under ``permit_id``."""
        now = int(time.time())
        operation_hash = intent_hash(
            self.policy["principal"],
            self.policy["provider_target"],
            business_operation_id,
        )
        grant = {
            **{
                key: value
                for key, value in self.policy.items()
                if key not in ("public_key", "executor_public_key")
            },
            "version": INTENT_VERSION,
            "alg": "Ed25519",
            "wallet_id": wallet_id,
            "key_id": key_id,
            "permit_id": permit_id,
            "tool": self.tool,
            "effect_hash": _sha256_hex(dict(arguments)),
            "business_operation_id": business_operation_id,
            "intent_hash": operation_hash,
            "nbf": now - GRANT_LIFETIME_SECONDS // 2,
            "exp": now + GRANT_LIFETIME_SECONDS,
            "maxUses": 1,
            "nonce": uuid.uuid4().hex,
        }
        signature = _b64url(self.issuer.sign(_jcs(grant)))
        origin_signature = _b64url(
            self.executor.sign(_jcs(["amw-origin-v1", grant, signature]))
        )
        header = _b64url(
            _jcs(
                {
                    "grant": grant,
                    "signature": signature,
                    "origin_signature": origin_signature,
                }
            )
        )
        return SignedIntent(
            header=header,
            signature=signature,
            origin_signature=origin_signature,
            permit_id=permit_id,
            business_operation_id=business_operation_id,
            intent_hash=operation_hash,
            authorization_hash=_sha256_hex(grant),
            nbf=int(grant["nbf"]),
            exp=int(grant["exp"]),
        )


__all__ = [
    "GRANT_LIFETIME_SECONDS",
    "INTENT_HEADER",
    "IntentPilot",
    "SignedIntent",
    "intent_hash",
]
