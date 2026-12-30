"""Bot trò chuyện qua Zalo, ghi nhớ và đốc thúc

Revision ID: b2d3f4a5c6e7
Revises: a1c2e3f4b5d6
"""
from alembic import op
import sqlalchemy as sa

revision = "b2d3f4a5c6e7"
down_revision = "a1c2e3f4b5d6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("nguoi_dung", sa.Column("ma_lien_ket_zalo", sa.String(10), nullable=True))
    op.add_column("nguoi_dung", sa.Column("ma_lien_ket_han", sa.DateTime(), nullable=True))
    op.add_column("nguoi_dung", sa.Column("bot_hoi_luc", sa.DateTime(), nullable=True))
    op.create_table(
        "lien_ket_zalo",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("zalo_user_id", sa.String(120), nullable=False, unique=True),
        sa.Column("nguoi_dung_id", sa.Integer(), sa.ForeignKey("nguoi_dung.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tao_luc", sa.DateTime()),
    )
    op.create_index("ix_lien_ket_zalo_nguoi_dung_id", "lien_ket_zalo", ["nguoi_dung_id"])
    op.create_table(
        "tin_nhan_zalo",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("chat_id", sa.String(120), nullable=False),
        sa.Column("message_id", sa.String(120), unique=True),
        sa.Column("nguoi_dung_id", sa.Integer(), sa.ForeignKey("nguoi_dung.id", ondelete="CASCADE")),
        sa.Column("tu_bot", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("noi_dung", sa.Text(), nullable=False),
        sa.Column("tao_luc", sa.DateTime()),
    )
    op.create_index("ix_tin_nhan_zalo_chat_id", "tin_nhan_zalo", ["chat_id"])
    op.create_index("ix_tin_nhan_zalo_nguoi_dung_id", "tin_nhan_zalo", ["nguoi_dung_id"])
    op.create_index("ix_tin_nhan_zalo_tao_luc", "tin_nhan_zalo", ["tao_luc"])
    op.create_table(
        "ghi_nho_ai",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("loai", sa.String(20), nullable=False),
        sa.Column("noi_dung", sa.Text(), nullable=False),
        sa.Column("chi_quan_ly", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("trang_thai", sa.String(20), nullable=False),
        sa.Column("nguoi_tao_id", sa.Integer(), sa.ForeignKey("nguoi_dung.id", ondelete="SET NULL")),
        sa.Column("tao_luc", sa.DateTime()),
    )
    op.create_index("ix_ghi_nho_ai_trang_thai", "ghi_nho_ai", ["trang_thai"])


def downgrade():
    op.drop_table("ghi_nho_ai")
    op.drop_table("tin_nhan_zalo")
    op.drop_table("lien_ket_zalo")
    op.drop_column("nguoi_dung", "bot_hoi_luc")
    op.drop_column("nguoi_dung", "ma_lien_ket_han")
    op.drop_column("nguoi_dung", "ma_lien_ket_zalo")
