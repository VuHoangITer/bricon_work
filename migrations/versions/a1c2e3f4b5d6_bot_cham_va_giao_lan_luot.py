"""Bot tự chấm sao, giao từng việc một

Revision ID: a1c2e3f4b5d6
Revises: f0a1b2c3d4e5
"""
from alembic import op
import sqlalchemy as sa

revision = "a1c2e3f4b5d6"
down_revision = "f0a1b2c3d4e5"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("cong_viec", sa.Column("giao_luc", sa.DateTime(), nullable=True))
    op.add_column("cong_viec", sa.Column("ai_cham", sa.String(20), nullable=True))
    op.add_column("danh_gia", sa.Column("boi_ai", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    # Bản cũ không biết trạng thái "xep_hang" -> trả về Mới giao.
    op.execute("UPDATE cong_viec SET trang_thai = 'moi' WHERE trang_thai = 'xep_hang'")
    op.drop_column("danh_gia", "boi_ai")
    op.drop_column("cong_viec", "ai_cham")
    op.drop_column("cong_viec", "giao_luc")
