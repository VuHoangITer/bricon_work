"""Quyền riêng: lập biên bản, tính lương, quản lý chấm công

Revision ID: f0a1b2c3d4e5
Revises: e1f2a3b4c5d6
"""
from alembic import op
import sqlalchemy as sa

revision = "f0a1b2c3d4e5"
down_revision = "e1f2a3b4c5d6"
branch_labels = None
depends_on = None

COT = ("quyen_lap_bien_ban", "quyen_tinh_luong", "quyen_cham_cong")


def upgrade():
    for c in COT:
        op.add_column("nguoi_dung", sa.Column(c, sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    for c in COT:
        op.drop_column("nguoi_dung", c)
