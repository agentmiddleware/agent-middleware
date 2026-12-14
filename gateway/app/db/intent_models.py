"""One authoritative reservation per logical operation in this deployment."""

from datetime import datetime

from sqlmodel import Field, SQLModel

from app.core.time import utc_now
from app.db.types import NaiveUTCDateTime


class IntentBindingModel(SQLModel, table=True):
    __tablename__ = "intent_bindings"

    intent_hash: str = Field(primary_key=True, max_length=64)
    attempt_id: str = Field(
        foreign_key="mcp_dispatch_attempts.attempt_id", max_length=64, unique=True
    )
    authorization_hash: str = Field(max_length=64)
    policy_fingerprint: str = Field(max_length=64)
    expires_at: datetime = Field(sa_type=NaiveUTCDateTime)
    reserved_at: datetime = Field(sa_type=NaiveUTCDateTime, default_factory=utc_now)
    consumed_at: datetime | None = Field(sa_type=NaiveUTCDateTime, default=None)
