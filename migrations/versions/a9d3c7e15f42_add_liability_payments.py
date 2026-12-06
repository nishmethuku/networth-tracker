"""add liability_payments (payment history for credit cards and loans)

Revision ID: a9d3c7e15f42
Revises: e2b7d4a91c58
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a9d3c7e15f42"
down_revision = "e2b7d4a91c58"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "liability_payments",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("liability_id", sa.BigInteger(), sa.ForeignKey("liabilities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("amount", sa.Numeric(18, 4), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column("paid_from_name", sa.String(length=128)),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_liability_payments_user_id", "liability_payments", ["user_id"])
    op.create_index("ix_liability_payments_liability_id", "liability_payments", ["liability_id"])


def downgrade():
    op.drop_index("ix_liability_payments_liability_id", table_name="liability_payments")
    op.drop_index("ix_liability_payments_user_id", table_name="liability_payments")
    op.drop_table("liability_payments")
