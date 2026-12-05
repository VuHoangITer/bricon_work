"""Ngày nghỉ lễ: nghỉ nửa buổi (sáng/chiều) và có lương / không lương

Revision ID: e1f2a3b4c5d6
Revises: d0e1f2a3b4c5
"""
from alembic import op
import sqlalchemy as sa

revision = "e1f2a3b4c5d6"
down_revision = "d0e1f2a3b4c5"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("ngay_nghi_le", sa.Column("buoi", sa.String(10), nullable=False, server_default="ca_ngay"))
    op.add_column("ngay_nghi_le", sa.Column("co_luong", sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade():
    op.drop_column("ngay_nghi_le", "co_luong")
    op.drop_column("ngay_nghi_le", "buoi")
