"""Append-only observations. Financial state belongs exclusively to the gateway."""

from sqlalchemy import CheckConstraint, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


class ReceiptOutcomeModel(SQLModel, table=True):
    __tablename__ = "receipt_outcomes"
    __table_args__ = (
        UniqueConstraint("receipt_id", "sequence", name="uq_outcome_revision"),
        UniqueConstraint("receipt_id", "evidence_digest", name="uq_outcome_evidence"),
        CheckConstraint("sequence >= 1", name="ck_outcome_sequence"),
    )

    outcome_id: str = Field(primary_key=True, max_length=64)
    receipt_id: str = Field(max_length=64, foreign_key="receipts.receipt_id")
    sequence: int
    evidence_digest: str = Field(max_length=64)
    signing_input: str = Field(sa_type=Text)
    signature: str = Field(max_length=86)
