"""
Database package for Agent Middleware API.
Provides SQLModel-based database models and session management.
"""

from .database import (
    get_engine,
    get_session_factory,
    init_db,
    close_db,
    DatabaseManager,
)

from .models import (
    WalletModel,
    LedgerEntryModel,
    BillingAlertModel,
)

# Register pilot tables for both Alembic metadata and ephemeral SQLite.
from . import intent_models, outcome_models, transparency_models  # noqa: F401

__all__ = [
    "get_engine",
    "get_session_factory",
    "init_db",
    "close_db",
    "DatabaseManager",
    "WalletModel",
    "LedgerEntryModel",
    "BillingAlertModel",
]
