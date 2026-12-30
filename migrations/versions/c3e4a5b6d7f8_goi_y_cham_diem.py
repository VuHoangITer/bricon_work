"""Gợi ý để điểm cao hơn và mẫu báo cáo khi bot chấm

Revision ID: c3e4a5b6d7f8
Revises: b2d3f4a5c6e7
"""
from alembic import op
import sqlalchemy as sa

revision = "c3e4a5b6d7f8"
down_revision = "b2d3f4a5c6e7"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("danh_gia", sa.Column("goi_y", sa.Text(), nullable=True))
    op.add_column("danh_gia", sa.Column("mau_bao_cao", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("danh_gia", "mau_bao_cao")
    op.drop_column("danh_gia", "goi_y")
