"""Hỏi kế hoạch đầu ngày

Revision ID: d4f5b6c7e8a9
Revises: c3e4a5b6d7f8
"""
from alembic import op
import sqlalchemy as sa

revision = "d4f5b6c7e8a9"
down_revision = "c3e4a5b6d7f8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("nguoi_dung", sa.Column("hoi_ke_hoach_luc", sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column("nguoi_dung", "hoi_ke_hoach_luc")
