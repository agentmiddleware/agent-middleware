"""Signed grants for one operation with independently provisioned callers."""

from __future__ import annotations

import base64
from dataclasses import InitVar, dataclass, field
from datetime import timedelta
import hashlib
import time
from typing import Any
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import AsyncClient

from app.core.time import utc_now
from app.services.intents import logical_intent_hash
from app.services.jcs import dumps
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet


def base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


@dataclass(kw_only=True)
class SignedIntentFixture:
    """Keep both signers in the test parent. Workers only need the public policy."""

    tool_name: str
    arguments: dict[str, Any]
    upstream_origin: InitVar[str]
    upstream_tool_name: InitVar[str]
    issuer: Ed25519PrivateKey = field(
        default_factory=Ed25519PrivateKey.generate, repr=False
    )
    executor: Ed25519PrivateKey = field(
        default_factory=Ed25519PrivateKey.generate, repr=False
    )
    operation: str = field(default_factory=lambda: uuid.uuid4().hex)
    policy: dict[str, str] = field(init=False)

    def __post_init__(self, upstream_origin: str, upstream_tool_name: str) -> None:
        self.policy = {
            **{
                k: uuid.uuid4().hex
                for k in (
                    "principal",
                    "authorizer",
                    "executor",
                    "audience",
                    "provider_target",
                    "kid",
                    "executor_kid",
                )
            },
            "upstream_origin": upstream_origin,
            "upstream_tool_name": upstream_tool_name,
            "policy_hash": hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
            "public_key": base64url(self.issuer.public_key().public_bytes_raw()),
            "executor_public_key": base64url(
                self.executor.public_key().public_bytes_raw()
            ),
        }

    @property
    def intent_hash(self) -> str:
        return logical_intent_hash(
            self.policy["principal"], self.policy["provider_target"], self.operation
        )

    def sign(
        self,
        agent: dict[str, Any],
        *,
        forged_origin: bool = False,
        forged_authorizer: bool = False,
        **changes: Any,
    ) -> str:
        now = int(time.time())
        grant = {
            **{
                k: v
                for k, v in self.policy.items()
                if k not in ("public_key", "executor_public_key")
            },
            "version": "amw-intent-v1",
            "alg": "Ed25519",
            "wallet_id": agent["agent_wallet_id"],
            "key_id": agent["key_id"],
            "permit_id": agent["permit_id"],
            "tool": self.tool_name,
            "effect_hash": hashlib.sha256(dumps(self.arguments)).hexdigest(),
            "business_operation_id": self.operation,
            "intent_hash": self.intent_hash,
            "nbf": now - 60,
            "exp": now + 120,
            "maxUses": 1,
            "nonce": uuid.uuid4().hex,
            **changes,
        }
        authorizer = self.executor if forged_authorizer else self.issuer
        signature = base64url(authorizer.sign(dumps(grant)))
        signer = self.issuer if forged_origin else self.executor
        proof = base64url(signer.sign(dumps(["amw-origin-v1", grant, signature])))
        return base64url(
            dumps({"grant": grant, "signature": signature, "origin_signature": proof})
        )

    async def issue(
        self, client: AsyncClient, *, outcome_contract: str | None = None
    ) -> dict[str, Any]:
        """Provision an independent wallet, key and ordinary tool permit."""
        agent = await provision_agent_wallet(client)
        wallet_id = agent["agent_wallet_id"]
        wallet = await client.get(
            f"/v1/billing/wallets/{wallet_id}", headers=BOOTSTRAP_HEADERS
        )
        assert wallet.status_code == 200
        permit = await client.post(
            "/v1/permits",
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": uuid.uuid4().hex},
            json={
                "issuer_wallet_id": wallet_id,
                "subject_wallet_id": wallet_id,
                "subject_key_id": agent["key_id"],
                "allowed_tools": [self.tool_name],
                "scopes": [f"tool:{self.tool_name}:invoke", "billing:charge"],
                "max_credits": wallet.json()["balance"],
                "business_operation_id": self.operation,
                "outcome_contract": outcome_contract,
                "expires_at": (utc_now() + timedelta(minutes=30)).isoformat(),
            },
        )
        assert permit.status_code == 201, permit.text
        issued = permit.json()
        assert issued["max_calls_per_tool"] == {self.tool_name: 1}
        agent["permit_id"] = issued["permit_id"]
        agent["header"] = self.sign(agent)
        return agent
