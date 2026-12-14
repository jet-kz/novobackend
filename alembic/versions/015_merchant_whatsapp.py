"""merchant_whatsapp: verified WhatsApp numbers for merchant order alerts

Revision ID: 015_merchant_whatsapp
Revises: 014_monnify
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "015_merchant_whatsapp"
down_revision: Union[str, None] = "014_monnify"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "merchant_whatsapp",
        sa.Column("merchant_id", UUID(as_uuid=True), sa.ForeignKey("merchants.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("phone", sa.String(20), nullable=False, index=True),
        sa.Column("alerts_on", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.execute("ALTER TABLE merchant_whatsapp ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("merchant_whatsapp")
