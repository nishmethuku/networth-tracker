"""add event_date to holding_valuations (date of the purchase or expense behind a balance)

Revision ID: b4e8f2a63c17
Revises: a9d3c7e15f42
"""
import sqlalchemy as sa
from alembic import op

revision = "b4e8f2a63c17"
down_revision = "a9d3c7e15f42"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("holding_valuations", sa.Column("event_date", sa.Date(), nullable=True))


def downgrade():
    op.drop_column("holding_valuations", "event_date")
