"""Monnify: checkout reference on payments, full payout account number, provider on settlements

Revision ID: 014_monnify
Revises: 013_refunds
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "014_monnify"
down_revision: Union[str, None] = "013_refunds"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("payments", sa.Column("checkout_reference", sa.String(255), nullable=True))
    op.add_column("payout_accounts", sa.Column("account_number", sa.String(20), nullable=True))
    op.add_column("settlements", sa.Column("provider", sa.String(20), nullable=True))
    op.add_column("settlements", sa.Column("provider_reference", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_settlements_provider_reference", "settlements", ["provider_reference"])
    op.execute("update settlements set provider = 'bachs' where provider is null")


def downgrade() -> None:
    op.drop_constraint("uq_settlements_provider_reference", "settlements", type_="unique")
    op.drop_column("settlements", "provider_reference")
    op.drop_column("settlements", "provider")
    op.drop_column("payout_accounts", "account_number")
    op.drop_column("payments", "checkout_reference")
