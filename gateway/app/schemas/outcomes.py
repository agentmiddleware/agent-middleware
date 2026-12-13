"""Local pilot contract. Provider signing input is the JCS evidence minus signature."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.services.signing_keys import RECEIPT_CANONICALIZATION

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Identifier = Annotated[
    str, Field(min_length=1, max_length=256, pattern=r"^[^\s\p{Cc}]+$")
]
Signature = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{86}$")]
Trust = Literal["provider_readback", "provider_signed", "agent_self_report", "none"]
Outcome = Literal[
    "confirmed_success",
    "confirmed_effect_mismatch",
    "delivery_uncertain",
    "operator_review",
]


class AssertionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    assertion_id: Identifier
    result: Literal["satisfied", "contradicted", "unestablished"]


class ObservationFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    effect_contract_ref: Identifier
    invocation_id: Identifier
    receipt_digest: Digest
    business_operation_id: Identifier
    intended_effect_digest: Digest
    observed_effect_digest: Digest | None
    verdict: Literal["PASS", "FAIL", "NO_EVIDENCE"]
    assertion_results: list[AssertionResult] = Field(max_length=32)
    observation_source: Identifier
    evidence_ref: Identifier | None
    observed_at: str = Field(
        pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|\+00:00)$"
    )

    @field_validator("observed_at")
    @classmethod
    def valid_timestamp(cls, value: str) -> str:
        datetime.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def distinct_assertions(self) -> ObservationFields:
        if len({a.assertion_id for a in self.assertion_results}) != len(
            self.assertion_results
        ):
            raise ValueError("duplicate_assertion_id")
        return self


class EvidenceSubmission(ObservationFields):
    schema_version: Literal["amw-evidence-v0.1"]
    signer: Identifier | None = None
    alg: Literal["Ed25519"] | None = None
    kid: Identifier | None = None
    signature: Signature | None = None

    @model_validator(mode="after")
    def signature_shape(self) -> EvidenceSubmission:
        fields = {"signer", "alg", "kid", "signature"}
        if self.observation_source == "agent_self_report":
            if fields & self.model_fields_set:
                raise ValueError("unexpected_signing_fields")
        elif not all(getattr(self, field) for field in fields):
            raise ValueError("provider_signature_required")
        return self


class OutcomeResponse(ObservationFields):
    version: Literal["outcome-v1"]
    outcome_id: str
    intent_ref: Digest | None
    execution_ref: str | None
    execution_ref_matches: bool | None
    receipt_id: str
    wallet_id: str
    tool: str
    sequence: int
    previous_outcome_digest: Digest | None
    evidence_digest: Digest
    evidence_signer: str | None
    evidence_kid: str | None
    evidence_signature: Signature | None
    artifact_integrity: Literal["verified", "unsigned", "unavailable"]
    observation_trust: Trust
    outcome: Outcome
    observation_deadline: str
    created_at: str
    alg: Literal["Ed25519"]
    kid: str
    payload_hash: Digest
    signing_input: str
    signature: Signature
    canonicalization: str = RECEIPT_CANONICALIZATION
    keys_url: str = "/.well-known/trust-keys.json"
