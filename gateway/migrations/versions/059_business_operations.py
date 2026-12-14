"""Add opt-in signed operation and dispatch evidence bindings."""

import sqlalchemy as sa
from alembic import op

revision = "059_business_operations"
down_revision = "058_seal_legacy_audit_chains"
branch_labels = None
depends_on = None

_FIELDS = {
    "wallets": {"freeze_reason": 64},
    "permits": {"business_operation_id": 128, "outcome_contract": 128},
    "mcp_dispatch_attempts": {
        "business_operation_id": 128,
        "outcome_contract": 128,
        "intended_effect_json": None,
        "intent_ref": 64,
        "execution_ref": 256,
    },
}


def upgrade() -> None:
    for table, fields in _FIELDS.items():
        for name, length in fields.items():
            op.add_column(
                table,
                sa.Column(
                    name, sa.String(length) if length else sa.Text(), nullable=True
                ),
            )


def downgrade() -> None:
    # Never remove signed fields from a permit or the evidence behind a receipt.
    for table, fields in _FIELDS.items():
        conditions = " OR ".join(f"{name} IS NOT NULL" for name in fields)
        if (
            op.get_bind()
            .execute(sa.text(f"SELECT 1 FROM {table} WHERE {conditions} LIMIT 1"))
            .first()
        ):
            raise RuntimeError("Cannot remove populated operation or freeze metadata")
    for table, fields in _FIELDS.items():
        for name in fields:
            op.drop_column(table, name)
