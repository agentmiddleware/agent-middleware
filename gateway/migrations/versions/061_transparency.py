"""Wallet transparency commitments and independently witnessed batch heads."""

from alembic import op
import sqlalchemy as sa

revision = "061_transparency"
down_revision = "060_outcomes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("transparency_heads"):
        return
    op.create_table(
        "transparency_heads",
        sa.Column("wallet_key", sa.String(64), primary_key=True),
        sa.Column("last_seq", sa.BigInteger(), nullable=False),
        sa.Column("last_period", sa.BigInteger(), nullable=False),
        sa.Column("next_period", sa.BigInteger(), nullable=False),
        sa.Column("sealed_seq", sa.BigInteger(), nullable=False),
        sa.Column("previous", sa.String(64)),
    )
    op.create_index(
        "ix_transparency_heads_next_period", "transparency_heads", ["next_period"]
    )
    op.create_table(
        "transparency_leaves",
        sa.Column("wallet_key", sa.String(64), primary_key=True),
        sa.Column("seq", sa.BigInteger(), primary_key=True),
        sa.Column("period", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("record_id", sa.String(128), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("action_hash", sa.String(64)),
        sa.UniqueConstraint(
            "wallet_key", "kind", "record_id", name="uq_transparency_record"
        ),
    )
    op.create_index(
        "ix_transparency_batch", "transparency_leaves", ["wallet_key", "period", "seq"]
    )
    op.create_table(
        "transparency_checkpoints",
        sa.Column("wallet_key", sa.String(64), primary_key=True),
        sa.Column("period", sa.BigInteger(), primary_key=True),
        sa.Column("signing_input", sa.Text(), nullable=False),
        sa.Column("signature", sa.String(88), nullable=False),
        sa.Column("witness_signature", sa.String(88)),
        sa.Column("timestamp_response", sa.Text()),
    )


def downgrade() -> None:
    tables = ("transparency_heads", "transparency_leaves", "transparency_checkpoints")
    connection = op.get_bind()
    if not set(tables).issubset(sa.inspect(connection).get_table_names()):
        raise RuntimeError("061 downgrade refused for an incomplete transparency log")

    # Never commit Alembic's transaction here. On success it must own the
    # locks until both the schema and the version marker have committed.
    started_sqlite = (
        connection.dialect.name == "sqlite"
        and not connection.connection.driver_connection.in_transaction
    )
    if started_sqlite:
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    try:
        # Roll back only this revision on a refusal, a partially acquired
        # PostgreSQL lock set or a failed drop. Preserve any caller work.
        with connection.begin_nested():
            if connection.dialect.name == "postgresql":
                connection.exec_driver_sql(
                    f"LOCK TABLE {', '.join(tables)} IN ACCESS EXCLUSIVE MODE NOWAIT"
                )
            for table in tables:
                if connection.scalar(
                    sa.select(1).select_from(sa.table(table)).limit(1)
                ):
                    raise RuntimeError(
                        "061 downgrade refused while transparency records exist"
                    )
            for table in reversed(tables):
                op.drop_table(table)
    except BaseException:
        if started_sqlite and connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("ROLLBACK")
        raise
