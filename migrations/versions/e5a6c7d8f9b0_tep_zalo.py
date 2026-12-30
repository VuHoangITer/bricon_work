"""Bot đọc tệp, ảnh gửi qua Zalo

Revision ID: e5a6c7d8f9b0
Revises: d4f5b6c7e8a9
"""
from alembic import op
import sqlalchemy as sa

revision = "e5a6c7d8f9b0"
down_revision = "d4f5b6c7e8a9"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tin_nhan_zalo", sa.Column("tep_url", sa.Text(), nullable=True))
    op.add_column("tin_nhan_zalo", sa.Column("tep_ten", sa.String(255), nullable=True))
    op.add_column("tin_nhan_zalo", sa.Column("tep_luu", sa.String(255), nullable=True))


def downgrade():
    op.drop_column("tin_nhan_zalo", "tep_luu")
    op.drop_column("tin_nhan_zalo", "tep_ten")
    op.drop_column("tin_nhan_zalo", "tep_url")
