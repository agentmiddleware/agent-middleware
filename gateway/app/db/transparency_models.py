"""Wallet-scoped commitments. The empty wallet key is the gateway audit stream."""

from __future__ import annotations

from sqlalchemy import BigInteger, Index, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


class TransparencyHead(SQLModel, table=True):
    __tablename__ = "transparency_heads"

    wallet_key: str = Field(primary_key=True, max_length=64)
    last_seq: int = Field(sa_type=BigInteger)
    last_period: int = Field(sa_type=BigInteger)
    next_period: int = Field(sa_type=BigInteger, index=True)
    sealed_seq: int = Field(sa_type=BigInteger)
    previous: str | None = Field(default=None, max_length=64)


class TransparencyLeaf(SQLModel, table=True):
    __tablename__ = "transparency_leaves"
    __table_args__ = (
        UniqueConstraint(
            "wallet_key", "kind", "record_id", name="uq_transparency_record"
        ),
        Index("ix_transparency_batch", "wallet_key", "period", "seq"),
    )

    wallet_key: str = Field(primary_key=True, max_length=64)
    seq: int = Field(primary_key=True, sa_type=BigInteger)
    period: int = Field(sa_type=BigInteger)
    kind: str = Field(max_length=16)
    record_id: str = Field(max_length=128)
    digest: str = Field(max_length=64)
    action_hash: str | None = Field(default=None, max_length=64)


class TransparencyCheckpoint(SQLModel, table=True):
    __tablename__ = "transparency_checkpoints"

    wallet_key: str = Field(primary_key=True, max_length=64)
    period: int = Field(primary_key=True, sa_type=BigInteger)
    signing_input: str = Field(sa_type=Text)
    signature: str = Field(max_length=88)
    witness_signature: str | None = Field(default=None, max_length=88)
    timestamp_response: str | None = Field(default=None, sa_type=Text)
