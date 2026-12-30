"""Số giờ ước tính của công việc

Revision ID: f6b7d8e9a0c1
Revises: e5a6c7d8f9b0
"""
from alembic import op
import sqlalchemy as sa

revision = "f6b7d8e9a0c1"
down_revision = "e5a6c7d8f9b0"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("cong_viec", sa.Column("gio_uoc", sa.Float(), nullable=True))


def downgrade():
    op.drop_column("cong_viec", "gio_uoc")
