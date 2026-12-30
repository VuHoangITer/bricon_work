"""Lớp dịch vụ: gửi Zalo, lưu file, tính toạ độ, tính KPI, xuất Excel.

Phần tích hợp OpenAI (gợi ý mô tả, trợ lý AI hỏi-đáp) đã tách sang
dich_vu_ai.py — xem file đó nếu cần sửa/đọc phần AI.
"""
import math
import os
import re
import threading
import uuid
from datetime import datetime, date, timedelta
from io import BytesIO

import requests
from flask import current_app
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from PIL import Image as PILImage
from werkzeug.utils import secure_filename

from extensions import db
from models import (BuoiNghi, ChamCong, CongViec, DanhGia, DiemChamCong, DoUuTien,
                    GhiChuNop, LogZalo, LoaiDinhKem, MucSao, NguoiDung, ThongBao, TrangThai,
                    VaiTro, gio_vn_hien_tai, ngay_vn_hien_tai)

# ---------------------------------------------------------------------------
# GỬI ZALO
# ---------------------------------------------------------------------------

def _bot_token(nguoi_dung: NguoiDung | None) -> str:
    if nguoi_dung and nguoi_dung.bot_zalo and nguoi_dung.bot_zalo.dang_hoat_dong:
        return nguoi_dung.bot_zalo.token
    return current_app.config["ZALO_DEFAULT_BOT_TOKEN"]


def gui_zalo(chat_id: str, noi_dung: str, nguoi_dung: NguoiDung | None = None,
             cong_viec: CongViec | None = None, token_ghi_de: str | None = None) -> bool:
    """Gửi 1 tin nhắn text tới 1 chat Zalo. Luôn ghi log, không bao giờ raise.

    Không để lỗi Zalo làm hỏng giao dịch chính (giao việc, duyệt việc...).
    token_ghi_de dùng khi gửi không gắn với 1 nhân viên cụ thể (VD: nhóm QL).
    """
    log = LogZalo(
        nguoi_dung_id=nguoi_dung.id if nguoi_dung else None,
        cong_viec_id=cong_viec.id if cong_viec else None,
        chat_id=chat_id,
        noi_dung=noi_dung,
    )
    token = token_ghi_de or _bot_token(nguoi_dung)
    if not chat_id or not token:
        log.phan_hoi = "Thiếu chat_id hoặc bot token"
        db.session.add(log)
        return False

    url = f"{current_app.config['ZALO_API_BASE']}{token}/sendMessage"
    try:
        r = requests.post(url, json={"chat_id": chat_id, "text": noi_dung}, timeout=10)
        log.thanh_cong = r.ok
        log.phan_hoi = r.text[:1000]
    except Exception as e:  # noqa: BLE001
        log.thanh_cong = False
        log.phan_hoi = f"{type(e).__name__}: {e}"[:1000]
    db.session.add(log)
    return log.thanh_cong


def link_anh_zalo(duong_dan: str) -> str:
    """Link công khai của 1 ảnh để Zalo tự tải về (sendPhoto). Dùng
    ZALO_MEDIA_BASE_URL (mặc định = BASE_URL) — tách riêng để khi đổi tên
    miền vẫn gửi ảnh được qua tên miền cũ Zalo đã tin tưởng."""
    return f"{current_app.config['ZALO_MEDIA_BASE_URL']}/media-cong-khai/{duong_dan}"


def gui_zalo_anh(chat_id: str, url_anh: str, caption: str = "",
                  nguoi_dung: NguoiDung | None = None,
                  cong_viec: CongViec | None = None, token_ghi_de: str | None = None) -> bool:
    """Gửi 1 ẢNH THẬT vào khung chat Zalo (API sendPhoto) — khác gui_zalo
    (chỉ gửi text/link). Luôn ghi log, không bao giờ raise.

    url_anh BẮT BUỘC là URL công khai (Zalo tự GET để tải ảnh về, không có
    phiên đăng nhập của ai) — dùng đúng route /media-cong-khai/..., KHÔNG
    dùng /media/... (route đó yêu cầu đăng nhập, Zalo sẽ tải thất bại).
    """
    log = LogZalo(
        nguoi_dung_id=nguoi_dung.id if nguoi_dung else None,
        cong_viec_id=cong_viec.id if cong_viec else None,
        chat_id=chat_id,
        noi_dung=f"[ẢNH] {caption or url_anh}",
    )
    token = token_ghi_de or _bot_token(nguoi_dung)
    if not chat_id or not token:
        log.phan_hoi = "Thiếu chat_id hoặc bot token"
        db.session.add(log)
        return False

    url = f"{current_app.config['ZALO_API_BASE']}{token}/sendPhoto"
    du_lieu = {"chat_id": chat_id, "photo": url_anh}
    if caption:
        du_lieu["caption"] = caption[:2000]
    try:
        r = requests.post(url, json=du_lieu, timeout=15)
        log.thanh_cong = r.ok
        log.phan_hoi = r.text[:1000]
    except Exception as e:  # noqa: BLE001
        log.thanh_cong = False
        log.phan_hoi = f"{type(e).__name__}: {e}"[:1000]
    db.session.add(log)
    return log.thanh_cong


def nguoi_cung_nhom(chat_id: str | None) -> list[NguoiDung]:
    """Nhân viên đang làm cùng dùng 1 nhóm Zalo (1 nhóm có thể chung cho
    nhiều người, VD 2 nhân viên kho chung 1 nhóm)."""
    if not chat_id:
        return []
    return NguoiDung.query.filter_by(zalo_group_id=chat_id, dang_hoat_dong=True).order_by(NguoiDung.ho_ten).all()


def _ghi_ten_neu_chung_nhom(nv: NguoiDung, noi_dung: str) -> str:
    """Nhóm Zalo dùng chung nhiều người -> thêm dòng tên người nhận ở đầu tin
    riêng ("Bạn có việc mới…") để cả nhóm biết tin này của ai."""
    if noi_dung and len(nguoi_cung_nhom(nv.zalo_group_id)) > 1:
        return f"👤 {nv.ho_ten}\n{noi_dung}"
    return noi_dung


def gui_cho_nhan_vien(nv: NguoiDung, noi_dung: str, cong_viec: CongViec | None = None) -> bool:
    return gui_zalo(nv.zalo_group_id, _ghi_ten_neu_chung_nhom(nv, noi_dung), nguoi_dung=nv, cong_viec=cong_viec)


def gui_anh_cho_nhan_vien(nv: NguoiDung, url_anh: str, caption: str = "",
                          cong_viec: CongViec | None = None) -> bool:
    return gui_zalo_anh(nv.zalo_group_id, url_anh, _ghi_ten_neu_chung_nhom(nv, caption) if caption else caption,
                        nguoi_dung=nv, cong_viec=cong_viec)


def gui_chung_nhan_vien(ds: list[NguoiDung], noi_dung: str, ghi_ten: bool = False) -> int:
    """Gửi CÙNG 1 nội dung cho nhiều nhân viên — nhóm Zalo dùng chung chỉ
    nhận 1 lần (không lặp tin). ghi_ten=True: nhóm chung thì ghi tên những
    người trong danh sách thuộc nhóm đó (VD nhắc chấm công đúng người).
    Trả về số nhân viên đã được báo (gửi thành công)."""
    theo_nhom: dict[str, list[NguoiDung]] = {}
    for nv in ds:
        if nv.zalo_group_id:
            theo_nhom.setdefault(nv.zalo_group_id, []).append(nv)
    so = 0
    for nhom in theo_nhom.values():
        nd = noi_dung
        if ghi_ten and len(nguoi_cung_nhom(nhom[0].zalo_group_id)) > 1:
            nd = f"👤 {', '.join(n.ho_ten for n in nhom)}\n{noi_dung}"
        if gui_zalo(nhom[0].zalo_group_id, nd, nguoi_dung=nhom[0]):
            so += len(nhom)
    return so


def gui_nhom_ql(noi_dung: str, cong_viec: CongViec | None = None) -> bool:
    """Gửi vào nhóm Quản Lý. Dùng token riêng của bot phụ trách nhóm QL."""
    token = current_app.config["ZALO_BOT_TOKEN_QL"] or current_app.config["ZALO_DEFAULT_BOT_TOKEN"]
    return gui_zalo(current_app.config["ZALO_GROUP_QL"], noi_dung,
                    cong_viec=cong_viec, token_ghi_de=token)


def gui_anh_nhom_ql(url_anh: str, caption: str = "") -> bool:
    """Gửi ẢNH THẬT vào nhóm Quản Lý (sendPhoto) — dùng cùng token với
    gui_nhom_ql, giống gui_anh_cho_nhan_vien nhưng cho nhóm QL."""
    token = current_app.config["ZALO_BOT_TOKEN_QL"] or current_app.config["ZALO_DEFAULT_BOT_TOKEN"]
    return gui_zalo_anh(current_app.config["ZALO_GROUP_QL"], url_anh, caption, token_ghi_de=token)


# ---------------------------------------------------------------------------
# NGHỈ PHÉP
# ---------------------------------------------------------------------------

def co_nghi_phep_buoi(nguoi_dung_id: int, ngay, buoi: str) -> bool:
    """True nếu nhân viên có nghỉ phép đã ghi nhận cho đúng buổi này (hoặc
    cả ngày), HOẶC công ty cho nghỉ buổi này (Ngày nghỉ nửa buổi) — dùng để
    bỏ qua tính đi trễ/về sớm cho đúng buổi không phải làm (VD công ty cho
    nghỉ chiều -> về lúc 11:30 không bị tính về sớm)."""
    from models import XinNghi
    if cong_ty_nghi_buoi(ngay, buoi):
        return True
    return XinNghi.query.filter(
        XinNghi.nguoi_dung_id == nguoi_dung_id,
        XinNghi.ngay == ngay,
        XinNghi.buoi.in_((buoi, BuoiNghi.CA_NGAY)),
    ).first() is not None


def bao_xin_nghi(nguoi_dung: NguoiDung, ngay_dau, ngay_cuoi, buoi: str,
                  ly_do: str, so_ngay_cong: float, ban_giao_cho: NguoiDung | None,
                  duong_dan_pdf: str):
    """Báo 1 tin gộp vào nhóm QL khi có người xin nghỉ (đã tự động duyệt qua
    đơn PDF ký điện tử) — không cần ai duyệt tay, nhưng vẫn cho sếp biết."""
    if ngay_dau == ngay_cuoi:
        thoi_gian = f"Ngày {ngay_dau:%d/%m/%Y} — {BuoiNghi.NHAN.get(buoi, buoi)}"
    else:
        thoi_gian = f"Từ ngày {ngay_dau:%d/%m/%Y} đến ngày {ngay_cuoi:%d/%m/%Y} (cả ngày)"
    nd = (
        f"🏖️ Đã ghi nhận nghỉ phép — tự động duyệt qua đơn ký điện tử\n\n"
        f"{nguoi_dung.ho_ten} ({nguoi_dung.ma_dinh_danh})\n"
        f"{thoi_gian}\n"
        f"Tính {so_ngay_cong:g} ngày công.\n"
        f"Lý do: {ly_do}"
    )
    if ban_giao_cho:
        nd += f"\nBàn giao công việc cho: {ban_giao_cho.ho_ten}"
    nd += f"\n\nXem đơn (PDF):\n{current_app.config['BASE_URL']}/media/{duong_dan_pdf}"
    gui_nhom_ql(nd)


def bao_tu_choi_xin_nghi(xn: "XinNghi", nguoi_xoa: NguoiDung):
    """Báo cho nhân viên khi Admin/Sếp xoá (từ chối) 1 ngày nghỉ phép đã
    được hệ thống tự động duyệt trước đó — họ cần biết để còn đi làm lại
    đúng ngày, không âm thầm xoá."""
    nd = (
        f"🚫 Đơn xin nghỉ phép của bạn KHÔNG được duyệt\n\n"
        f"Ngày {xn.ngay:%d/%m/%Y} — {xn.ten_buoi}\n"
        f"Lý do đã xin: {xn.ghi_chu or '—'}\n"
        f"Người từ chối: {nguoi_xoa.ho_ten}\n\n"
        f"Bạn cần đi làm bình thường vào ngày trên. Liên hệ lại nếu cần trao đổi thêm."
    )
    gui_cho_nhan_vien(xn.nguoi_dung, nd)


def _pdf_txt(s) -> str:
    """Chuẩn hoá văn bản NGƯỜI DÙNG GÕ trước khi đưa vào Paragraph của
    reportlab: reportlab đọc chuỗi như XML, nên ký tự &, <, > (rất hay gặp
    trong link, VD "?a=1&b=2") làm hỏng việc tạo PDF -> phải escape; xuống
    dòng đổi thành <br/>. Link dài không dấu cách vẫn tự ngắt dòng nhờ
    splitLongWords mặc định của reportlab."""
    from xml.sax.saxutils import escape
    return escape(str(s or "")).replace("\n", "<br/>")


def _dang_ky_font_unicode():
    """Đăng ký font DejaVu Sans (có dấu tiếng Việt) cho reportlab — chỉ cần
    làm 1 lần. Font mặc định của reportlab (Helvetica...) không có dấu
    tiếng Việt nên không dùng được cho đơn xin nghỉ."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    if "DejaVu" in pdfmetrics.getRegisteredFontNames():
        return
    thu_muc_font = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "fonts")
    pdfmetrics.registerFont(TTFont("DejaVu", os.path.join(thu_muc_font, "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("DejaVu-Bold", os.path.join(thu_muc_font, "DejaVuSans-Bold.ttf")))


def cat_anh_chu_ky(chu_ky_png: bytes, le: int = 8) -> bytes:
    """Cắt ảnh chữ ký (canvas PNG nền trong suốt) về đúng vùng có mực, chừa
    thêm 1 chút lề — dùng CHUNG cho cả lúc xem trước (route xem_truoc_chu_ky)
    và lúc nhúng thật vào PDF (tao_pdf_don_xin_nghi), để "xem trước" luôn
    khớp 100% với PDF thật, không lệch thuật toán giữa 2 nơi.

    Dùng PIL.Image.getbbox() (toàn bộ pixel có mực, dù đậm hay nhạt) — từng
    thử cách "chỉ tính cột/dòng có mật độ mực đủ dày" để loại đuôi ký mảnh,
    nhưng cách đó dễ cắt nhầm luôn cả nét chữ ký thật (không chỉ đuôi) nên
    bỏ, chấp nhận đổi lại: nếu ai ký kèm 1 nét vuốt dài tách hẳn ra xa thân
    chữ ký, bbox sẽ rộng hơn 1 chút — vẫn tốt hơn nhiều so với mất nét.

    Trả về bytes PNG đã cắt (nguyên bản nếu canvas trắng, không có gì để cắt).
    """
    anh = PILImage.open(BytesIO(chu_ky_png))
    hop = anh.getbbox()
    if hop:
        x0, y0, x1, y1 = hop
        x0 = max(0, x0 - le)
        y0 = max(0, y0 - le)
        x1 = min(anh.width, x1 + le)
        y1 = min(anh.height, y1 + le)
        anh = anh.crop((x0, y0, x1, y1))
    buf = BytesIO()
    anh.save(buf, format="PNG")
    return buf.getvalue()


def tao_pdf_don_xin_nghi(nguoi_dung: NguoiDung, ngay_dau: date, ngay_cuoi: date,
                          buoi: str, ly_do: str, ban_giao_cho: NguoiDung | None,
                          chu_ky_png: bytes) -> bytes:
    """Sinh file PDF đơn xin nghỉ phép theo đúng thể thức văn bản hành chính
    (quốc hiệu tiêu ngữ 2 cột, số văn bản, bảng thông tin người làm đơn),
    đã điền sẵn thông tin nhân viên + chữ ký điện tử vừa vẽ — thay cho việc
    nhân viên phải in ra, ký tay, chụp ảnh rồi tải lên như trước. Trả về
    nội dung PDF dạng bytes."""
    from reportlab.lib.colors import HexColor
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Image as RLImage
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.platypus.flowables import HRFlowable

    _dang_ky_font_unicode()

    VANG_DAM = HexColor("#8A6A1E")
    XAM = HexColor("#75746E")
    XAM_VIEN = HexColor("#E8E6E1")
    DEN = HexColor("#1C1C1A")
    XANH = HexColor("#3F7D55")
    XANH_NHAT = HexColor("#EAF3EC")

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        topMargin=1.4 * cm, bottomMargin=1.4 * cm, leftMargin=2.3 * cm, rightMargin=2.3 * cm,
    )
    rong_trang = A4[0] - 2.3 * cm - 2.3 * cm

    kieu_quoc_hieu = ParagraphStyle("quoc_hieu", fontName="DejaVu-Bold", fontSize=13, alignment=TA_CENTER, leading=16)
    kieu_tieu_ngu = ParagraphStyle("tieu_ngu", fontName="DejaVu", fontSize=11.5, alignment=TA_CENTER, leading=15)
    kieu_tieu_de = ParagraphStyle("tieu_de", fontName="DejaVu-Bold", fontSize=16, alignment=TA_CENTER,
                                  textColor=DEN, spaceBefore=8, spaceAfter=14)
    kieu_de_muc = ParagraphStyle("de_muc", fontName="DejaVu-Bold", fontSize=10.5, textColor=VANG_DAM,
                                 spaceBefore=12, spaceAfter=6)
    kieu_thuong = ParagraphStyle("thuong", fontName="DejaVu", fontSize=10.5, alignment=TA_JUSTIFY,
                                 leading=15, spaceAfter=6, textColor=DEN)
    kieu_kinh_gui_nhan = ParagraphStyle("kinh_gui_nhan", fontName="DejaVu-Bold", fontSize=11, textColor=DEN)
    kieu_kinh_gui_gt = ParagraphStyle("kinh_gui_gt", fontName="DejaVu", fontSize=11, textColor=DEN,
                                      leading=15, spaceAfter=2)
    kieu_nhan_tt = ParagraphStyle("nhan_tt", fontName="DejaVu-Bold", fontSize=10, textColor=XAM)
    kieu_gt_tt = ParagraphStyle("gt_tt", fontName="DejaVu", fontSize=11, textColor=DEN)
    kieu_phai = ParagraphStyle("phai", fontName="DejaVu", fontSize=10.5, alignment=TA_RIGHT, textColor=DEN)
    kieu_phai_dam = ParagraphStyle("phai_dam", fontName="DejaVu-Bold", fontSize=11, alignment=TA_RIGHT, textColor=DEN)
    kieu_phai_nho = ParagraphStyle("phai_nho", fontName="DejaVu", fontSize=9, alignment=TA_RIGHT, textColor=XAM)
    kieu_xn_tieu_de = ParagraphStyle("xn_tieu_de", fontName="DejaVu-Bold", fontSize=9, alignment=TA_CENTER, textColor=XANH)
    kieu_xn_nd = ParagraphStyle("xn_nd", fontName="DejaVu", fontSize=8.7, alignment=TA_CENTER, textColor=DEN, leading=12.5)
    kieu_xn_tg = ParagraphStyle("xn_tg", fontName="DejaVu", fontSize=8, alignment=TA_CENTER, textColor=XAM, spaceBefore=4)

    bay_gio = gio_vn_hien_tai()

    # Quốc hiệu/tiêu ngữ đứng ngay đầu trang, căn giữa, chiếm trọn chiều
    # ngang trang — đúng thể thức văn bản hành chính, không kèm theo bất
    # kỳ letterhead công ty nào ở trên nó.
    noi_dung = [
        Paragraph("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", kieu_quoc_hieu),
        Paragraph("Độc lập - Tự do - Hạnh phúc", kieu_tieu_ngu),
        HRFlowable(width="32%", thickness=1, color=DEN, hAlign="CENTER", spaceBefore=3, spaceAfter=6),
        Paragraph("ĐƠN XIN NGHỈ PHÉP", kieu_tieu_de),
    ]

    # "Kính gửi" nhiều nơi nhận thì mỗi nơi xuống 1 dòng riêng, thẳng hàng
    # dưới dòng đầu — không viết liền thành 1 câu nối bằng dấu phẩy.
    cac_noi_nhan = ["Ban Giám đốc BRICON"]
    if nguoi_dung.vai_tro == VaiTro.NHAN_VIEN and nguoi_dung.bo_phan:
        cac_noi_nhan.append(f"Quản lý bộ phận {nguoi_dung.bo_phan.ten}")
    bang_kinh_gui = Table(
        [[Paragraph("Kính gửi:", kieu_kinh_gui_nhan),
          [Paragraph(dong, kieu_kinh_gui_gt) for dong in cac_noi_nhan]]],
        colWidths=[2.6 * cm, rong_trang - 2.6 * cm],
    )
    bang_kinh_gui.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    noi_dung.append(bang_kinh_gui)

    # ------------------------------------------------ bảng thông tin người làm đơn
    noi_dung.append(Paragraph("THÔNG TIN NGƯỜI LÀM ĐƠN", kieu_de_muc))

    def _hang_tt(nhan, gt):
        return [Paragraph(nhan, kieu_nhan_tt), Paragraph(gt, kieu_gt_tt)]

    du_lieu_tt = [
        _hang_tt("Họ và tên", nguoi_dung.ho_ten),
        _hang_tt("Mã nhân viên", nguoi_dung.ma_dinh_danh),
        _hang_tt("Chức vụ", nguoi_dung.chuc_vu.ten if nguoi_dung.chuc_vu else "—"),
        _hang_tt("Bộ phận", nguoi_dung.bo_phan.ten if nguoi_dung.bo_phan else "—"),
        _hang_tt("Điện thoại liên hệ", nguoi_dung.so_dien_thoai),
    ]
    bang_tt = Table(du_lieu_tt, colWidths=[rong_trang * 0.28, rong_trang * 0.72])
    bang_tt.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LINEBELOW", (0, 0), (-1, -2), 0.5, XAM_VIEN),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    noi_dung.append(bang_tt)

    # ------------------------------------------------ nội dung xin nghỉ
    noi_dung.append(Paragraph("NỘI DUNG XIN NGHỈ", kieu_de_muc))

    if ngay_dau == ngay_cuoi:
        so_ngay_hien = f"{BuoiNghi.SO_NGAY.get(buoi, 1.0):g} ngày ({BuoiNghi.NHAN.get(buoi, '')})"
        khoang_ngay = f"ngày {ngay_dau:%d/%m/%Y}"
    else:
        so_ngay = (ngay_cuoi - ngay_dau).days + 1
        so_ngay_hien = f"{so_ngay} ngày"
        khoang_ngay = f"từ ngày {ngay_dau:%d/%m/%Y} đến ngày {ngay_cuoi:%d/%m/%Y}"
    noi_dung.append(Paragraph(
        f"Kính đề Ban Giám đốc cho tôi nghỉ phép {so_ngay_hien}, {khoang_ngay}.", kieu_thuong))
    noi_dung.append(Paragraph(f"<b>Lý do:</b> {_pdf_txt(ly_do)}", kieu_thuong))

    if ban_giao_cho:
        chuc_vu_bgc = f" ({ban_giao_cho.chuc_vu.ten})" if ban_giao_cho.chuc_vu else ""
        noi_dung.append(Paragraph(
            f"Tôi đã bàn giao công việc trong thời gian nghỉ phép lại cho: "
            f"<b>{ban_giao_cho.ho_ten}</b>{chuc_vu_bgc}.", kieu_thuong))

    noi_dung.append(Paragraph(
        "Tôi xin cam kết thực hiện nghiêm túc thời gian nghỉ phép như đã đăng ký ở trên, "
        "chủ động sắp xếp và bàn giao công việc đầy đủ trước khi nghỉ để không làm ảnh hưởng "
        "đến tiến độ chung của bộ phận và công ty. Trong trường hợp cần thiết, tôi vẫn sẵn sàng "
        "phối hợp xử lý công việc từ xa. Tôi cam kết quay trở lại làm việc đúng thời hạn đã đăng ký "
        "và xin hoàn toàn chịu trách nhiệm nếu để xảy ra sai sót do việc nghỉ phép của mình gây ra.",
        kieu_thuong,
    ))
    noi_dung.append(Paragraph(
        "Kính mong Ban Giám đốc xem xét và tạo điều kiện chấp thuận cho tôi được nghỉ phép "
        "theo nguyện vọng trên. Tôi xin trân trọng cảm ơn!", kieu_thuong,
    ))
    noi_dung.append(Spacer(1, 8))

    # ------------------------------------------------ khung xác nhận + ký tên
    # Cắt bằng đúng hàm cat_anh_chu_ky() dùng chung với route xem trước, để
    # "xem trước" trên form luôn khớp 100% với PDF thật.
    buf_anh_ky = BytesIO(cat_anh_chu_ky(chu_ky_png))

    anh_ky = RLImage(buf_anh_ky)
    ti_le = min(1.0, (5.5 * cm) / anh_ky.imageWidth)
    anh_ky.drawWidth = anh_ky.imageWidth * ti_le
    anh_ky.drawHeight = anh_ky.imageHeight * ti_le

    # QUAN TRỌNG: Image.hAlign KHÔNG căn đúng mép phải thật của cột khi ảnh
    # nằm trong 1 list nhiều phần tử lồng bên trong ô của Table (đã đo trực
    # tiếp trên PDF thật bằng PyMuPDF — lệch trái cố định dù chữ ký gì đi
    # nữa, không liên quan gì tới bước cắt ảnh ở trên). Sửa bằng cách bọc
    # ảnh vào 1 bảng con riêng, dùng ALIGN cấp ô (đáng tin cậy hơn hẳn
    # Image.hAlign trong trường hợp lồng nhau này) để căn đúng mép phải
    # thật của cột "o_ky_ten" bên dưới.
    rong_cot_ky = rong_trang * 0.62 - 14  # trừ đúng LEFTPADDING đã đặt cho cột này
    bang_anh_ky = Table([[anh_ky]], colWidths=[rong_cot_ky])
    bang_anh_ky.setStyle(TableStyle([
        ("ALIGN", (0, 0), (0, 0), "RIGHT"),
        ("VALIGN", (0, 0), (0, 0), "TOP"),
        ("LEFTPADDING", (0, 0), (0, 0), 0), ("RIGHTPADDING", (0, 0), (0, 0), 0),
        ("TOPPADDING", (0, 0), (0, 0), 0), ("BOTTOMPADDING", (0, 0), (0, 0), 0),
    ]))

    o_xac_nhan = [
        Spacer(1, 8),
        Paragraph("✓ HỆ THỐNG TỰ ĐỘNG PHÊ DUYỆT", kieu_xn_tieu_de),
        Spacer(1, 5),
        Paragraph("Đơn được ghi nhận và phê duyệt tự động ngay sau khi người làm đơn ký điện tử.", kieu_xn_nd),
        Paragraph(f"Lúc {bay_gio:%H:%M} ngày {bay_gio:%d/%m/%Y}", kieu_xn_tg),
    ]
    o_ky_ten = [
        Paragraph(f"Tp. Hồ Chí Minh, ngày {bay_gio:%d} tháng {bay_gio:%m} năm {bay_gio:%Y}", kieu_phai),
        Paragraph("NGƯỜI LÀM ĐƠN", kieu_phai_dam),
        Paragraph("(Đã ký điện tử)", kieu_phai_nho),
        Spacer(1, 6),
        bang_anh_ky,
        Paragraph(nguoi_dung.ho_ten, kieu_phai_dam),
    ]
    bang_ky = Table([[o_xac_nhan, o_ky_ten]], colWidths=[rong_trang * 0.38, rong_trang * 0.62])
    bang_ky.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOX", (0, 0), (0, 0), 0.75, XANH),
        ("BACKGROUND", (0, 0), (0, 0), XANH_NHAT),
        ("TOPPADDING", (0, 0), (0, 0), 4), ("BOTTOMPADDING", (0, 0), (0, 0), 10),
        ("LEFTPADDING", (0, 0), (0, 0), 10), ("RIGHTPADDING", (0, 0), (0, 0), 10),
        ("LEFTPADDING", (1, 0), (1, 0), 14), ("RIGHTPADDING", (1, 0), (1, 0), 0),
        ("TOPPADDING", (1, 0), (1, 0), 0), ("BOTTOMPADDING", (1, 0), (1, 0), 0),
    ]))
    noi_dung.append(bang_ky)

    doc.build(noi_dung)
    return buf.getvalue()


def luu_pdf_don_xin_nghi(pdf_bytes: bytes) -> str:
    """Lưu PDF đơn xin nghỉ vừa sinh vào ổ đĩa, trả về đường dẫn tương đối
    (giống quy ước luu_file — dùng chung thư mục 'xin-nghi' như ảnh cũ)."""
    tuong_doi, tuyet_doi = _duong_dan_moi("don-xin-nghi.pdf", "xin-nghi")
    with open(tuyet_doi, "wb") as f:
        f.write(pdf_bytes)
    return tuong_doi


# ---------------------------------------------------------------------------
# ĐỀ XUẤT (tạm ứng / công việc)
# ---------------------------------------------------------------------------

def tao_pdf_de_xuat(dx: "DeXuat") -> bytes:
    """Sinh (hoặc sinh LẠI) PDF Đề xuất — dùng chung 1 hàm cho cả 2 thời
    điểm: lúc mới nộp (chỉ có chữ ký người đề xuất, khung phải để "Chưa
    duyệt") và lúc duyệt xong (in đủ ý kiến + chữ ký người duyệt). Luôn đọc
    trạng thái/dữ liệu hiện tại trực tiếp từ `dx` (kể cả đọc lại 2 file ảnh
    chữ ký từ đĩa) để PDF không bao giờ lệch với DB."""
    from reportlab.lib.colors import HexColor
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Image as RLImage
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.platypus.flowables import HRFlowable

    from models import LoaiDeXuat, TrangThaiDeXuat, VaiTro

    _dang_ky_font_unicode()

    VANG_DAM = HexColor("#8A6A1E")
    XAM = HexColor("#75746E")
    XAM_VIEN = HexColor("#E8E6E1")
    DEN = HexColor("#1C1C1A")
    XANH = HexColor("#3F7D55")
    XANH_NHAT = HexColor("#EAF3EC")
    DO = HexColor("#B3402A")
    DO_NHAT = HexColor("#FBECE8")
    CAM = HexColor("#B3792A")
    CAM_NHAT = HexColor("#FBF2E8")

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        topMargin=1.4 * cm, bottomMargin=1.4 * cm, leftMargin=2.3 * cm, rightMargin=2.3 * cm,
    )
    rong_trang = A4[0] - 2.3 * cm - 2.3 * cm

    kieu_quoc_hieu = ParagraphStyle("quoc_hieu", fontName="DejaVu-Bold", fontSize=13, alignment=TA_CENTER, leading=16)
    kieu_tieu_ngu = ParagraphStyle("tieu_ngu", fontName="DejaVu", fontSize=11.5, alignment=TA_CENTER, leading=15)
    kieu_tieu_de = ParagraphStyle("tieu_de", fontName="DejaVu-Bold", fontSize=16, alignment=TA_CENTER,
                                  textColor=DEN, spaceBefore=8, spaceAfter=14)
    kieu_de_muc = ParagraphStyle("de_muc", fontName="DejaVu-Bold", fontSize=10.5, textColor=VANG_DAM,
                                 spaceBefore=12, spaceAfter=6)
    kieu_thuong = ParagraphStyle("thuong", fontName="DejaVu", fontSize=10.5, alignment=TA_JUSTIFY,
                                 leading=15, spaceAfter=6, textColor=DEN)
    kieu_kinh_gui_nhan = ParagraphStyle("kinh_gui_nhan", fontName="DejaVu-Bold", fontSize=11, textColor=DEN)
    kieu_kinh_gui_gt = ParagraphStyle("kinh_gui_gt", fontName="DejaVu", fontSize=11, textColor=DEN,
                                      leading=15, spaceAfter=2)
    kieu_nhan_tt = ParagraphStyle("nhan_tt", fontName="DejaVu-Bold", fontSize=10, textColor=XAM)
    kieu_gt_tt = ParagraphStyle("gt_tt", fontName="DejaVu", fontSize=11, textColor=DEN)
    kieu_phai = ParagraphStyle("phai", fontName="DejaVu", fontSize=10.5, alignment=TA_RIGHT, textColor=DEN)
    kieu_phai_dam = ParagraphStyle("phai_dam", fontName="DejaVu-Bold", fontSize=11, alignment=TA_RIGHT, textColor=DEN)
    kieu_phai_nho = ParagraphStyle("phai_nho", fontName="DejaVu", fontSize=9, alignment=TA_RIGHT, textColor=XAM)
    kieu_trai = ParagraphStyle("trai", fontName="DejaVu", fontSize=10.5, textColor=DEN)
    kieu_trai_dam = ParagraphStyle("trai_dam", fontName="DejaVu-Bold", fontSize=11, textColor=DEN)
    kieu_trai_nho = ParagraphStyle("trai_nho", fontName="DejaVu", fontSize=9, textColor=XAM)

    bay_gio = gio_vn_hien_tai()
    nv = dx.nguoi_de_xuat

    noi_dung_pdf = [
        Paragraph("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", kieu_quoc_hieu),
        Paragraph("Độc lập - Tự do - Hạnh phúc", kieu_tieu_ngu),
        HRFlowable(width="32%", thickness=1, color=DEN, hAlign="CENTER", spaceBefore=3, spaceAfter=6),
        Paragraph(f"PHIẾU ĐỀ XUẤT {dx.ten_loai.upper()}", kieu_tieu_de),
    ]

    cac_noi_nhan = ["Ban Giám đốc BRICON"]
    if nv.vai_tro == VaiTro.NHAN_VIEN and nv.bo_phan:
        cac_noi_nhan.append(f"Quản lý bộ phận {nv.bo_phan.ten}")
    bang_kinh_gui = Table(
        [[Paragraph("Kính gửi:", kieu_kinh_gui_nhan),
          [Paragraph(dong, kieu_kinh_gui_gt) for dong in cac_noi_nhan]]],
        colWidths=[2.6 * cm, rong_trang - 2.6 * cm],
    )
    bang_kinh_gui.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    noi_dung_pdf.append(bang_kinh_gui)

    # ------------------------------------------------ thông tin người đề xuất
    noi_dung_pdf.append(Paragraph("THÔNG TIN NGƯỜI ĐỀ XUẤT", kieu_de_muc))

    def _hang_tt(nhan, gt):
        return [Paragraph(nhan, kieu_nhan_tt), Paragraph(gt, kieu_gt_tt)]

    du_lieu_tt = [
        _hang_tt("Họ và tên", nv.ho_ten),
        _hang_tt("Mã nhân viên", nv.ma_dinh_danh),
        _hang_tt("Chức vụ", nv.chuc_vu.ten if nv.chuc_vu else "—"),
        _hang_tt("Bộ phận", nv.bo_phan.ten if nv.bo_phan else "—"),
        _hang_tt("Thời gian đề xuất", f"{dx.tao_luc:%H:%M} ngày {dx.tao_luc:%d/%m/%Y}"),
    ]
    bang_tt = Table(du_lieu_tt, colWidths=[rong_trang * 0.28, rong_trang * 0.72])
    bang_tt.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LINEBELOW", (0, 0), (-1, -2), 0.5, XAM_VIEN),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    noi_dung_pdf.append(bang_tt)

    # ------------------------------------------------ nội dung đề xuất
    noi_dung_pdf.append(Paragraph("NỘI DUNG ĐỀ XUẤT", kieu_de_muc))
    noi_dung_pdf.append(Paragraph(_pdf_txt(dx.noi_dung), kieu_thuong))
    if dx.chi_phi_du_kien is not None:
        noi_dung_pdf.append(Paragraph(
            f"<b>Chi phí dự kiến:</b> {int(dx.chi_phi_du_kien):,} đ".replace(",", "."), kieu_thuong))
    noi_dung_pdf.append(Spacer(1, 4))

    # ------------------------------------------------ ý kiến phê duyệt
    noi_dung_pdf.append(Paragraph("Ý KIẾN PHÊ DUYỆT", kieu_de_muc))
    if dx.trang_thai == TrangThaiDeXuat.CHO_DUYET:
        o_mau, o_chu = CAM_NHAT, CAM
        dong_trang_thai = "⏳ ĐANG CHỜ DUYỆT"
        dong_noi_dung = "Đề xuất đang chờ người có thẩm quyền xem xét, chưa có ý kiến."
    elif dx.trang_thai == TrangThaiDeXuat.DA_DUYET:
        o_mau, o_chu = XANH_NHAT, XANH
        dong_trang_thai = "✓ ĐÃ DUYỆT"
        dong_noi_dung = dx.y_kien_duyet or "Đồng ý."
    else:
        o_mau, o_chu = DO_NHAT, DO
        dong_trang_thai = "✗ TỪ CHỐI"
        dong_noi_dung = dx.y_kien_duyet or "Không đồng ý."
    kieu_tt_tieu_de = ParagraphStyle("tt_tieu_de", fontName="DejaVu-Bold", fontSize=10, textColor=o_chu)
    kieu_tt_nd = ParagraphStyle("tt_nd", fontName="DejaVu", fontSize=10, textColor=DEN, leading=14)
    o_y_kien = Table([[
        [Paragraph(dong_trang_thai, kieu_tt_tieu_de), Spacer(1, 4), Paragraph(_pdf_txt(dong_noi_dung), kieu_tt_nd)]
    ]], colWidths=[rong_trang])
    o_y_kien.setStyle(TableStyle([
        ("BOX", (0, 0), (0, 0), 0.75, o_chu),
        ("BACKGROUND", (0, 0), (0, 0), o_mau),
        ("TOPPADDING", (0, 0), (0, 0), 8), ("BOTTOMPADDING", (0, 0), (0, 0), 8),
        ("LEFTPADDING", (0, 0), (0, 0), 10), ("RIGHTPADDING", (0, 0), (0, 0), 10),
    ]))
    noi_dung_pdf.append(o_y_kien)
    noi_dung_pdf.append(Spacer(1, 10))

    # ------------------------------------------------ khung ký tên 2 bên
    def _o_anh_ky(duong_dan_tuong_doi: str | None, can_phai: bool = False):
        if not duong_dan_tuong_doi:
            return Paragraph("(chưa ký)", kieu_phai_nho if can_phai else kieu_trai_nho)
        duong_dan_tuyet_doi = os.path.join(current_app.config["UPLOAD_ROOT"], *duong_dan_tuong_doi.split("/"))
        with open(duong_dan_tuyet_doi, "rb") as f:
            anh_ky = RLImage(BytesIO(f.read()))
        ti_le = min(1.0, (5.2 * cm) / anh_ky.imageWidth)
        anh_ky.drawWidth = anh_ky.imageWidth * ti_le
        anh_ky.drawHeight = anh_ky.imageHeight * ti_le
        if not can_phai:
            return anh_ky
        # Cột "NGƯỜI DUYỆT" căn phải — Image.hAlign không căn đúng mép phải
        # thật khi ảnh nằm lồng trong ô Table (y hệt lỗi đã gặp và đã sửa ở
        # tao_pdf_don_xin_nghi), nên phải bọc vào 1 bảng con dùng ALIGN cấp
        # ô mới căn đúng, không lệch trái như trước.
        bang_anh_ky = Table([[anh_ky]], colWidths=[rong_trang * 0.5])
        bang_anh_ky.setStyle(TableStyle([
            ("ALIGN", (0, 0), (0, 0), "RIGHT"),
            ("VALIGN", (0, 0), (0, 0), "TOP"),
            ("LEFTPADDING", (0, 0), (0, 0), 0), ("RIGHTPADDING", (0, 0), (0, 0), 0),
            ("TOPPADDING", (0, 0), (0, 0), 0), ("BOTTOMPADDING", (0, 0), (0, 0), 0),
        ]))
        return bang_anh_ky

    if dx.duyet_luc:
        dong_ngay_duyet = f"TP.HCM, ngày {dx.duyet_luc:%d} tháng {dx.duyet_luc:%m} năm {dx.duyet_luc:%Y}"
    else:
        dong_ngay_duyet = "TP.HCM, ngày ..... tháng ..... năm ........."
    noi_dung_pdf.append(Paragraph(dong_ngay_duyet, kieu_phai))
    noi_dung_pdf.append(Spacer(1, 4))

    o_de_xuat = [
        Paragraph("NGƯỜI ĐỀ XUẤT", kieu_trai_dam),
        Paragraph("(ký, ghi rõ họ tên)", kieu_trai_nho),
        Spacer(1, 6),
        _o_anh_ky(dx.duong_dan_chu_ky_de_xuat),
        Paragraph(nv.ho_ten, kieu_trai_dam),
    ]
    o_duyet = [
        Paragraph("NGƯỜI DUYỆT", kieu_phai_dam),
        Paragraph("(ký, ghi rõ họ tên)", kieu_phai_nho),
        Spacer(1, 6),
        _o_anh_ky(dx.duong_dan_chu_ky_duyet, can_phai=True) if dx.duong_dan_chu_ky_duyet or not dx.duyet_luc
        else Paragraph("(duyệt trong nhóm Quản lý trên Zalo)", kieu_phai_nho),
        Paragraph(dx.nguoi_duyet.ho_ten if dx.nguoi_duyet else "..........................", kieu_phai_dam),
    ]
    bang_ky = Table([[o_de_xuat, o_duyet]], colWidths=[rong_trang * 0.5, rong_trang * 0.5])
    bang_ky.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    noi_dung_pdf.append(bang_ky)

    doc.build(noi_dung_pdf)
    return buf.getvalue()


def luu_pdf_de_xuat(pdf_bytes: bytes) -> str:
    """Lưu PDF Đề xuất (mới nộp hoặc sinh lại sau khi duyệt) — luôn tạo 1
    file MỚI mỗi lần gọi (không ghi đè), để bản cũ vẫn còn nếu cần đối
    chiếu; con trỏ DeXuat.duong_dan_pdf trỏ vào bản mới nhất."""
    tuong_doi, tuyet_doi = _duong_dan_moi("de-xuat.pdf", "de-xuat")
    with open(tuyet_doi, "wb") as f:
        f.write(pdf_bytes)
    return tuong_doi


def _dong_dinh_kem(dinh_kem: list) -> str:
    """Dòng tóm tắt số ảnh/tệp đính kèm để chèn vào tin nhắn Zalo, VD
    "Đính kèm: 2 ảnh, 1 tệp khác" — rỗng nếu không có đính kèm nào."""
    from models import LoaiDinhKem
    so_anh = sum(1 for d in dinh_kem if d.loai == LoaiDinhKem.ANH)
    so_khac = len(dinh_kem) - so_anh
    phan = []
    if so_anh:
        phan.append(f"{so_anh} ảnh")
    if so_khac:
        phan.append(f"{so_khac} tệp khác")
    return f"Đính kèm: {', '.join(phan)}\n" if phan else ""


def bao_de_xuat_moi(dx: "DeXuat"):
    """Báo vào nhóm QL khi có đề xuất mới nộp — để Sếp/Quản lý bộ phận
    biết mà vào duyệt, không cần tự kiểm tra danh sách."""
    from models import LoaiDinhKem
    tien = f"\nChi phí dự kiến: {int(dx.chi_phi_du_kien):,} đ".replace(",", ".") if dx.chi_phi_du_kien is not None else ""
    nd = (
        f"📝 Đề xuất {dx.ten_loai.lower()} mới\n\n"
        f"{dx.nguoi_de_xuat.ho_ten} ({dx.nguoi_de_xuat.ma_dinh_danh})\n"
        f"{dx.noi_dung}{tien}\n"
        f"{_dong_dinh_kem(dx.dinh_kem_de_xuat)}\n"
        f"Xem & duyệt:\n{current_app.config['BASE_URL']}/de-xuat/{dx.id}"
    )
    gui_nhom_ql(nd)

    # Gửi kèm luôn ẢNH THẬT (sendPhoto) ngay sau tin nhắn chính, giống
    # bao_giao_viec — chỉ ảnh mới gửi được kiểu này (Zalo Bot API ở đây
    # chưa hỗ trợ gửi file/PDF), tệp khác vẫn phải bấm link vào xem. Giới
    # hạn 5 ảnh để tránh dội quá nhiều tin liên tiếp.
    base = current_app.config["BASE_URL"]
    anh = [d for d in dx.dinh_kem_de_xuat if d.loai == LoaiDinhKem.ANH]
    for a in anh[:5]:
        gui_anh_nhom_ql(link_anh_zalo(a.duong_dan))


def bao_duyet_de_xuat(dx: "DeXuat"):
    """Báo cho người đề xuất biết kết quả duyệt (đồng ý/từ chối + ý kiến)."""
    from models import LoaiDinhKem, TrangThaiDeXuat
    if dx.trang_thai == TrangThaiDeXuat.DA_DUYET:
        nd = f"✅ Đề xuất {dx.ten_loai.lower()} của bạn đã được duyệt"
    else:
        nd = f"🚫 Đề xuất {dx.ten_loai.lower()} của bạn KHÔNG được duyệt"
    nd += (
        f"\n\n{dx.noi_dung}\n"
        f"Người duyệt: {dx.nguoi_duyet.ho_ten}\n"
        f"Ý kiến: {dx.y_kien_duyet or '—'}\n"
        f"{_dong_dinh_kem(dx.dinh_kem_duyet)}\n"
        f"Xem đề xuất:\n{current_app.config['BASE_URL']}/de-xuat/{dx.id}"
    )
    gui_cho_nhan_vien(dx.nguoi_de_xuat, nd)

    base = current_app.config["BASE_URL"]
    anh = [d for d in dx.dinh_kem_duyet if d.loai == LoaiDinhKem.ANH]
    for a in anh[:5]:
        gui_anh_cho_nhan_vien(dx.nguoi_de_xuat, link_anh_zalo(a.duong_dan))


def bao_goi_hang(gh: "GoiHang"):
    """Báo vào nhóm được cấu hình (kenh_dong_goi, mặc định nhóm QL) mỗi khi có 1 lần đóng gói mới — giữ thói quen xem
    ảnh ngay trong nhóm như trước, nhưng giờ có sẵn mã vận đơn + tên người
    gói trong tin nhắn, nên nhóm có thể Ctrl+F/tìm ngay trong Zalo mà
    không cần vào web; web (/dong-goi) vẫn là nơi tra cứu chính xác vì
    tìm được theo mã, không phụ thuộc lướt lại chat.

    1 lần gói giờ có thể nhiều ảnh — gửi 1 tin nhắn text tóm tắt (giống
    bao_de_xuat_moi) rồi gửi kèm từng ảnh thật (sendPhoto), giới hạn 5
    ảnh để tránh dội quá nhiều tin liên tiếp."""
    so_anh = len(gh.anh)
    nd = (
        f"📦 Đóng gói: {gh.ma_van_don}\n"
        f"Người gói: {gh.nguoi_goi.ho_ten} ({gh.nguoi_goi.ma_dinh_danh})\n"
        f"Ảnh: {so_anh}\n"
        f"{gh.tao_luc.strftime('%H:%M %d/%m/%Y')}"
    )
    # Kèm link xem ảnh ngay trong tin (mở được không cần đăng nhập) — vẫn xem
    # được hàng khi Zalo không hiện ảnh gửi kèm (VD tên miền mới bị Zalo chặn
    # hiện ảnh trong thời gian đầu).
    if gh.anh:
        nd += "\n\nXem ảnh:\n" + "\n".join(link_anh_zalo(a.duong_dan) for a in gh.anh[:5])
    chat_id, token = kenh_dong_goi()
    gui_zalo(chat_id, nd, token_ghi_de=token)
    for a in gh.anh[:5]:
        gui_zalo_anh(chat_id, link_anh_zalo(a.duong_dan), token_ghi_de=token)


def kenh_dong_goi() -> tuple[str, str]:
    """(chat_id, bot token) nhận thông báo đóng gói — Admin chọn ở Hệ thống
    → Bot Zalo → "Thông báo đóng gói" (VD nhóm kho riêng + bot đang có mặt
    trong nhóm đó). Bỏ trống thì dùng nhóm QL + bot QL như trước."""
    from models import BotZalo
    chat_id = (lay_cai_dat("dong_goi_group_id") or "").strip() or current_app.config["ZALO_GROUP_QL"]
    token = ""
    bot_id = lay_cai_dat("dong_goi_bot_id")
    if bot_id and bot_id.isdigit():
        bot = db.session.get(BotZalo, int(bot_id))
        if bot and bot.dang_hoat_dong:
            token = bot.token
    if not token:
        token = current_app.config["ZALO_BOT_TOKEN_QL"] or current_app.config["ZALO_DEFAULT_BOT_TOKEN"]
    return chat_id, token


def kenh_cong_no() -> tuple[str, str]:
    """(chat_id, bot token) nhận thông báo Thanh toán công nợ — Admin chọn ở
    Hệ thống → Bot Zalo → "Thông báo thanh toán công nợ". Chưa nhập nhóm thì
    trả chat_id rỗng = KHÔNG gửi (khác đóng gói: không tự đẩy vào nhóm QL,
    vì ảnh chuyển tiền là chứng từ tiền bạc)."""
    from models import BotZalo
    chat_id = (lay_cai_dat("cong_no_group_id") or "").strip()
    token = ""
    bot_id = lay_cai_dat("cong_no_bot_id")
    if bot_id and bot_id.isdigit():
        bot = db.session.get(BotZalo, int(bot_id))
        if bot and bot.dang_hoat_dong:
            token = bot.token
    if not token:
        token = current_app.config["ZALO_BOT_TOKEN_QL"] or current_app.config["ZALO_DEFAULT_BOT_TOKEN"]
    return chat_id, token


def bao_cong_no_moi(cn: "ThanhToanCongNo") -> bool:
    """Báo vào nhóm đã chọn mỗi khi có phiếu thanh toán công nợ mới: 1 tin
    tóm tắt + ảnh lệnh chuyển tiền (tối đa 5 ảnh). Chưa cấu hình nhóm thì
    bỏ qua. Không bao giờ raise — lỗi Zalo không làm hỏng việc lưu phiếu."""
    chat_id, token = kenh_cong_no()
    if not chat_id:
        return False
    base = current_app.config["BASE_URL"]
    nd = (
        f"💳 THANH TOÁN CÔNG NỢ\n"
        f"Khách hàng: {cn.ten_kh}\n"
        f"Mã đơn: {cn.ma_don}\n"
        f"Ghi chú: {cn.ghi_chu}\n"
        f"Người khai báo: {cn.nguoi_tao.ho_ten} ({cn.nguoi_tao.ma_dinh_danh})\n"
        f"{cn.tao_luc.strftime('%H:%M %d/%m/%Y')} · {len(cn.anh)} ảnh\n"
        f"Xem: {base}/cong-no/{cn.id}"
    )
    ok = gui_zalo(chat_id, nd, token_ghi_de=token)
    for a in cn.anh[:5]:
        gui_zalo_anh(chat_id, link_anh_zalo(a.duong_dan), token_ghi_de=token)
    return ok


def lay_cac_chat_gan_day(token: str) -> tuple[list[dict], str | None, str]:
    """Gọi getUpdates để tìm các nhóm/chat bot vừa nhận được tin nhắn — dùng
    để dò chat_id của 1 nhóm mới thêm bot vào.

    Trả về (danh sách chat đã nhận diện được, thông báo lỗi nếu có, JSON thô
    để đối chiếu tay nếu cách đọc tự động ở đây thiếu do khác định dạng).
    """
    url = f"{current_app.config['ZALO_API_BASE']}{token}/getUpdates"
    try:
        r = requests.get(url, timeout=10)
        tho = r.text
        du_lieu = r.json()
    except Exception as e:  # noqa: BLE001
        return [], f"Không gọi được API: {type(e).__name__}: {e}", ""

    if du_lieu.get("ok") is False:
        return [], du_lieu.get("description") or "Zalo báo lỗi nhưng không rõ nguyên nhân.", tho

    ds = du_lieu.get("result")
    if ds is None:
        ds = du_lieu.get("updates") or []
    if isinstance(ds, dict):
        ds = [ds]  # Zalo trả 1 object đơn (không phải mảng) khi chỉ có 1 cập nhật
    if not isinstance(ds, list):
        return [], "Zalo trả về dữ liệu không đúng định dạng mong đợi — xem JSON thô bên dưới.", tho

    thay: dict = {}
    for cap_nhat in ds:
        tin = cap_nhat.get("message") or {}
        chat = tin.get("chat") or {}
        nguoi_gui = tin.get("from") or {}
        chat_id = chat.get("id")
        if not chat_id:
            continue
        thay[chat_id] = {
            "chat_id": chat_id,
            "loai": chat.get("chat_type") or chat.get("type") or "—",
            "ten": (chat.get("title") or chat.get("name")
                   or f"(Zalo không trả tên nhóm — tin gần nhất từ {nguoi_gui.get('display_name', '?')})"),
        }
    return list(thay.values()), None, tho


# ---------------------------------------------------------------------------
# WEBHOOK ZALO — thay thế n8n cho các lệnh chat trực tiếp trong nhóm
# ---------------------------------------------------------------------------

def dat_webhook(bot: "BotZalo") -> tuple[bool, str]:
    """Đăng ký webhook với Zalo cho 1 bot — Zalo sẽ tự POST tin nhắn mới về
    /webhook/zalo/<bot_id> thay vì phải gọi getUpdates để hỏi."""
    base = current_app.config["BASE_URL"]
    if not base.startswith("https://"):
        return False, ("BASE_URL hiện không phải https — Zalo sẽ từ chối webhook. "
                       "Cần deploy với domain thật + SSL trước khi đặt webhook.")

    url_webhook = f"{base}/webhook/zalo/{bot.id}"
    api_url = f"{current_app.config['ZALO_API_BASE']}{bot.token}/setWebhook"
    try:
        r = requests.post(api_url, json={
            "url": url_webhook,
            "secret_token": bot.webhook_secret,
        }, timeout=10)
        return r.ok, r.text
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def xoa_webhook(bot: "BotZalo") -> tuple[bool, str]:
    api_url = f"{current_app.config['ZALO_API_BASE']}{bot.token}/deleteWebhook"
    try:
        r = requests.post(api_url, timeout=10)
        return r.ok, r.text
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def xu_ly_webhook_zalo(bot: "BotZalo", du_lieu: dict):
    """Xử lý 1 sự kiện webhook Zalo gửi tới.
    - "/id": trả zalo_group_id + zalo_user_id (dò nhóm khi thiết lập).
    - Tag bot + có chữ "giao việc": trả link trang Giao việc mới.
    - Tag bot + có chữ "kpi": trả link trang KPI.
    - Tag bot + có chữ "xem việc": trả danh sách việc hạn hôm nay + việc bị
      0 sao hôm nay của chính người nhắn (theo zalo_group_id).
    - Tag bot + có chữ "đề xuất tạm ứng"/"đề xuất công việc": trả link
      trang nộp đúng loại đề xuất đó; chỉ "đề xuất" (không rõ loại) thì
      trả link trang danh sách đề xuất chung.
    - Tag bot, còn lại: trả link trang chủ hệ thống.

    Zalo không công bố rõ trường "đã tag bot" trong webhook, nên nhận diện
    bằng nội dung tin nhắn: có tên bot hoặc dấu "@" thì coi là đã tag —
    tránh trả lời tràn lan mọi tin nhắn thường trong nhóm. Muốn thêm lệnh
    khác thì thêm nhánh if bên dưới, cùng một nơi.
    """
    tin = du_lieu.get("message") or {}
    chat = tin.get("chat") or {}
    nguoi_gui = tin.get("from") or {}
    text = (tin.get("text") or "").strip()

    chat_id = chat.get("id")
    if not chat_id or not text:
        return

    text_thuong = text.lower()

    if text_thuong.startswith("/id"):
        nd = (
            f"🆔 Thông tin nhóm/chat này\n\n"
            f"zalo_group_id: {chat_id}\n"
            f"zalo_user_id: {nguoi_gui.get('id', '—')}"
        )
        gui_zalo(chat_id, nd, token_ghi_de=bot.token)
        return

    da_tag = "@" in text or (bot.ten and bot.ten.lower() in text_thuong)
    if not da_tag:
        return

    base = current_app.config["BASE_URL"]
    if "giao việc" in text_thuong or "giao viec" in text_thuong:
        nd = f"📌 Vào đây để giao việc mới:\n{base}/viec/moi"
    elif "kpi" in text_thuong:
        nd = f"📊 Vào đây để xem KPI:\n{base}/kpi"
    elif "xem việc" in text_thuong or "xem viec" in text_thuong:
        nd = _tra_loi_viec_hom_nay(str(chat_id))
    elif "đề xuất tạm ứng" in text_thuong or "de xuat tam ung" in text_thuong:
        nd = f"💰 Vào đây để gửi đề xuất tạm ứng:\n{base}/de-xuat/moi/tam_ung"
    elif "đề xuất công việc" in text_thuong or "de xuat cong viec" in text_thuong:
        nd = f"🛠 Vào đây để gửi đề xuất công việc:\n{base}/de-xuat/moi/cong_viec"
    elif "đề xuất" in text_thuong or "de xuat" in text_thuong:
        nd = f"📝 Vào đây để gửi đề xuất:\n{base}/de-xuat"
    else:
        nd = f"👋 Vào hệ thống BRICON WORK tại đây:\n{base}/"
    gui_zalo(chat_id, nd, token_ghi_de=bot.token)


def _tra_loi_viec_hom_nay(chat_id: str) -> str:
    """Soạn tin trả lời khi tag bot gõ "xem việc" — dùng đúng điều kiện lọc
    với Dashboard/Trợ lý AI (dieu_kien_viec_trong_ngay) để không lệch số
    liệu giữa web và Zalo. Việc 0 sao tách hẳn thành đoạn riêng, có dòng
    trống ngăn cách, mỗi việc 1 dòng bắt đầu bằng "- "."""
    ds_nv = nguoi_cung_nhom(chat_id)
    if not ds_nv:
        return "Không tìm thấy tài khoản nào gắn với nhóm Zalo này."
    if len(ds_nv) > 1:
        # Nhóm dùng chung nhiều nhân viên -> trả việc của từng người
        return "\n\n".join(f"👤 {n.ho_ten}\n{_viec_hom_nay_cua(n)}" for n in ds_nv)
    return _viec_hom_nay_cua(ds_nv[0])


def _viec_hom_nay_cua(nv: NguoiDung) -> str:
    if nv.la_admin_sep:
        return "Vai trò này không được giao việc trực tiếp nên không có việc hạn hôm nay."

    hom_nay = ngay_vn_hien_tai()
    viec_hom_nay = (
        CongViec.query.filter(
            CongViec.nguoi_nhan_id == nv.id,
            CongViec.trang_thai.in_(TrangThai.CHUA_XONG),
            dieu_kien_viec_trong_ngay(hom_nay),
        )
        .order_by(CongViec.han)
        .all()
    )

    dau_ngay = datetime.combine(hom_nay, datetime.min.time())
    cuoi_ngay = datetime.combine(hom_nay, datetime.max.time())
    viec_0_sao = (
        CongViec.query.filter(
            CongViec.nguoi_nhan_id == nv.id,
            CongViec.so_sao_cuoi == 0,
            CongViec.hoan_thanh_luc >= dau_ngay,
            CongViec.hoan_thanh_luc <= cuoi_ngay,
        )
        .order_by(CongViec.hoan_thanh_luc.desc())
        .all()
    )

    dong = [f"📋 Việc hạn hôm nay ({hom_nay:%d/%m/%Y})"]
    if viec_hom_nay:
        for v in viec_hom_nay:
            gio = v.han.strftime("%H:%M") if v.han else "—"
            dong.append(f"- [{v.ma}] {v.tieu_de} (hạn {gio})\n  {v.link}")
    else:
        dong.append("- Không có việc nào tới hạn hôm nay.")

    if viec_0_sao:
        dong.append("")
        dong.append("🔴 Việc bị 0 sao hôm nay")
        for v in viec_0_sao:
            dong.append(f"- [{v.ma}] {v.tieu_de}\n  {v.link}")

    return "\n".join(dong)


# ---- Nội dung tin nhắn ------------------------------------------------------

def _han_str(viec: CongViec) -> str:
    return viec.han.strftime("%H:%M %d/%m/%Y") if viec.han else "không đặt hạn"


_DO_DAI_MO_TA_TOI_DA_ZALO = 500  # Zalo giới hạn độ dài tin — cắt bớt mô tả quá dài, đủ đọc lướt


def bao_giao_viec(viec: CongViec, so_cho: int = 0):
    """so_cho: số việc còn chờ tới lượt, để nhân viên biết còn bao nhiêu."""
    mo_ta = (viec.mo_ta or "").strip()
    dong_mo_ta = ""
    if mo_ta:
        rut_gon = mo_ta if len(mo_ta) <= _DO_DAI_MO_TA_TOI_DA_ZALO else mo_ta[:_DO_DAI_MO_TA_TOI_DA_ZALO] + "…"
        dong_mo_ta = f"\nYêu cầu chi tiết: {rut_gon}\n"
    nd = (
        f"📌 Bạn có 1 công việc mới: {viec.ten_uu_tien}\n\n"
        f"[{viec.ma}] {viec.tieu_de}\n"
        f"Người giao: {viec.nguoi_giao.ho_ten}\n"
        f"Hạn: {_han_str(viec)}\n"
        f"{dong_mo_ta}\n"
        f"Bấm vào xem chi tiết và gửi đối chứng:\n{viec.link}"
    )
    if so_cho:
        nd += f"\n\n⏭ Còn {so_cho} việc chờ tới lượt. Nộp xong việc này là bot giao việc tiếp theo."
    gui_cho_nhan_vien(viec.nguoi_nhan, nd, viec)

    # Gửi kèm luôn ẢNH THẬT qua Zalo (sendPhoto) ngay sau tin nhắn chính,
    # thay vì chỉ nhắc "xem trong link" — giới hạn 5 ảnh/lần giao để tránh
    # dội quá nhiều tin nhắn liên tiếp nếu ai đó lỡ đính kèm rất nhiều ảnh.
    base = current_app.config["BASE_URL"]
    for a in viec.anh_yeu_cau[:5]:
        gui_anh_cho_nhan_vien(viec.nguoi_nhan, link_anh_zalo(a.duong_dan), cong_viec=viec)


def bao_giao_viec_hang_ngay(nguoi_nhan: NguoiDung, tieu_de: str, ngay_dau, ngay_cuoi,
                             gio_han: str, so_luong: int):
    """Báo gộp 1 tin duy nhất khi giao 1 loạt việc Hằng ngày cho 1 nhân viên,
    thay vì báo riêng từng ngày (mỗi ngày là 1 công việc riêng trong hệ thống,
    nhưng chỉ cần 1 tin Zalo tóm tắt)."""
    if ngay_dau == ngay_cuoi:
        thoi_gian = f"Vào ngày {ngay_dau:%d/%m/%Y}, hạn lúc {gio_han}"
    else:
        thoi_gian = f"Từ ngày {ngay_dau:%d/%m/%Y} tới ngày {ngay_cuoi:%d/%m/%Y}, hạn lúc {gio_han} mỗi ngày"
    nd = (
        f"📅 Bạn có việc hằng ngày mới: {tieu_de}\n\n"
        f"{thoi_gian}.\n"
        f"Tổng cộng {so_luong} công việc đã được tạo.\n\n"
        f"Xem danh sách công việc:\n{current_app.config['BASE_URL']}/viec"
    )
    gui_cho_nhan_vien(nguoi_nhan, nd)


def bao_doi_uu_tien(viec: CongViec, uu_tien_cu_ten: str, nguoi_doi: NguoiDung):
    """Báo cho nhân viên khi Sếp/Admin kéo thả đổi mức độ công việc trên
    trang Công việc."""
    nd = (
        f"🔄 Mức độ công việc đã được đổi\n\n"
        f"[{viec.ma}] {viec.tieu_de}\n"
        f"Từ: {uu_tien_cu_ten} → Sang: {viec.ten_uu_tien}\n"
        f"Người đổi: {nguoi_doi.ho_ten}\n\n"
        f"Xem chi tiết:\n{viec.link}"
    )
    gui_cho_nhan_vien(viec.nguoi_nhan, nd, viec)


def bao_dat_lai_han(viec: CongViec, han_cu, nguoi_doi: NguoiDung):
    """Báo cho nhân viên khi Sếp/Admin đặt lại (hoặc đặt lần đầu) hạn hoàn
    thành cho 1 công việc."""
    han_cu_hien = han_cu.strftime("%H:%M %d/%m/%Y") if han_cu else "(chưa đặt hạn)"
    han_moi_hien = viec.han.strftime("%H:%M %d/%m/%Y") if viec.han else "(đã bỏ hạn)"
    nd = (
        f"📅 Hạn hoàn thành đã được cập nhật\n\n"
        f"[{viec.ma}] {viec.tieu_de}\n"
        f"Từ: {han_cu_hien} → Sang: {han_moi_hien}\n"
        f"Người đổi: {nguoi_doi.ho_ten}\n\n"
        f"Xem chi tiết:\n{viec.link}"
    )
    gui_cho_nhan_vien(viec.nguoi_nhan, nd, viec)


# ---------------------------------------------------------------------------
# BÁO CÁO ZALO THEO LỊCH TRONG NGÀY (chạy bằng cron, xem app.py)
# ---------------------------------------------------------------------------

def dieu_kien_viec_trong_ngay(ngay: date):
    """Điều kiện lọc SQLAlchemy dùng chung cho Dashboard + Trợ lý AI: việc
    có hạn rơi đúng 'ngay' (như trước giờ), HOẶC có đặt "ngày bắt đầu" và
    'ngay' nằm trong khoảng [ngay_bat_dau, ngày của han] — để việc có
    khoảng thời gian dài (VD chờ duyệt nhiều ngày) hiện xuyên suốt trong
    "Việc hằng ngày", không chỉ đúng ngày hạn cuối cùng."""
    dau_ngay = datetime.combine(ngay, datetime.min.time())
    cuoi_ngay = datetime.combine(ngay, datetime.max.time())
    return db.or_(
        db.and_(
            CongViec.ngay_bat_dau.is_(None),
            CongViec.han >= dau_ngay,
            CongViec.han <= cuoi_ngay,
        ),
        db.and_(
            CongViec.ngay_bat_dau.isnot(None),
            CongViec.ngay_bat_dau <= ngay,
            CongViec.han >= dau_ngay,
        ),
    )


def _nhan_vien_khong_phai_admin_sep() -> list[NguoiDung]:
    return NguoiDung.query.filter_by(dang_hoat_dong=True).filter(
        NguoiDung.vai_tro.notin_((VaiTro.ADMIN, VaiTro.SEP))
    ).all()


def nhac_viec_sap_qua_han(phut_truoc: int = 30) -> int:
    """Nhắc việc sắp tới hạn (mặc định trong vòng 30 phút tới), CHỈ gửi cho
    đúng nhân viên đang nhận việc đó — không báo nhóm QL. Nên chạy bằng
    cron thường xuyên (VD mỗi 5 phút) để bắt kịp mốc giờ; dùng cột
    da_nhac_sap_qua_han để mỗi việc chỉ nhắc đúng 1 lần, không bị nhắc lặp
    lại liên tục trong suốt khung 30 phút đó. Chỉ nhắc việc CHƯA nộp gì
    (mới/đang làm/phải làm lại) — việc đang chờ duyệt thì đã ngoài tầm tay
    nhân viên, không cần nhắc."""
    bay_gio = gio_vn_hien_tai()
    if la_ngay_nghi(bay_gio.date()):
        return 0
    moc_xa = bay_gio + timedelta(minutes=phut_truoc)
    viecs = CongViec.query.filter(
        CongViec.trang_thai.in_(TrangThai.CHUA_XONG),
        CongViec.han.isnot(None),
        CongViec.han > bay_gio,
        CongViec.han <= moc_xa,
        CongViec.da_nhac_sap_qua_han.is_(False),
    ).all()
    for v in viecs:
        nd = (
            f"⏳ Việc sắp tới hạn (còn dưới {phut_truoc} phút)\n\n"
            f"[{v.ma}] {v.tieu_de}\n"
            f"Hạn: {v.han:%H:%M %d/%m/%Y}\n\n"
            f"Xem chi tiết và gửi đối chứng ngay:\n{v.link}"
        )
        gui_cho_nhan_vien(v.nguoi_nhan, nd, v)
        v.da_nhac_sap_qua_han = True
    return len(viecs)


def nhac_cham_cong_sang() -> int:
    """7h45: gửi link chấm công cho từng nhân viên/quản lý (trừ Sếp/Admin —
    2 role này không tự chấm công). Trả về số người đã gửi."""
    if la_hom_nay_nghi() or cong_ty_nghi_buoi(ngay_vn_hien_tai(), BuoiNghi.SANG):
        return 0
    base = current_app.config["BASE_URL"]
    nd = f"⏰ Nhớ chấm công vào nhé!\n\n{base}/cham-cong"
    ds = _nhan_vien_khong_phai_admin_sep()
    gui_chung_nhan_vien(ds, nd, ghi_ten=True)
    return len(ds)


def nhac_cham_cong_chieu() -> int:
    """17h32: nhắc chấm công RA — chỉ nhắc đúng người đã chấm công VÀO hôm
    nay nhưng CHƯA chấm ra (không làm phiền người đã ra rồi hoặc chưa từng
    chấm vào). Trả về số người đã gửi."""
    if la_hom_nay_nghi() or cong_ty_nghi_buoi(ngay_vn_hien_tai(), BuoiNghi.CHIEU):
        return 0
    base = current_app.config["BASE_URL"]
    hom_nay = ngay_vn_hien_tai()
    ds = (ChamCong.query.filter_by(ngay=hom_nay)
          .filter(ChamCong.gio_vao.isnot(None), ChamCong.gio_ra.is_(None))
          .all())
    nd = f"⏰ Nhớ chấm công ra trước khi về nhé!\n\n{base}/cham-cong"
    can_nhac = [cc.nguoi_dung for cc in ds if cc.nguoi_dung and cc.nguoi_dung.dang_hoat_dong
                and cc.nguoi_dung.vai_tro not in (VaiTro.ADMIN, VaiTro.SEP)]
    gui_chung_nhan_vien(can_nhac, nd, ghi_ten=True)
    return len(can_nhac)


def nhac_viec_hom_nay() -> int:
    """8h00: gửi link xem việc hôm nay cho từng nhân viên/quản lý (trừ
    Sếp/Admin). Trả về số người đã gửi."""
    if la_hom_nay_nghi():
        return 0
    base = current_app.config["BASE_URL"]
    nd = f"📋 Xem công việc hôm nay của bạn:\n\n{base}/cong-viec/"
    ds = _nhan_vien_khong_phai_admin_sep()
    gui_chung_nhan_vien(ds, nd)
    return len(ds)


def danh_sach_nhan_vien_nhan_thong_bao() -> list[NguoiDung]:
    """Danh sách nhân viên đủ điều kiện nhận Thông báo (đang hoạt động, trừ
    Admin/Sếp) — dùng để hiện ô chọn người nhận trên form và để validate
    lựa chọn khi gửi."""
    return _nhan_vien_khong_phai_admin_sep()


def gui_thong_bao(tb: "ThongBao", nguoi_nhan: list[NguoiDung]) -> int:
    """Gửi 1 ThongBao (do sếp/quản lý soạn) qua Zalo tới đúng danh sách
    nguoi_nhan được truyền vào (đã lọc/validate ở route) — có thể là toàn
    bộ hoặc chỉ 1 số người được chọn. Trả về số người đã gửi, để lưu vào
    ThongBao.so_nguoi_nhan."""
    import json
    nd = f"THÔNG BÁO NỘI BỘ – CÔNG TY BRICON\n\n{tb.noi_dung}"
    ds, da_gui = [], {}
    for nv in nguoi_nhan:
        # Nhóm Zalo dùng chung nhiều người: chỉ gửi 1 lần, người sau dùng
        # lại kết quả của lần gửi đó.
        if nv.zalo_group_id and nv.zalo_group_id in da_gui:
            ok = da_gui[nv.zalo_group_id]
        else:
            ok = gui_zalo(nv.zalo_group_id, nd, nguoi_dung=nv)
            if nv.zalo_group_id:
                da_gui[nv.zalo_group_id] = ok
        ds.append({"id": nv.id, "ten": nv.ho_ten, "ma": nv.ma_dinh_danh, "ok": bool(ok)})
    tb.ds_nguoi_nhan = json.dumps(ds, ensure_ascii=False)
    return len(nguoi_nhan)


def _ngay_lam_viec_truoc(ngay: date) -> date:
    """Ngày làm việc gần nhất TRƯỚC 'ngay' — bỏ qua Chủ nhật/ngày lễ (VD thứ
    Hai thì "hôm qua" là thứ Bảy)."""
    d = ngay - timedelta(days=1)
    for _ in range(10):
        if not la_ngay_nghi(d):
            return d
        d -= timedelta(days=1)
    return ngay - timedelta(days=1)


def _thoi_luong_cho(tu: datetime, den: datetime) -> str:
    giay = max(0, int((den - tu).total_seconds()))
    if giay >= 86400:
        return f"{giay // 86400} ngày"
    if giay >= 3600:
        return f"{giay // 3600} giờ"
    return f"{max(1, giay // 60)} phút"


_THU_VN = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"]


def _du_lieu_cham_cong(hom_nay: date) -> dict:
    """Số liệu chấm công trong ngày dùng chung cho báo cáo sáng + chiều. Chỉ
    tính người PHẢI chấm công (trừ Admin/Sếp)."""
    from models import XinNghi
    can_cham = (NguoiDung.query.filter(NguoiDung.dang_hoat_dong.is_(True),
                                       NguoiDung.vai_tro.notin_((VaiTro.ADMIN, VaiTro.SEP)))
                .order_by(NguoiDung.ho_ten).all())
    id_can_cham = {n.id for n in can_cham}
    cham = {c.nguoi_dung_id: c for c in ChamCong.query.filter_by(ngay=hom_nay).all()
            if c.nguoi_dung_id in id_can_cham}
    co_mat = [n for n in can_cham if cham.get(n.id) and cham[n.id].gio_vao]

    nghi: dict[int, list[str]] = {}
    for x in XinNghi.query.filter_by(ngay=hom_nay).all():
        if x.nguoi_dung_id in id_can_cham:
            nghi.setdefault(x.nguoi_dung_id, []).append(x.buoi)

    def nhan_nghi(ds_buoi: list[str]) -> str:
        if BuoiNghi.CA_NGAY in ds_buoi or {BuoiNghi.SANG, BuoiNghi.CHIEU} <= set(ds_buoi):
            return "cả ngày"
        return "buổi sáng" if BuoiNghi.SANG in ds_buoi else "buổi chiều"

    return {
        "can_cham": can_cham, "cham": cham, "co_mat": co_mat,
        "di_tre": [n for n in co_mat if cham[n.id].di_tre],
        "ve_som": [n for n in co_mat if cham[n.id].ve_som and cham[n.id].gio_ra],
        "nghi": {i: nhan_nghi(b) for i, b in nghi.items()},
        "ten": {n.id: n for n in can_cham},
    }


def _dong_nghi_phep(cc: dict) -> str | None:
    if not cc["nghi"]:
        return None
    return f"• Nghỉ phép ({len(cc['nghi'])}): " + ", ".join(
        f"{cc['ten'][i].ho_ten} – {nhan}" for i, nhan in cc["nghi"].items())


def _dong_cho_duyet(bay_gio: datetime, so_viec_hien: int = 0) -> list[str]:
    """Dòng tổng chờ duyệt + (tuỳ chọn) liệt kê vài việc chờ LÂU NHẤT."""
    cho_duyet = (CongViec.query.filter_by(trang_thai=TrangThai.CHO_DUYET)
                 .order_by(CongViec.gui_doi_chung_luc).all())
    if not cho_duyet:
        return ["🟢 Không có việc nào đang chờ duyệt"]
    cu_nhat = next((v.gui_doi_chung_luc for v in cho_duyet if v.gui_doi_chung_luc), None)
    dong = [f"🟡 Tổng chờ duyệt: {len(cho_duyet)} việc"
            + (f" – cũ nhất đã chờ {_thoi_luong_cho(cu_nhat, bay_gio)}" if cu_nhat else "")]
    if so_viec_hien:
        for v in cho_duyet[:so_viec_hien]:
            cho = f" ({_thoi_luong_cho(v.gui_doi_chung_luc, bay_gio)})" if v.gui_doi_chung_luc else ""
            dong.append(f"• [{v.ma}] {v.tieu_de} — {v.nguoi_nhan.ho_ten}{cho}")
        con_lai = len(cho_duyet) - so_viec_hien
        base = current_app.config["BASE_URL"]
        if con_lai > 0:
            dong.append(f"• … và {con_lai} việc khác → {base}/viec?trang_thai=cho_duyet")
        else:
            dong.append(f"👉 Duyệt tại: {base}/viec?trang_thai=cho_duyet")
    else:
        theo_nguoi_giao: dict[str, int] = {}
        for v in cho_duyet:
            ten = v.nguoi_giao.ho_ten if v.nguoi_giao else "—"
            theo_nguoi_giao[ten] = theo_nguoi_giao.get(ten, 0) + 1
        dong.append("• Theo người giao: " + " · ".join(
            f"{t}: {sl}" for t, sl in sorted(theo_nguoi_giao.items(), key=lambda x: -x[1])))
    return dong


def noi_dung_bao_cao_sang(hom_nay: date | None = None) -> str:
    """Soạn bản tin sáng cho nhóm QL — tách riêng khỏi hàm gửi để xem trước/
    chạy thử được. Mỗi dòng cần xử lý đều kèm TÊN người cụ thể."""
    hom_nay = hom_nay or ngay_vn_hien_tai()
    bay_gio = gio_vn_hien_tai()
    cc = _du_lieu_cham_cong(hom_nay)

    # Chưa chấm công = phải có mặt buổi sáng nhưng chưa chấm vào (người nghỉ
    # cả ngày / nghỉ buổi sáng thì không tính là thiếu).
    chua_cham = [n for n in cc["can_cham"] if n not in cc["co_mat"]
                 and cc["nghi"].get(n.id) in (None, "buổi chiều")]

    dong = [f"📋 BÁO CÁO SÁNG – {_THU_VN[hom_nay.weekday()]} {hom_nay:%d/%m/%Y}", ""]
    dong.append(f"👥 Chấm công: {len(cc['co_mat'])}/{len(cc['can_cham'])} người có mặt")
    if cc["di_tre"]:
        dong.append(f"• Đi trễ ({len(cc['di_tre'])}): " + ", ".join(
            f"{n.ho_ten} ({cc['cham'][n.id].gio_vao:%H:%M})" for n in cc["di_tre"]))
    if _dong_nghi_phep(cc):
        dong.append(_dong_nghi_phep(cc))
    if chua_cham:
        dong.append(f"• Chưa chấm công ({len(chua_cham)}): " + ", ".join(n.ho_ten for n in chua_cham))
    if not (cc["di_tre"] or cc["nghi"] or chua_cham):
        dong.append("• Đủ quân, không ai đi trễ ✅")

    # ---- việc hạn hôm nay: CÙNG điều kiện với Dashboard ------------------
    viec_hn = CongViec.query.filter(dieu_kien_viec_trong_ngay(hom_nay),
                                    CongViec.trang_thai != TrangThai.HUY).all()
    dem = {m: sum(1 for v in viec_hn if v.do_uu_tien == m) for m in (DoUuTien.CAO, DoUuTien.THUONG, DoUuTien.THAP)}
    dong.append("")
    dong.append(f"📅 Việc hạn hôm nay: {len(viec_hn)} việc"
                + (f" (Cần gấp {dem[DoUuTien.CAO]} · Nhiệm vụ chính {dem[DoUuTien.THUONG]} · "
                   f"Hằng ngày {dem[DoUuTien.THAP]})" if viec_hn else ""))

    # ---- 0★ ngày làm việc trước (việc quá hạn đã tự đóng 0★ nên "quá hạn"
    #      hiện tại luôn ~0 — số 0★ mới là thứ sếp cần biết) --------------
    hom_truoc = _ngay_lam_viec_truoc(hom_nay)
    viec_0_sao = CongViec.query.filter(
        CongViec.so_sao_cuoi == 0,
        CongViec.hoan_thanh_luc >= datetime.combine(hom_truoc, datetime.min.time()),
        CongViec.hoan_thanh_luc <= datetime.combine(hom_truoc, datetime.max.time()),
    ).all()
    nhan_ngay_truoc = "Hôm qua" if hom_truoc == hom_nay - timedelta(days=1) else f"Ngày {hom_truoc:%d/%m}"
    if viec_0_sao:
        theo_nguoi: dict[str, int] = {}
        for v in viec_0_sao:
            theo_nguoi[v.nguoi_nhan.ho_ten] = theo_nguoi.get(v.nguoi_nhan.ho_ten, 0) + 1
        dong.append(f"🔴 {nhan_ngay_truoc} bị 0★: {len(viec_0_sao)} việc – " + ", ".join(
            f"{t} ({sl})" if sl > 1 else t for t, sl in theo_nguoi.items()))
    else:
        dong.append(f"🟢 {nhan_ngay_truoc} không có việc nào bị 0★")

    dong += _dong_cho_duyet(bay_gio)
    dong += ["", f"👉 Xem chi tiết: {current_app.config['BASE_URL']}",
             "Chúc cả nhà một ngày làm việc hiệu quả! 💪"]
    return "\n".join(dong)


def bao_cao_sang_cho_sep():
    """Báo cáo nhanh đầu ngày cho Sếp/Quản lý — gửi vào nhóm QL, cron 08:10
    (sau mốc giờ vào 08:05)."""
    if la_hom_nay_nghi():
        return
    gui_nhom_ql(noi_dung_bao_cao_sang())


def noi_dung_bao_cao_chieu(hom_nay: date | None = None) -> str:
    """Soạn báo cáo cuối ngày cho nhóm QL. Khác bản cũ:
    - Việc hạn hôm nay tách rõ đã duyệt / chờ duyệt / 0★ / còn đang làm —
      việc bị tự đóng 0★ KHÔNG còn bị tính chung vào "đã hoàn thành".
    - Có chất lượng trong ngày: số việc đã chấm + sao trung bình + người
      cao/thấp nhất.
    - Chờ duyệt chỉ liệt kê 5 việc chờ lâu nhất, còn lại gom 1 link — tránh
      tin Zalo dài vài chục dòng."""
    hom_nay = hom_nay or ngay_vn_hien_tai()
    bay_gio = gio_vn_hien_tai()
    dau_ngay = datetime.combine(hom_nay, datetime.min.time())
    cuoi_ngay = datetime.combine(hom_nay, datetime.max.time())
    cc = _du_lieu_cham_cong(hom_nay)

    # Vắng = không chấm vào cả ngày mà không có phép cả ngày.
    vang = [n for n in cc["can_cham"] if n not in cc["co_mat"] and cc["nghi"].get(n.id) != "cả ngày"]

    dong = [f"📊 BÁO CÁO CUỐI NGÀY – {_THU_VN[hom_nay.weekday()]} {hom_nay:%d/%m/%Y}", ""]
    dong.append(f"👥 Chấm công: {len(cc['co_mat'])}/{len(cc['can_cham'])} người đi làm")
    if cc["di_tre"]:
        dong.append(f"• Đi trễ ({len(cc['di_tre'])}): " + ", ".join(
            f"{n.ho_ten} ({cc['cham'][n.id].gio_vao:%H:%M})" for n in cc["di_tre"]))
    if cc["ve_som"]:
        dong.append(f"• Về sớm ({len(cc['ve_som'])}): " + ", ".join(
            f"{n.ho_ten} ({cc['cham'][n.id].gio_ra:%H:%M})" for n in cc["ve_som"]))
    if _dong_nghi_phep(cc):
        dong.append(_dong_nghi_phep(cc))
    if vang:
        dong.append(f"• Vắng không phép ({len(vang)}): " + ", ".join(
            n.ho_ten + ({"buổi sáng": " (vắng buổi chiều)", "buổi chiều": " (vắng buổi sáng)"}
                        .get(cc["nghi"].get(n.id), "")) for n in vang))
    if not (cc["di_tre"] or cc["ve_som"] or cc["nghi"] or vang):
        dong.append("• Đủ quân, đúng giờ ✅")

    # ---- việc hạn hôm nay (cùng điều kiện với Dashboard) -----------------
    viec_hn = CongViec.query.filter(dieu_kien_viec_trong_ngay(hom_nay),
                                    CongViec.trang_thai != TrangThai.HUY).all()
    da_duyet = [v for v in viec_hn if v.trang_thai == TrangThai.HOAN_THANH and (v.so_sao_cuoi or 0) > 0]
    khong_nop = [v for v in viec_hn if v.trang_thai == TrangThai.HOAN_THANH and v.so_sao_cuoi == 0]
    cho_duyet_hn = [v for v in viec_hn if v.trang_thai == TrangThai.CHO_DUYET]
    dang_lam = [v for v in viec_hn if v.trang_thai in TrangThai.CHUA_XONG]
    dong.append("")
    if viec_hn:
        dong.append(f"📅 Việc hạn hôm nay: {len(viec_hn)} việc")
        if da_duyet:
            tb = sum(v.so_sao_cuoi for v in da_duyet) / len(da_duyet)
            dong.append(f"• ✅ Đã duyệt: {len(da_duyet)} (TB {tb:.1f}★)")
        if cho_duyet_hn:
            dong.append(f"• 🟡 Chờ duyệt: {len(cho_duyet_hn)}")
        if dang_lam:
            dong.append(f"• ⏳ Chưa tới hạn/đang làm: {len(dang_lam)}")
        cho_luot = sum(v.trang_thai == TrangThai.XEP_HANG for v in viec_hn)
        if cho_luot:
            dong.append(f"• ⏭ Chờ tới lượt: {cho_luot}")
        if khong_nop:
            dong.append(f"• 🔴 0★ – không nộp ({len(khong_nop)}):")
            for v in khong_nop[:5]:
                dong.append(f"   {v.nguoi_nhan.ho_ten} – [{v.ma}] {v.tieu_de}")
            if len(khong_nop) > 5:
                dong.append(f"   … và {len(khong_nop) - 5} việc khác")
        else:
            dong.append("• 🟢 Không ai bị 0★")
    else:
        dong.append("📅 Hôm nay không có việc nào tới hạn")

    # ---- chất lượng: mọi việc được CHẤM hôm nay (kể cả việc ngày trước
    #      mới được duyệt hôm nay, kể cả 0★ tự đóng) -------------------------
    da_cham = CongViec.query.filter(
        CongViec.trang_thai == TrangThai.HOAN_THANH, CongViec.so_sao_cuoi.isnot(None),
        CongViec.hoan_thanh_luc >= dau_ngay, CongViec.hoan_thanh_luc <= cuoi_ngay,
    ).all()
    if da_cham:
        tb = sum(v.so_sao_cuoi for v in da_cham) / len(da_cham)
        dong.append("")
        dong.append(f"⭐ Đã chấm hôm nay: {len(da_cham)} việc · TB {tb:.1f}★")
        theo_nguoi: dict[str, list[int]] = {}
        for v in da_cham:
            theo_nguoi.setdefault(v.nguoi_nhan.ho_ten, []).append(v.so_sao_cuoi)
        if len(theo_nguoi) >= 2:
            tb_nguoi = sorted(((sum(d) / len(d), t) for t, d in theo_nguoi.items()), reverse=True)
            cao, thap = tb_nguoi[0], tb_nguoi[-1]
            if cao[0] != thap[0]:
                dong.append(f"• Cao nhất: {cao[1]} {cao[0]:.1f}★ · Thấp nhất: {thap[1]} {thap[0]:.1f}★")

    dong.append("")
    dong += _dong_cho_duyet(bay_gio, so_viec_hien=5)
    dong += ["", "Một ngày làm việc nữa đã hoàn tất! 🙌"]
    return "\n".join(dong)


def bao_cao_chieu_cho_sep():
    """17h30: báo cáo tóm tắt cuối ngày cho Sếp/Quản lý — gửi vào nhóm QL."""
    if la_hom_nay_nghi():
        return
    gui_nhom_ql(noi_dung_bao_cao_chieu())


def bao_cao_thieu_sot():
    """18h00: báo cáo nhân viên nào còn việc chưa nộp/còn thiếu trong ngày
    — gửi vào nhóm QL, liệt kê theo từng người."""
    if la_hom_nay_nghi():
        return
    hom_nay = ngay_vn_hien_tai()
    dau_ngay = datetime.combine(hom_nay, datetime.min.time())
    cuoi_ngay = datetime.combine(hom_nay, datetime.max.time())

    viec_con_thieu = CongViec.query.filter(
        CongViec.han >= dau_ngay, CongViec.han <= cuoi_ngay,
        CongViec.trang_thai.in_(TrangThai.CHUA_XONG),
    ).order_by(CongViec.nguoi_nhan_id).all()

    if not viec_con_thieu:
        gui_nhom_ql(
            f"✅ Hết ngày {hom_nay:%d/%m/%Y}, không còn việc nào tồn đọng "
            f"chưa nộp. Cả đội làm tốt lắm!"
        )
        return

    theo_nguoi: dict[str, list[str]] = {}
    for v in viec_con_thieu:
        theo_nguoi.setdefault(v.nguoi_nhan.ho_ten, []).append(
            f"[{v.ma}] {v.tieu_de} ({v.ten_trang_thai})")

    dong = "\n".join(f"• {ten}: " + "; ".join(vs) for ten, vs in theo_nguoi.items())
    nd = (
        f"📝 Việc còn thiếu cuối ngày {hom_nay:%d/%m/%Y}\n\n"
        f"{dong}\n\n"
        f"Nhắc các bạn hoàn thành và gửi đối chứng sớm nhé."
    )
    gui_nhom_ql(nd)


# ---------------------------------------------------------------------------
# BẢN TIN CÁ NHÂN — gửi riêng cho từng nhân viên lúc 08h00 và 17h30
# ---------------------------------------------------------------------------
# Ghi chú quan trọng: hệ thống KHÔNG bao giờ để việc "quá hạn" tồn đọng —
# mọi việc quá hạn hiệu lực mà chưa nộp gì đều bị tự động đóng + chấm 0★
# gần như ngay lập tức (before_request + cron 5 phút). Vì vậy bản tin này
# KHÔNG dùng khái niệm "quá hạn" mà dùng đúng bản chất: "không hoàn thành
# đúng hạn — 0★" cho việc đã bị tự động đóng, và liệt kê link để bấm vào
# xem/xử lý ngay thay vì chỉ đưa ra con số.

def _thu_tu_uu_tien(v: CongViec) -> int:
    return DoUuTien.THU_TU.get(v.do_uu_tien, 1)


def _dong_viec_kem_link(v: CongViec, ghi_chu: str = "") -> str:
    phu = f" — {ghi_chu}" if ghi_chu else ""
    return f"• [{v.ma}] {v.tieu_de}{phu}\n  {v.link}"


def _ngay_lam_viec_sau(ngay: date) -> date:
    """Ngày làm việc kế tiếp SAU 'ngay' (bỏ Chủ nhật/ngày lễ)."""
    d = ngay + timedelta(days=1)
    for _ in range(10):
        if not la_ngay_nghi(d):
            return d
        d += timedelta(days=1)
    return ngay + timedelta(days=1)


_ICON_UU_TIEN = {DoUuTien.CAO: "🔴", DoUuTien.THUONG: "🟠", DoUuTien.THAP: "⚪"}


def _dong_viec_ban_tin(i: int, v: CongViec, kem_link: bool = True) -> str:
    han = f" — trước {v.han:%H:%M}" if v.han else ""
    dong = f"{i}. {_ICON_UU_TIEN.get(v.do_uu_tien, '⚪')} [{v.ma}] {v.tieu_de}{han}"
    return dong + (f"\n   {v.link}" if kem_link else "")


def _tom_tat_ket_qua(viec: list[CongViec]) -> str | None:
    """"4 việc – 3 đạt (TB 4.3★) · 1 chờ duyệt · 1 bị 0★" — việc bị 0★ KHÔNG
    tính là đạt/hoàn thành."""
    if not viec:
        return None
    dat = [v for v in viec if v.trang_thai == TrangThai.HOAN_THANH and (v.so_sao_cuoi or 0) > 0]
    khong = [v for v in viec if v.trang_thai == TrangThai.HOAN_THANH and v.so_sao_cuoi == 0]
    cho = [v for v in viec if v.trang_thai == TrangThai.CHO_DUYET]
    con = [v for v in viec if v.trang_thai in TrangThai.CHUA_XONG]
    cho_luot = sum(v.trang_thai == TrangThai.XEP_HANG for v in viec)
    phan = []
    if dat:
        phan.append(f"✅ {len(dat)} đạt (TB {sum(v.so_sao_cuoi for v in dat) / len(dat):.1f}★)")
    if cho:
        phan.append(f"🟡 {len(cho)} chờ duyệt")
    if con:
        phan.append(f"⏳ {len(con)} đang làm")
    if cho_luot:
        phan.append(f"⏭ {cho_luot} chờ tới lượt")
    if khong:
        phan.append(f"🔴 {len(khong)} bị 0★")
    return f"{len(viec)} việc – " + " · ".join(phan)


SO_NGAY_NHAC_VIEC_0_SAO = 7  # nhắc lại việc bị 0★ trong bao nhiêu ngày gần nhất


def _viec_0_sao_chua_lam_bu(nv: NguoiDung) -> list[CongViec]:
    """Việc của nv bị hệ thống tự đóng 0★ (quá hạn không nộp) trong
    SO_NGAY_NHAC_VIEC_0_SAO ngày gần đây và CHƯA được mở lại — sếp hay đặt
    hạn sớm, nhân viên làm xong trễ vẫn có thể xin mở lại để nộp đối chứng
    (xem tasks.mo_lai_viec), nên cần nhắc để họ không quên làm bù."""
    tu = gio_vn_hien_tai() - timedelta(days=SO_NGAY_NHAC_VIEC_0_SAO)
    return (CongViec.query.filter(
        CongViec.nguoi_nhan_id == nv.id,
        CongViec.trang_thai == TrangThai.HOAN_THANH,
        CongViec.so_sao_cuoi == 0,
        CongViec.hoan_thanh_luc >= tu,
    ).order_by(CongViec.hoan_thanh_luc.desc()).all())


def _khoi_nhac_0_sao(nv: NguoiDung) -> list[str]:
    ds = _viec_0_sao_chua_lam_bu(nv)
    if not ds:
        return []
    dong = [f"🔴 VIỆC BỊ 0★ – CHƯA LÀM BÙ ({len(ds)})"]
    for v in ds[:5]:
        han = f" — hạn {v.han:%H:%M %d/%m}" if v.han else ""
        dong.append(f"• [{v.ma}] {v.tieu_de}{han}\n  {v.link}")
    if len(ds) > 5:
        dong.append(f"… và {len(ds) - 5} việc khác")
    nguoi_giao = sorted({v.nguoi_giao.ho_ten for v in ds if v.nguoi_giao})
    dong.append("👉 Làm xong thì báo " + (", ".join(nguoi_giao) if nguoi_giao else "người giao")
                + " mở lại việc để nộp đối chứng và được chấm lại sao.")
    dong.append("")
    return dong


def _noi_dung_ban_tin_ca_nhan(nv: NguoiDung, buoi: str) -> str:
    """Bản tin cá nhân gửi Zalo cho từng nhân viên.
    - 'sang' (08:00): VIỆC HÔM NAY là chính (thay luôn tin "xem việc hôm nay"
      riêng lẻ trước đây), việc bị làm lại, kết quả ngày làm việc trước.
    - 'chieu' (17:30): chấm công vào/ra, kết quả hôm nay, việc ngày mai.
    Không có gì thì không in dòng đó — tránh cả khối "0/0 · 0 · 0 · 0"."""
    from models import XinNghi
    base = current_app.config["BASE_URL"]
    hom_nay = ngay_vn_hien_tai()
    thu = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"][hom_nay.weekday()]
    ten_goi = nv.ho_ten.split()[-1] if nv.ho_ten else ""

    ds_buoi_nghi = [x.buoi for x in XinNghi.query.filter_by(nguoi_dung_id=nv.id, ngay=hom_nay).all()]
    nghi_ca_ngay = BuoiNghi.CA_NGAY in ds_buoi_nghi or {BuoiNghi.SANG, BuoiNghi.CHIEU} <= set(ds_buoi_nghi)
    nghi_sang = nghi_ca_ngay or BuoiNghi.SANG in ds_buoi_nghi
    cc = ChamCong.query.filter_by(nguoi_dung_id=nv.id, ngay=hom_nay).first()

    viec_hom_nay = CongViec.query.filter(
        CongViec.nguoi_nhan_id == nv.id, dieu_kien_viec_trong_ngay(hom_nay),
        CongViec.trang_thai != TrangThai.HUY).all()
    lam_lai = CongViec.query.filter_by(nguoi_nhan_id=nv.id, trang_thai=TrangThai.LAM_LAI).all()

    dong: list[str] = []
    if buoi == "sang":
        dong += [f"☀️ Chào buổi sáng, {ten_goi}! – {thu} {hom_nay:%d/%m}", ""]
        if nghi_ca_ngay:
            dong += ["🌴 Hôm nay bạn nghỉ phép cả ngày — nghỉ ngơi vui vẻ nhé!", ""]
        elif nghi_sang:
            dong += ["🌴 Sáng nay bạn nghỉ phép — nhớ chấm công khi vào làm buổi chiều.", ""]

        can_lam = [v for v in viec_hom_nay if v.trang_thai in TrangThai.CHUA_XONG]
        can_lam.sort(key=lambda v: (_thu_tu_uu_tien(v), v.han is None, v.han))
        if can_lam:
            dong.append(f"📅 VIỆC HÔM NAY ({len(can_lam)})")
            dong += [_dong_viec_ban_tin(i, v) for i, v in enumerate(can_lam[:6], 1)]
            if len(can_lam) > 6:
                dong.append(f"… và {len(can_lam) - 6} việc khác → {base}/viec")
        else:
            dong.append("📅 Hôm nay chưa có việc nào tới hạn.")
        from tu_dong_viec import so_viec_cho_luot
        so_cho = so_viec_cho_luot(nv.id)
        if so_cho:
            dong.append(f"⏭ Còn {so_cho} việc chờ tới lượt — nộp xong việc đang làm, bot giao tiếp.")
        dong.append("")

        if lam_lai:
            dong.append(f"⚠️ CẦN LÀM LẠI ({len(lam_lai)})")
            for v in lam_lai:
                dg = v.danh_gia_theo_lan(v.lan_gui - 1)
                tu_luc = f" — sếp yêu cầu sửa lúc {dg.tao_luc:%H:%M %d/%m}" if dg else ""
                dong.append(f"• [{v.ma}] {v.tieu_de}{tu_luc}\n  {v.link}")
            dong.append("")

        dong += _khoi_nhac_0_sao(nv)

        ngay_truoc = _ngay_lam_viec_truoc(hom_nay)
        viec_truoc = CongViec.query.filter(
            CongViec.nguoi_nhan_id == nv.id, dieu_kien_viec_trong_ngay(ngay_truoc),
            CongViec.trang_thai != TrangThai.HUY).all()
        tom_tat = _tom_tat_ket_qua(viec_truoc)
        if tom_tat:
            nhan = "Hôm qua" if ngay_truoc == hom_nay - timedelta(days=1) else f"Ngày {ngay_truoc:%d/%m}"
            dong.append(f"📊 {nhan}: {tom_tat}")

    else:  # chiều
        dong += [f"🌙 Tổng kết hôm nay, {ten_goi} – {thu} {hom_nay:%d/%m}", ""]
        if nghi_ca_ngay:
            dong.append("🌴 Chấm công: nghỉ phép cả ngày")
        elif not (cc and cc.gio_vao):
            dong.append("🔴 Chấm công: không có chấm công hôm nay"
                        + (" (buổi sáng có phép)" if nghi_sang else ""))
        else:
            vao = f"vào {cc.gio_vao:%H:%M}" + (f" (trễ {cc.so_phut_tre}′)" if cc.di_tre else "")
            if cc.gio_ra:
                ra = f"ra {cc.gio_ra:%H:%M}" + (f" (sớm {cc.so_phut_som}′)" if cc.ve_som else "")
            else:
                ra = "⚠️ chưa chấm ra — nhớ chấm ra trước khi về!"
            dong.append(f"🕐 Chấm công: {vao} · {ra}")
        dong.append("")

        tom_tat = _tom_tat_ket_qua(viec_hom_nay)
        dong.append(f"📊 Việc hôm nay: {tom_tat}" if tom_tat else "📊 Hôm nay không có việc nào tới hạn.")
        if lam_lai:
            dong.append(f"⚠️ Còn {len(lam_lai)} việc cần làm lại: " + ", ".join(f"[{v.ma}]" for v in lam_lai))
        dong.append("")
        dong += _khoi_nhac_0_sao(nv)

        ngay_sau = _ngay_lam_viec_sau(hom_nay)
        viec_mai = (CongViec.query.filter(
            CongViec.nguoi_nhan_id == nv.id, dieu_kien_viec_trong_ngay(ngay_sau),
            CongViec.trang_thai.in_(TrangThai.CHUA_XONG + (TrangThai.XEP_HANG,))).all())
        viec_mai.sort(key=lambda v: (_thu_tu_uu_tien(v), v.han is None, v.han))
        nhan_mai = "Ngày mai" if ngay_sau == hom_nay + timedelta(days=1) else f"{['Thứ Hai','Thứ Ba','Thứ Tư','Thứ Năm','Thứ Sáu','Thứ Bảy','Chủ Nhật'][ngay_sau.weekday()]} {ngay_sau:%d/%m}"
        cho_mai = sum(v.trang_thai == TrangThai.XEP_HANG for v in viec_mai)
        viec_mai = [v for v in viec_mai if v.trang_thai != TrangThai.XEP_HANG]
        if viec_mai:
            dong.append(f"📅 {nhan_mai} ({len(viec_mai)}):")
            dong += [_dong_viec_ban_tin(i, v, kem_link=False) for i, v in enumerate(viec_mai[:6], 1)]
            if len(viec_mai) > 6:
                dong.append(f"… và {len(viec_mai) - 6} việc khác")
        elif not cho_mai:
            dong.append(f"📅 {nhan_mai}: chưa có việc nào được giao.")
        if cho_mai:
            dong.append(f"⏭ {nhan_mai} có {cho_mai} việc xếp hàng, bot sẽ giao lần lượt.")

    # ---- KPI tháng này ------------------------------------------------------
    bang_kpi = tinh_kpi(hom_nay.replace(day=1), hom_nay, nv.id)
    if bang_kpi and bang_kpi[0]["sao_tb"] is not None:
        dong.append("")
        dong.append(f"⭐ Tháng này: {bang_kpi[0]['xep_loai']} (TB {bang_kpi[0]['sao_tb']:.1f}★)")

    if buoi == "sang" and not nghi_sang and not (cc and cc.gio_vao):
        h, m = current_app.config["GIO_VAO"]
        dong += ["", f"⏰ Nhớ chấm công trước {h:02d}:{m:02d} nhé!"]
    dong += ["", f"👉 {base}/viec"]
    # gộp các dòng trống liên tiếp (khi 1 khối không có nội dung)
    gon: list[str] = []
    for d in dong:
        if d == "" and gon and gon[-1] == "":
            continue
        gon.append(d)
    return "\n".join(gon)


# ---------------------------------------------------------------------------
# CHÚC MỪNG SINH NHẬT
# ---------------------------------------------------------------------------
LOI_CHUC_SINH_NHAT_MAC_DINH = (
    "🎉🎂 Chúc mừng sinh nhật {ten}!\n\n"
    "Thay mặt công ty BRICON, chúc {ten} tuổi mới thật nhiều sức khoẻ, "
    "niềm vui và gặt hái nhiều thành công trong công việc lẫn cuộc sống.\n\n"
    "Cảm ơn {ten} đã đồng hành cùng BRICON{tham_nien}! 💐"
)


def nguoi_sinh_nhat(ngay: date) -> list[NguoiDung]:
    """Nhân viên đang làm có sinh nhật đúng 'ngay'. Người sinh 29/2 thì năm
    không nhuận được chúc vào 28/2."""
    import calendar
    ds = NguoiDung.query.filter(NguoiDung.dang_hoat_dong.is_(True),
                                NguoiDung.ngay_sinh.isnot(None)).all()
    kq = []
    for n in ds:
        th, ng = n.ngay_sinh.month, n.ngay_sinh.day
        if th == 2 and ng == 29 and not calendar.isleap(ngay.year):
            ng = 28
        if (th, ng) == (ngay.month, ngay.day):
            kq.append(n)
    return sorted(kq, key=lambda n: n.ho_ten)


def noi_dung_chuc_sinh_nhat(nv: NguoiDung, mau: str | None = None) -> str:
    mau = mau or lay_cai_dat("sinh_nhat_loi_chuc") or LOI_CHUC_SINH_NHAT_MAC_DINH
    ten = nv.ho_ten.split()[-1] if nv.ho_ten else ""
    tham_nien = f" suốt {nv.tham_nien} qua" if nv.tham_nien and nv.tham_nien != "dưới 1 tháng" else ""
    try:
        return mau.format(ten=ten, ho_ten=nv.ho_ten, tham_nien=tham_nien)
    except (KeyError, IndexError, ValueError):
        # Admin gõ sai placeholder ({abc}, ngoặc lẻ…) -> dùng mẫu mặc định
        # thay vì làm hỏng cả đợt gửi.
        return LOI_CHUC_SINH_NHAT_MAC_DINH.format(ten=ten, ho_ten=nv.ho_ten, tham_nien=tham_nien)


def gui_chuc_mung_sinh_nhat(ngay: date | None = None) -> int:
    """Chạy mỗi sáng (cron): chúc riêng từng người sinh nhật hôm nay qua Zalo
    của họ + (tuỳ chọn) báo nhóm QL. Gửi CẢ Chủ nhật/ngày lễ — sinh nhật
    không phụ thuộc lịch làm việc. Tắt được ở Hệ thống → Tin tự động."""
    if lay_cai_dat("sinh_nhat_bat", "1") != "1":
        return 0
    ngay = ngay or ngay_vn_hien_tai()
    ds = nguoi_sinh_nhat(ngay)
    for nv in ds:
        if nv.zalo_group_id:
            gui_cho_nhan_vien(nv, noi_dung_chuc_sinh_nhat(nv))
    if ds and lay_cai_dat("sinh_nhat_bao_nhom", "1") == "1":
        # Báo cho TOÀN BỘ nhân viên đang làm, mỗi người qua đúng Zalo + bot
        # của họ (giống module Thông báo) — không phải chọn nhóm/bot, không
        # vướng giới hạn 3 nhóm/bot. Người có sinh nhật không nhận tin báo
        # về chính mình (đã có lời chúc riêng); nhóm QL vẫn được báo.
        theo_nhom: dict[str, list] = {}
        for nv in NguoiDung.query.filter(NguoiDung.dang_hoat_dong.is_(True),
                                         NguoiDung.zalo_group_id.isnot(None)).all():
            theo_nhom.setdefault(nv.zalo_group_id, []).append(nv)
        for chat_id, thanh_vien in theo_nhom.items():
            # Mỗi nhóm 1 tin; không báo cho nhóm về chính người trong nhóm
            # (người có sinh nhật đã nhận lời chúc riêng).
            id_nhom = {n.id for n in thanh_vien}
            nguoi_khac = [n for n in ds if n.id not in id_nhom]
            if nguoi_khac:
                gui_zalo(chat_id, _noi_dung_bao_sinh_nhat(ngay, nguoi_khac), nguoi_dung=thanh_vien[0])
        gui_nhom_ql(_noi_dung_bao_sinh_nhat(ngay, ds))
    return len(ds)


def _noi_dung_bao_sinh_nhat(ngay: date, ds: list[NguoiDung]) -> str:
    return (f"🎂 Hôm nay {ngay:%d/%m} là sinh nhật của:\n"
            + "\n".join(f"• {n.ho_ten}" + (f" – {n.bo_phan.ten}" if n.bo_phan else "") for n in ds)
            + "\n\nCả nhà cùng gửi lời chúc mừng nhé! 🎉")


def gui_ban_tin_sang() -> int:
    """08h00: gửi bản tin cá nhân buổi sáng cho từng nhân viên/quản lý (trừ
    Sếp/Admin) — việc hôm nay (đầy đủ, kèm link) + việc làm lại + kết quả
    ngày làm việc trước. Đã bao gồm nội dung tin "nhắc xem việc hôm nay"
    (nhac-viec-hom-nay) nên KHÔNG cần chạy cron đó nữa."""
    if la_hom_nay_nghi():
        return 0
    ds = _nhan_vien_khong_phai_admin_sep()
    for nv in ds:
        gui_cho_nhan_vien(nv, _noi_dung_ban_tin_ca_nhan(nv, "sang"))
    return len(ds)


def gui_ban_tin_chieu() -> int:
    """17h30: gửi bản tin cá nhân buổi chiều cho từng nhân viên/quản lý (trừ
    Sếp/Admin) — tổng kết kết quả hôm nay + việc còn tồn cần xử lý."""
    if la_hom_nay_nghi():
        return 0
    ds = _nhan_vien_khong_phai_admin_sep()
    for nv in ds:
        gui_cho_nhan_vien(nv, _noi_dung_ban_tin_ca_nhan(nv, "chieu"))
    return len(ds)


def bao_gui_doi_chung(viec: CongViec, so_file: int, ly_do_bot: str | None = None):
    """Báo cho người giao việc khi nhân viên vừa nộp đối chứng."""
    lan = f" (lần {viec.lan_gui})" if viec.lan_gui > 1 else ""
    nd = (
        f"✅ {viec.nguoi_nhan.ho_ten} đã gửi đối chứng{lan}\n\n"
        f"[{viec.ma}] {viec.tieu_de}\n"
        f"Số tệp đính kèm: {so_file}\n"
        + (f"🤖 Bot chưa tự chấm được: {ly_do_bot}\n" if ly_do_bot else "") +
        f"\nVào xem và đánh giá:\n{viec.link}"
    )
    gui_cho_nhan_vien(viec.nguoi_giao, nd, viec)


def bao_bot_cham(viec: CongViec, dg: DanhGia):
    """Bot vừa tự chấm: báo nhân viên, nhóm Quản lý và người giao việc."""
    diem = f"{'⭐' * dg.so_sao} ({dg.so_sao}/5) - {MucSao.nhan(dg.so_sao)}"
    goi_y = f"\n\n💡 Lần sau muốn điểm cao hơn:\n{dg.goi_y}" if dg.goi_y else ""
    gui_cho_nhan_vien(viec.nguoi_nhan,
                      f"🤖 Bot đã chấm công việc của bạn\n\n[{viec.ma}] {viec.tieu_de}\n"
                      f"Đánh giá: {diem}\nNhận xét: {dg.ghi_chu}{goi_y}\n\nXem lại:\n{viec.link}", viec)
    if dg.mau_bao_cao:  # tin riêng để nhân viên giữ tin rồi chép nguyên mẫu
        gui_cho_nhan_vien(viec.nguoi_nhan, f"📝 Mẫu ghi chú cho lần sau, chép rồi điền vào chỗ ...\n\n"
                                           f"{dg.mau_bao_cao}", viec)
    nd = (f"🤖 Bot đã chấm: {viec.nguoi_nhan.ho_ten}\n\n[{viec.ma}] {viec.tieu_de}\n"
          f"Đánh giá: {diem}\nNhận xét: {dg.ghi_chu}{goi_y}\n\n"
          f"Xem ảnh, sửa sao hoặc yêu cầu làm lại:\n{viec.link}")
    gui_nhom_ql(nd, viec)
    giao = viec.nguoi_giao
    if giao and giao.zalo_group_id and giao.zalo_group_id not in (
            current_app.config["ZALO_GROUP_QL"], viec.nguoi_nhan.zalo_group_id):
        gui_cho_nhan_vien(giao, nd, viec)


def bao_bot_cham_lo(nv: NguoiDung, ds: list[DanhGia]):
    """1 tin gộp cho nhân viên khi bot chấm nhiều việc tồn cùng lúc."""
    lam_lai = [d for d in ds if d.ket_qua == "lam_lai"]
    ds = [d for d in ds if d.ket_qua != "lam_lai"]
    base = current_app.config["BASE_URL"]
    if ds:
        tb = sum(d.so_sao for d in ds) / len(ds)
        gui_cho_nhan_vien(
            nv, f"🤖 Bot đã chấm {len(ds)} công việc của bạn (TB {tb:.1f}★)\n\n"
            + "\n".join(f"• {d.so_sao}★ [{d.cong_viec.ma}] {d.cong_viec.tieu_de}" for d in ds[:15])
            + (f"\n… và {len(ds) - 15} việc khác" if len(ds) > 15 else "")
            + f"\n\nXem nhận xét, gợi ý và mẫu từng việc:\n{base}/viec?trang_thai=hoan_thanh")
    if lam_lai:
        gui_cho_nhan_vien(
            nv, f"🔁 {len(lam_lai)} việc cần nộp lại\n\n"
            + "\n".join(f"• [{d.cong_viec.ma}] {d.cong_viec.tieu_de}: {(d.ghi_chu or '')[:120]}" for d in lam_lai[:10])
            + (f"\n… và {len(lam_lai) - 10} việc khác" if len(lam_lai) > 10 else "")
            + f"\n\nNộp lại trước {het_ngay_lam_viec_ke_tiep(gio_vn_hien_tai()):%H:%M %d/%m}:\n{base}/viec?trang_thai=dang_mo")


def bao_tong_ket_lo_cham(tong: dict[str, dict], bo_do: int):
    """1 tin tổng kết cho nhóm Quản lý sau khi bot chấm xong lô việc tồn."""
    so_cham = sum(len(x["sao"]) for x in tong.values())
    can_nguoi = sum(x["can_nguoi"] for x in tong.values())
    dong = [f"🤖 Bot đã chấm {so_cham} việc tồn" if so_cham else "🤖 Bot chưa chấm được việc tồn nào"]
    dong += [""] if tong else []
    for ten, x in tong.items():
        phan = [f"{len(x['sao'])} việc, TB {sum(x['sao']) / len(x['sao']):.1f}★"] if x["sao"] else []
        if x.get("lam_lai"):
            phan.append(f"{x['lam_lai']} việc phải nộp lại")
        if x["can_nguoi"]:
            phan.append(f"{x['can_nguoi']} việc cần người chấm")
        dong.append(f"• {ten}: " + " · ".join(phan))
    if can_nguoi:
        dong += ["", f"⚠️ {can_nguoi} việc bot không chấm được, cần người xem."]
    if bo_do:
        dong += ["", f"🔴 Dừng giữa chừng vì không gọi được AI, còn {bo_do} việc chưa chấm."]
    if can_nguoi or bo_do:
        dong.append(f"👉 {current_app.config['BASE_URL']}/muc/can-duyet?tab=viec")
    gui_nhom_ql("\n".join(dong))


def bao_da_duyet(viec: CongViec, dg: DanhGia):
    sao = "⭐" * (dg.so_sao or 0)
    nhan_sao = MucSao.nhan(dg.so_sao)
    dong_danh_gia = f"Đánh giá: {sao} ({dg.so_sao}/5)"
    if nhan_sao:
        dong_danh_gia += f" - {nhan_sao}"
    nd = (
        f"🎉 Sếp đã xem và đánh giá công việc của bạn\n\n"
        f"[{viec.ma}] {viec.tieu_de}\n"
        f"{dong_danh_gia}\n"
    )
    if dg.ghi_chu:
        nd += f"Nhận xét: {dg.ghi_chu}\n"
    nd += f"\nXem lại:\n{viec.link}"
    gui_cho_nhan_vien(viec.nguoi_nhan, nd, viec)


def bao_danh_gia_lai(viec: CongViec, nguoi_sua: NguoiDung, sao_cu: int | None,
                      sao_moi: int, ly_do: str):
    """Báo cho nhân viên khi Admin/Sếp/Quản lý bộ phận sửa lại số sao của 1
    việc đã Hoàn thành (VD phát hiện vấn đề lúc bàn giao thực tế) — ảnh
    hưởng KPI của họ nên luôn báo, không âm thầm sửa."""
    sao_cu_hien = f"{sao_cu}★" if sao_cu is not None else "chưa có sao"
    nhan_sao_moi = MucSao.nhan(sao_moi)
    dong_nhan = f" - {nhan_sao_moi}" if nhan_sao_moi else ""
    nd = (
        f"✏️ Sếp vừa sửa lại đánh giá công việc của bạn\n\n"
        f"[{viec.ma}] {viec.tieu_de}\n"
        f"Đánh giá: {sao_cu_hien} → {sao_moi}★{dong_nhan}\n"
        f"Người sửa: {nguoi_sua.ho_ten}\n"
        f"Lý do: {ly_do}\n\n"
        f"Xem lại:\n{viec.link}"
    )
    gui_cho_nhan_vien(viec.nguoi_nhan, nd, viec)


def bao_lam_lai(viec: CongViec, dg: DanhGia):
    han = _han_hieu_luc(viec) if dg.boi_ai else None
    nd = (
        f"🔁 Công việc chưa đạt, cần làm lại\n\n"
        f"[{viec.ma}] {viec.tieu_de}\n"
        f"Người duyệt: {dg.ten_nguoi_cham}\n"
        f"Lý do: {dg.ghi_chu}\n"
        + (f"Nộp lại trước: {han:%H:%M %d/%m}\n" if han else "") +
        f"\nLàm lại rồi gửi đối chứng tại đây:\n{viec.link}"
    )
    gui_cho_nhan_vien(viec.nguoi_nhan, nd, viec)


# ---------------------------------------------------------------------------
# LƯU FILE
# ---------------------------------------------------------------------------
DUOI_ANH = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
DUOI_VIDEO = {".mp4", ".mov", ".webm", ".m4v", ".3gp"}
DUOI_AM = {".mp3", ".m4a", ".aac", ".ogg", ".wav", ".webm", ".amr"}
DUOI_FILE = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".txt", ".zip"}


def phan_loai(ten_file: str, mime: str = "") -> str | None:
    duoi = os.path.splitext(ten_file)[1].lower()
    mime = (mime or "").lower()
    if mime.startswith("image/") or duoi in DUOI_ANH:
        return LoaiDinhKem.ANH
    if mime.startswith("video/") or duoi in DUOI_VIDEO:
        return LoaiDinhKem.VIDEO
    if mime.startswith("audio/") or duoi in DUOI_AM:
        return LoaiDinhKem.GHI_AM
    if duoi in DUOI_FILE:
        return LoaiDinhKem.FILE
    return None


def _duong_dan_moi(ten_goc: str, thu_muc: str = "doi-chung") -> tuple[str, str]:
    """Trả về (đường dẫn tương đối — luôn dùng '/', đường dẫn tuyệt đối)."""
    hom_nay = ngay_vn_hien_tai()
    duoi = os.path.splitext(secure_filename(ten_goc))[1].lower() or ".bin"
    tuong_doi = f"{thu_muc}/{hom_nay:%Y/%m}/{uuid.uuid4().hex}{duoi}"
    tuyet_doi = os.path.join(current_app.config["UPLOAD_ROOT"], *tuong_doi.split("/"))
    os.makedirs(os.path.dirname(tuyet_doi), exist_ok=True)
    return tuong_doi, tuyet_doi


def luu_file(file_storage, thu_muc: str = "doi-chung") -> tuple[str, int]:
    tuong_doi, tuyet_doi = _duong_dan_moi(file_storage.filename, thu_muc)
    file_storage.save(tuyet_doi)
    return tuong_doi, os.path.getsize(tuyet_doi)


def luu_bytes(du_lieu: bytes, ten_goc: str, thu_muc: str = "doi-chung") -> tuple[str, int]:
    """Lưu 1 chuỗi bytes đã đọc sẵn ra 1 đường dẫn MỚI mỗi lần gọi — dùng khi
    cần lưu CÙNG 1 nội dung (VD ảnh yêu cầu) thành nhiều bản riêng cho nhiều
    công việc khác nhau (nhân bản theo người nhận/theo ngày), vì FileStorage
    gốc chỉ đọc/save được 1 lần."""
    tuong_doi, tuyet_doi = _duong_dan_moi(ten_goc, thu_muc)
    with open(tuyet_doi, "wb") as f:
        f.write(du_lieu)
    return tuong_doi, len(du_lieu)


# ---------------------------------------------------------------------------
# ĐỊNH VỊ
# ---------------------------------------------------------------------------

def khoang_cach_m(lat1, lng1, lat2, lng2) -> float:
    """Haversine, trả về mét."""
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def diem_gan_nhat(lat: float, lng: float):
    """Trả về (DiemChamCong|None, khoảng cách mét, có trong phạm vi không)."""
    diems = DiemChamCong.query.filter_by(dang_hoat_dong=True).all()
    if not diems:
        return None, None, True  # chưa cấu hình điểm nào thì không chặn
    gan_nhat, kc_min = None, None
    for d in diems:
        kc = khoang_cach_m(lat, lng, d.lat, d.lng)
        if kc_min is None or kc < kc_min:
            gan_nhat, kc_min = d, kc
    return gan_nhat, kc_min, kc_min <= gan_nhat.ban_kinh_m


def trung_toa_do_dang_ngo(nguoi_dung_id: int, lat: float, lng: float, so_ngay: int = 5) -> bool:
    """Cờ nghi ngờ: toạ độ trùng tới 6 chữ số thập phân nhiều ngày liên tiếp.

    GPS thật gần như không bao giờ ra kết quả giống hệt nhau; trùng khít
    thường là toạ độ do app fake GPS cắm cứng.
    """
    truoc = (
        ChamCong.query.filter(
            ChamCong.nguoi_dung_id == nguoi_dung_id,
            ChamCong.lat_vao.isnot(None),
            ChamCong.ngay >= ngay_vn_hien_tai() - timedelta(days=so_ngay * 2),
        )
        .order_by(ChamCong.ngay.desc())
        .limit(so_ngay)
        .all()
    )
    if len(truoc) < 2:
        return False
    return all(
        round(c.lat_vao, 6) == round(lat, 6) and round(c.lng_vao, 6) == round(lng, 6)
        for c in truoc[:2]
    )


# ---------------------------------------------------------------------------
# GIỜ LÀM VIỆC
# ---------------------------------------------------------------------------

def tinh_di_tre(gio: datetime, gio_chuan: tuple[int, int] | None = None,
                phut_tre_cho_phep: int | None = None) -> tuple[bool, int]:
    """So trễ theo PHÚT (bỏ giây) — đúng như giờ HH:MM hiển thị cho người
    dùng. Trước đây so cả giây nên chấm 08:05:30 (hiện là 08:05) vẫn bị
    tính "trễ 0 phút" so với mốc 08:05:00, vô lý với người xem."""
    gio = gio.replace(second=0, microsecond=0)
    h, m = gio_chuan or current_app.config["GIO_VAO"]
    chuan = gio.replace(hour=h, minute=m)
    phut = (phut_tre_cho_phep if phut_tre_cho_phep is not None
           else current_app.config["PHUT_TRE_CHO_PHEP"])
    han_mem = chuan + timedelta(minutes=phut)
    if gio <= han_mem:
        return False, 0
    return True, int((gio - chuan).total_seconds() // 60)


def tinh_ve_som(gio: datetime, gio_chuan: tuple[int, int] | None = None) -> tuple[bool, int]:
    """So về sớm theo PHÚT (bỏ giây), cùng quy tắc với tinh_di_tre — tránh
    trường hợp "về sớm 0 phút" (VD ra lúc 17:29:40, hiện là 17:29)."""
    gio = gio.replace(second=0, microsecond=0)
    h, m = gio_chuan or current_app.config["GIO_RA"]
    chuan = gio.replace(hour=h, minute=m)
    if gio >= chuan:
        return False, 0
    return True, int((chuan - gio).total_seconds() // 60)


def tinh_lai_tre_som(cc: "ChamCong"):
    """Tính lại đi trễ/về sớm cho 1 bản ghi chấm công ĐÃ CÓ, theo đúng quy
    tắc hiện hành (kể cả nghỉ phép nửa ngày) — dùng để vá dữ liệu cũ chấm
    công trước khi có/đổi quy tắc này. Sửa thẳng lên object, không tự
    commit."""
    if cc.gio_vao:
        if co_nghi_phep_buoi(cc.nguoi_dung_id, cc.ngay, BuoiNghi.SANG):
            cc.di_tre, cc.so_phut_tre = tinh_di_tre(
                cc.gio_vao, current_app.config["GIO_BAT_DAU_CHIEU"],
                current_app.config["PHUT_TRE_CHO_PHEP_NUA_NGAY"])
        elif co_nghi_phep_buoi(cc.nguoi_dung_id, cc.ngay, BuoiNghi.CHIEU):
            cc.di_tre, cc.so_phut_tre = tinh_di_tre(
                cc.gio_vao, current_app.config["GIO_VAO"],
                current_app.config["PHUT_TRE_CHO_PHEP_NUA_NGAY"])
        else:
            cc.di_tre, cc.so_phut_tre = tinh_di_tre(cc.gio_vao, ca_lam_viec(cc.nguoi_dung_id, cc.ngay)[0])

    if cc.gio_ra:
        if co_nghi_phep_buoi(cc.nguoi_dung_id, cc.ngay, BuoiNghi.CHIEU):
            cc.ve_som, cc.so_phut_som = tinh_ve_som(
                cc.gio_ra, current_app.config["GIO_KET_THUC_SANG"])
        else:
            cc.ve_som, cc.so_phut_som = tinh_ve_som(cc.gio_ra, ca_lam_viec(cc.nguoi_dung_id, cc.ngay)[1])

    danh_dau_tre_som_co_phep(cc)


def gio_cong_trong_ngay(cc: "ChamCong") -> float:
    """Tính số công (0 / 0.5 / 1) của 1 lần chấm công — CHỈ dựa theo giờ
    vào/ra thực tế cắt theo ranh giới trưa, không liên quan gì tới nghỉ
    phép (nghỉ phép không được cộng thêm công, đúng theo yêu cầu "công chỉ
    tính khi chấm công tại địa điểm").

    Phải THẬT SỰ có làm trong buổi đó (ít nhất PHUT_TOI_THIEU_BUOI phút):
    - Buổi sáng: chấm vào trước giờ kết thúc sáng − 30 phút (VD trước 11:00).
    - Buổi chiều: chấm ra sau giờ bắt đầu chiều + 30 phút (VD sau 13:30).
    VD công ty cho nghỉ chiều, về lúc 13:00 -> chỉ 0,5 công (trước đây
    về sau 11:30 là tính cả buổi chiều, sai). Quên chấm ra mà có vào buổi
    sáng -> 0,5 công. 30 phút đệm để chấm lệch vài giây quanh 13:00 không
    bị tính nhầm thành có làm chiều.
    """
    if not cc.gio_vao:
        return 0.0
    h_sang, m_sang = current_app.config["GIO_KET_THUC_SANG"]
    h_chieu, m_chieu = current_app.config["GIO_BAT_DAU_CHIEU"]
    moc_ket_thuc_sang = cc.gio_vao.replace(hour=h_sang, minute=m_sang, second=0, microsecond=0)
    moc_bat_dau_chieu = cc.gio_vao.replace(hour=h_chieu, minute=m_chieu, second=0, microsecond=0)
    dem = timedelta(minutes=PHUT_TOI_THIEU_BUOI)

    co_lam_sang = cc.gio_vao < moc_ket_thuc_sang - dem
    co_lam_chieu = bool(cc.gio_ra) and cc.gio_ra > moc_bat_dau_chieu + dem
    return (0.5 if co_lam_sang else 0.0) + (0.5 if co_lam_chieu else 0.0)


PHUT_TOI_THIEU_BUOI = 30  # phải làm ít nhất chừng này phút trong buổi mới tính nửa công


# ---------------------------------------------------------------------------
# MÃ CÔNG VIỆC
# ---------------------------------------------------------------------------

def gan_ma(viec: CongViec):
    """Mã sinh từ khoá chính Postgres -> không bao giờ trùng, không cần đếm."""
    viec.ma = f"V{viec.id + current_app.config['TASK_CODE_OFFSET']}"


# ---------------------------------------------------------------------------
# KPI — thang 0-5 sao theo tiêu chí thái độ làm việc
# ---------------------------------------------------------------------------
NHAN_SAO = {
    0: "Không làm",
    1: "Làm cho có",
    2: "Có làm nhưng cần nhắc nhở",
    3: "Làm đầy đủ, có trách nhiệm",
    4: "Có tâm, nhiệt huyết",
    5: "Chủ động, sáng tạo, vượt mong đợi",
}

GIA_HAN_LAM_LAI = timedelta(hours=3)  # cộng thêm kể từ lúc sếp bấm "Yêu cầu làm lại"


def het_ngay_lam_viec_ke_tiep(tu: datetime) -> datetime:
    """Giờ tan làm của ngày làm việc đầu tiên sau ngày `tu`."""
    ngay = tu.date() + timedelta(days=1)
    for _ in range(30):
        if not la_ngay_nghi(ngay):
            break
        ngay += timedelta(days=1)
    h, m = current_app.config["GIO_RA"]
    return datetime.combine(ngay, datetime.min.time()).replace(hour=h, minute=m)


def _han_hieu_luc(v: CongViec) -> datetime | None:
    """Hạn dùng để xét quá hạn khi tính KPI.

    Mặc định là hạn gốc (v.han). Mỗi lần sếp yêu cầu làm lại trong lúc việc
    đã quá hạn gốc (đã nộp, đang chờ duyệt, nhưng trễ), nhân viên được cộng
    thêm GIA_HAN_LAM_LAI kể từ đúng lúc sếp bấm "Yêu cầu làm lại" — nếu vẫn
    tính theo hạn cũ thì coi như họ không còn chút thời gian nào để sửa lại.
    Nhiều lần làm lại liên tiếp thì cộng dồn theo từng lần.

    Bot trả lại (ảnh mờ, tệp hỏng): được tới hết ngày làm việc kế tiếp, vì
    bot chấm cả buổi tối — cộng 3 tiếng thì nhân viên chưa kịp thấy tin.
    """
    if not v.han:
        return None
    han = v.han
    for dg in v.danh_gia:
        if dg.ket_qua == "lam_lai" and dg.boi_ai:
            han = max(han, het_ngay_lam_viec_ke_tiep(dg.tao_luc))
        elif dg.ket_qua == "lam_lai" and dg.tao_luc > han:
            han = dg.tao_luc + GIA_HAN_LAM_LAI
    return han


def nhan_theo_sao(sao_tb: float | None) -> str:
    if sao_tb is None:
        return "— Chưa có dữ liệu"
    muc = min(5, max(0, math.floor(sao_tb + 0.5)))
    return f"{muc}★ {NHAN_SAO[muc]}"


def tinh_kpi(tu_ngay: date, den_ngay: date, nguoi_dung_id: int | None = None) -> list[dict]:
    """Tính KPI trong khoảng ngày [tu_ngay, den_ngay].

    - Việc đã Hoàn thành: tính theo ngày hoàn thành (hoan_thanh_luc) nằm
      trong khoảng, dùng đúng số sao sếp đã chấm.
    - Việc chưa xong (mới/đang làm/làm lại/chờ duyệt): tính theo hạn (han)
      nằm trong khoảng — để bắt được cả việc quá hạn mà chưa nộp gì.
    - Quá hạn hiệu lực mà chưa nộp gì lại (moi/dang_lam/lam_lai) -> tự động 0★.
    - Đang Chờ duyệt (đã nộp, sếp chưa xem) -> không tự chấm dù có quá hạn
      hay không, để sếp vào đánh giá tay.
    """
    dau = datetime.combine(tu_ngay, datetime.min.time())
    cuoi = datetime.combine(den_ngay, datetime.max.time())
    bay_gio = gio_vn_hien_tai()

    q_xong = CongViec.query.join(
        NguoiDung, CongViec.nguoi_nhan_id == NguoiDung.id
    ).filter(
        NguoiDung.vai_tro.notin_((VaiTro.ADMIN, VaiTro.SEP)),
        CongViec.trang_thai == TrangThai.HOAN_THANH,
        CongViec.hoan_thanh_luc.isnot(None),
        CongViec.hoan_thanh_luc >= dau,
        CongViec.hoan_thanh_luc <= cuoi,
    )
    q_con_lai = CongViec.query.join(
        NguoiDung, CongViec.nguoi_nhan_id == NguoiDung.id
    ).filter(
        NguoiDung.vai_tro.notin_((VaiTro.ADMIN, VaiTro.SEP)),
        CongViec.han.isnot(None),
        CongViec.han >= dau,
        CongViec.han <= cuoi,
        CongViec.trang_thai.notin_((TrangThai.HOAN_THANH, TrangThai.HUY, TrangThai.XEP_HANG)),
    )
    if nguoi_dung_id:
        q_xong = q_xong.filter(CongViec.nguoi_nhan_id == nguoi_dung_id)
        q_con_lai = q_con_lai.filter(CongViec.nguoi_nhan_id == nguoi_dung_id)

    viecs = {v.id: v for v in q_xong.all()}
    for v in q_con_lai.all():
        viecs.setdefault(v.id, v)

    bang: dict[int, dict] = {}
    for v in viecs.values():
        o = bang.setdefault(
            v.nguoi_nhan_id,
            {
                "nguoi_dung_id": v.nguoi_nhan_id,
                "ho_ten": v.nguoi_nhan.ho_ten,
                "ma_dinh_danh": v.nguoi_nhan.ma_dinh_danh,
                "tong_viec": 0, "da_danh_gia": 0, "cho_duyet": 0, "dang_lam": 0,
                "tong_sao": 0,
            },
        )
        o["tong_viec"] += 1

        if v.trang_thai == TrangThai.HOAN_THANH:
            if v.so_sao_cuoi is not None:
                o["da_danh_gia"] += 1
                o["tong_sao"] += v.so_sao_cuoi
            continue

        if v.trang_thai == TrangThai.CHO_DUYET:
            o["cho_duyet"] += 1
            continue

        # còn lại: moi / dang_lam / lam_lai
        han = _han_hieu_luc(v)
        if han and bay_gio > han:
            o["da_danh_gia"] += 1
            o["tong_sao"] += 0
        else:
            o["dang_lam"] += 1

    ds = []
    for o in bang.values():
        o["sao_tb"] = round(o["tong_sao"] / o["da_danh_gia"], 2) if o["da_danh_gia"] else None
        o["xep_loai"] = nhan_theo_sao(o["sao_tb"])
        ds.append(o)
    ds.sort(key=lambda x: (x["sao_tb"] is None, -(x["sao_tb"] or 0)))
    for i, o in enumerate(ds, 1):
        o["hang"] = i
    return ds


# ---------------------------------------------------------------------------
# TỰ ĐỘNG ĐÓNG VIỆC QUÁ HẠN
# ---------------------------------------------------------------------------

def bao_tu_dong_dong(viec: CongViec):
    nd_nv = (
        f"🔒 Công việc đã tự động đóng do quá hạn không nộp đối chứng\n\n"
        f"[{viec.ma}] {viec.tieu_de}\n"
        f"Kết quả: 0★ — Không làm\n\n"
        f"Nếu bạn vẫn làm xong việc này, hãy báo {viec.nguoi_giao.ho_ten} (người giao) "
        f"mở lại việc để nộp đối chứng và được chấm lại sao.\n{viec.link}"
    )
    gui_cho_nhan_vien(viec.nguoi_nhan, nd_nv, viec)

    nd_ql = (
        f"🔴 Việc tự động đóng 0★ — quá hạn không làm\n\n"
        f"[{viec.ma}] {viec.tieu_de}\n"
        f"Người thực hiện: {viec.nguoi_nhan.ho_ten} ({viec.nguoi_nhan.ma_dinh_danh})\n"
        f"Người giao: {viec.nguoi_giao.ho_ten}\n"
        f"Hạn: {_han_str(viec)}\n\n"
        f"{viec.link}"
    )
    gui_nhom_ql(nd_ql, viec)


def dong_cac_viec_qua_han() -> list[CongViec]:
    """Tự động đóng + chấm 0★ các việc đã quá hạn hiệu lực mà chưa nộp đối
    chứng (mới/đang làm/làm lại — không đụng tới việc đang Chờ duyệt, luôn
    để sếp tự chấm). Gọi hàm này ở nhiều điểm (mỗi lần tải trang liên quan
    tới công việc, và cả qua cron) để việc được đóng gần như ngay khi quá hạn.
    """
    if la_hom_nay_nghi():
        return []
    bay_gio = gio_vn_hien_tai()
    ung_vien = CongViec.query.filter(
        CongViec.trang_thai.in_(TrangThai.CHUA_XONG),
        CongViec.han.isnot(None),
        CongViec.han < bay_gio,
    ).all()

    da_dong = []
    for v in ung_vien:
        han = _han_hieu_luc(v)
        if han and bay_gio > han:
            v.trang_thai = TrangThai.HOAN_THANH
            v.so_sao_cuoi = 0
            v.hoan_thanh_luc = bay_gio
            db.session.add(DanhGia(
                cong_viec_id=v.id, nguoi_danh_gia_id=v.nguoi_giao_id,
                lan_gui=v.lan_gui, ket_qua="dat", so_sao=0,
                ghi_chu="Hệ thống tự động đóng: quá hạn mà không nộp đối chứng.",
            ))
            da_dong.append(v)

    if da_dong:
        db.session.commit()
        for v in da_dong:
            bao_tu_dong_dong(v)
        db.session.commit()  # lưu log zalo

    return da_dong


def dong_cac_viec_qua_han_khong_cho() -> list[CongViec]:
    """Bản KHÔNG CHỜ của dong_cac_viec_qua_han() — dùng gọi trong
    before_request mỗi lần tải trang (xem views/tasks.py). Việc vẫn được
    đóng + chấm 0★ ngay lập tức (chỉ ghi DB, rất nhanh); nhưng tin nhắn Zalo
    báo nhân viên/nhóm QL được đẩy sang 1 luồng nền riêng thay vì gọi ngay
    tại đây — tránh bắt người dùng đứng chờ tới 10-15 giây (timeout API
    Zalo) chỉ vì họ đang chuyển trang mà tình cờ có việc vừa quá hạn.

    Cron `dong-viec-qua-han` (chạy mỗi 5 phút) vẫn dùng hàm gốc ở trên —
    chạy nền sẵn, không ai phải chờ, nên không cần và không nên đổi.
    """
    if la_hom_nay_nghi():
        return []
    bay_gio = gio_vn_hien_tai()
    ung_vien = CongViec.query.filter(
        CongViec.trang_thai.in_(TrangThai.CHUA_XONG),
        CongViec.han.isnot(None),
        CongViec.han < bay_gio,
    ).all()

    da_dong = []
    for v in ung_vien:
        han = _han_hieu_luc(v)
        if han and bay_gio > han:
            v.trang_thai = TrangThai.HOAN_THANH
            v.so_sao_cuoi = 0
            v.hoan_thanh_luc = bay_gio
            db.session.add(DanhGia(
                cong_viec_id=v.id, nguoi_danh_gia_id=v.nguoi_giao_id,
                lan_gui=v.lan_gui, ket_qua="dat", so_sao=0,
                ghi_chu="Hệ thống tự động đóng: quá hạn mà không nộp đối chứng.",
            ))
            da_dong.append(v)

    if not da_dong:
        return []
    db.session.commit()

    da_dong_id = [v.id for v in da_dong]
    app = current_app._get_current_object()

    def _gui_thong_bao_nen():
        with app.app_context():
            for vid in da_dong_id:
                v = db.session.get(CongViec, vid)
                if v:
                    bao_tu_dong_dong(v)
            db.session.commit()

    threading.Thread(target=_gui_thong_bao_nen, daemon=True).start()
    return da_dong


def go_lien_ket_log_zalo_cho_viec(viec: CongViec):
    """Gỡ liên kết log Zalo khỏi 1 công việc trước khi xoá vĩnh viễn công
    việc đó — Postgres chặn xoá nếu còn log tham chiếu qua khoá ngoại
    cong_viec_id. Giữ nguyên log để tra cứu, chỉ gỡ liên kết."""
    for lz in LogZalo.query.filter_by(cong_viec_id=viec.id).all():
        lz.cong_viec_id = None


def xoa_file_dinh_kem(viec: CongViec):
    """Xoá vật lý các tệp đối chứng + ảnh yêu cầu của 1 công việc trên ổ
    đĩa, gọi trước khi xoá bản ghi CongViec để không để lại file mồ côi."""
    for d in list(viec.dinh_kem) + list(viec.anh_yeu_cau):
        duong_dan = os.path.join(current_app.config["UPLOAD_ROOT"], *d.duong_dan.split("/"))
        try:
            os.remove(duong_dan)
        except OSError:
            pass


def dat_anh_dai_dien(nd: NguoiDung, file_storage) -> str | None:
    """Lưu ảnh đại diện mới cho nd (xoá file cũ trên đĩa). file_storage=None
    thì bỏ ảnh (về chữ cái đầu tên). Trả về thông báo lỗi nếu có."""
    if file_storage is not None:
        if phan_loai(file_storage.filename, file_storage.mimetype) != LoaiDinhKem.ANH:
            return "Tệp vừa chọn không phải ảnh."
        duong_dan_moi, _ = luu_file(file_storage, "anh-dai-dien")
    else:
        duong_dan_moi = None
    if nd.anh_dai_dien:
        try:
            os.remove(os.path.join(current_app.config["UPLOAD_ROOT"], *nd.anh_dai_dien.split("/")))
        except OSError:
            pass
    nd.anh_dai_dien = duong_dan_moi
    return None


def xoa_file_ho_so(h) -> None:
    """Xoá file vật lý của 1 HoSoNhanVien (không xoá dòng DB)."""
    duong_dan = os.path.join(current_app.config["UPLOAD_ROOT"], *h.duong_dan.split("/"))
    try:
        os.remove(duong_dan)
    except OSError:
        pass


def _xoa_file_tuong_doi(duong_dan: str | None) -> None:
    """Xoá 1 file theo đường dẫn tương đối so với UPLOAD_ROOT (bỏ qua nếu trống/không còn)."""
    if not duong_dan:
        return
    try:
        os.remove(os.path.join(current_app.config["UPLOAD_ROOT"], *duong_dan.split("/")))
    except OSError:
        pass


def xoa_toan_bo_du_lieu_nhan_vien(nd: NguoiDung, admin_thuc_hien: NguoiDung):
    """Xoá vĩnh viễn 1 nhân viên và TOÀN BỘ dữ liệu gắn với chính họ —
    không thể khôi phục. Chỉ gọi từ route đã tự kiểm tra quyền Admin thuần.

    - Việc họ NHẬN: xoá hẳn, kèm file đính kèm vật lý và đánh giá đi theo
      (đã cascade sẵn qua quan hệ CongViec.dinh_kem / CongViec.danh_gia).
    - Việc họ từng GIAO cho người khác: KHÔNG xoá (sẽ mất lịch sử của
      người nhận việc, không liên quan gì tới người bị xoá) — chỉ đổi
      người giao thành admin đang thực hiện xoá, kèm ghi chú.
    - Đánh giá họ từng chấm cho việc người khác: giữ lại, đổi người
      đánh giá thành admin đang thực hiện xoá.
    - Chấm công, xin nghỉ (kèm ảnh minh chứng vật lý): xoá hẳn — dữ liệu
      của riêng họ.
    - Log Zalo gắn với họ: gỡ liên kết (giữ log để tra cứu, không xoá).
    """
    from models import XinNghi

    for v in CongViec.query.filter_by(nguoi_nhan_id=nd.id).all():
        xoa_file_dinh_kem(v)
        go_lien_ket_log_zalo_cho_viec(v)
        db.session.delete(v)

    for v in CongViec.query.filter_by(nguoi_giao_id=nd.id).all():
        v.nguoi_giao_id = admin_thuc_hien.id
        v.mo_ta = (v.mo_ta or "") + (
            f"\n\n[Người giao gốc {nd.ho_ten} ({nd.ma_dinh_danh}) đã bị xoá tài "
            f"khoản — chuyển người giao sang {admin_thuc_hien.ho_ten}]"
        )

    for dg in DanhGia.query.filter_by(nguoi_danh_gia_id=nd.id).all():
        dg.nguoi_danh_gia_id = admin_thuc_hien.id

    for cc in ChamCong.query.filter_by(nguoi_dung_id=nd.id).all():
        db.session.delete(cc)

    for x in XinNghi.query.filter_by(nguoi_dung_id=nd.id).all():
        _xoa_file_tuong_doi(x.anh_minh_chung)
        db.session.delete(x)
    # Đơn nghỉ của người KHÁC có bàn giao việc cho người này: gỡ tên.
    for x in XinNghi.query.filter_by(ban_giao_cho_id=nd.id).all():
        x.ban_giao_cho_id = None

    from models import DeXuat, DinhKem, DinhKemDeXuat, GoiHang, TroLySuDung
    # File người này tải lên trong việc của người KHÁC: giữ file, đổi người
    # tải thành admin (cột không cho để trống).
    for d in DinhKem.query.filter_by(nguoi_tai_len_id=nd.id).all():
        d.nguoi_tai_len_id = admin_thuc_hien.id

    # Đề xuất người này GỬI: xoá hẳn kèm PDF, chữ ký, file đính kèm.
    for dx in DeXuat.query.filter_by(nguoi_de_xuat_id=nd.id).all():
        for d in dx.dinh_kem:
            _xoa_file_tuong_doi(d.duong_dan)
        _xoa_file_tuong_doi(dx.duong_dan_pdf)
        _xoa_file_tuong_doi(dx.duong_dan_chu_ky_de_xuat)
        _xoa_file_tuong_doi(dx.duong_dan_chu_ky_duyet)
        db.session.delete(dx)
    # Đề xuất người này DUYỆT cho người khác / file họ đính kèm lúc duyệt:
    # giữ nguyên (PDF đã in chữ ký), chỉ chuyển liên kết sang admin.
    for dx in DeXuat.query.filter_by(nguoi_duyet_id=nd.id).all():
        dx.nguoi_duyet_id = admin_thuc_hien.id
    for d in DinhKemDeXuat.query.filter_by(nguoi_tai_len_id=nd.id).all():
        d.nguoi_tai_len_id = admin_thuc_hien.id

    # Biên bản phạt: của người này (bị lập) -> xoá kèm PDF/chữ ký/bằng chứng;
    # do người này lập / xử lý cho người khác -> giữ, chuyển sang admin.
    from models import BienBanPhat
    for bb in BienBanPhat.query.filter_by(nguoi_vi_pham_id=nd.id).all():
        for p in [bb.duong_dan_pdf, bb.chu_ky_lap, bb.chu_ky_nv] + [d.duong_dan for d in bb.dinh_kem]:
            _xoa_file_tuong_doi(p)
        db.session.delete(bb)
    for bb in BienBanPhat.query.filter_by(nguoi_lap_id=nd.id).all():
        bb.nguoi_lap_id = admin_thuc_hien.id
    for bb in BienBanPhat.query.filter_by(xu_ly_boi_id=nd.id).all():
        bb.xu_ly_boi_id = admin_thuc_hien.id

    # Lịch sử đóng gói của người này: xoá kèm ảnh.
    for g in GoiHang.query.filter_by(nguoi_goi_id=nd.id).all():
        for a in g.anh:
            _xoa_file_tuong_doi(a.duong_dan)
        db.session.delete(g)

    # Phiếu thanh toán công nợ người này khai báo: giữ (chứng từ tiền của
    # khách), chuyển người khai báo sang admin.
    from models import ThanhToanCongNo
    for cn in ThanhToanCongNo.query.filter_by(nguoi_tao_id=nd.id).all():
        cn.nguoi_tao_id = admin_thuc_hien.id
        cn.lich_su = ((cn.lich_su + "\n") if cn.lich_su else "") + \
            f"Người khai báo gốc: {nd.ho_ten} ({nd.ma_dinh_danh}) — tài khoản đã bị xoá"

    # Thông báo người này đăng: giữ, chuyển người đăng sang admin.
    for tb in ThongBao.query.filter_by(nguoi_dang_id=nd.id).all():
        tb.nguoi_dang_id = admin_thuc_hien.id

    TroLySuDung.query.filter_by(nguoi_dung_id=nd.id).delete(synchronize_session=False)

    for lz in LogZalo.query.filter_by(nguoi_dung_id=nd.id).all():
        lz.nguoi_dung_id = None

    # Giấy tờ nhân sự: xoá file vật lý (dòng DB tự xoá theo cascade của
    # NguoiDung.ho_so); file người này từng tải lên cho người KHÁC thì giữ,
    # chỉ gỡ tên người tải.
    from models import HoSoNhanVien
    for h in list(nd.ho_so):
        xoa_file_ho_so(h)
    nd.bo_phan_phu = []
    dat_anh_dai_dien(nd, None)
    for h in HoSoNhanVien.query.filter(HoSoNhanVien.nguoi_tai_len_id == nd.id,
                                       HoSoNhanVien.nguoi_dung_id != nd.id).all():
        h.nguoi_tai_len_id = None

    db.session.delete(nd)


# ---------------------------------------------------------------------------
# XUẤT EXCEL
# ---------------------------------------------------------------------------
_NEN_TIEU_DE = PatternFill("solid", fgColor="111111")
_CHU_TIEU_DE = Font(bold=True, color="FFFFFF")
_GIUA = Alignment(horizontal="center")


def _ke_tieu_de(ws, do_rong: list[int]):
    for cell in ws[1]:
        cell.font = _CHU_TIEU_DE
        cell.fill = _NEN_TIEU_DE
        cell.alignment = _GIUA
    for i, w in enumerate(do_rong, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w


def xuat_excel_bang_cong(thang: str, ban_ghi: list, don_nghi: list, tong: list) -> BytesIO:
    """Xuất bảng công ra file Excel — 3 sheet: Tổng hợp, Chi tiết chấm công,
    và Nghỉ phép trong tháng."""
    wb = Workbook()

    ws1 = wb.active
    ws1.title = "Tổng hợp"
    ws1.append(["Mã NV", "Họ tên", "Ngày công", "Trễ (không phép)", "Về sớm (không phép)", "Nghỉ phép", "Không phép", "Công tác", "Tăng ca (giờ)"])
    for o in tong:
        ws1.append([o["ma"], o["ho_ten"], o["so_ngay"], o["tre"], o["som"], o["nghi_phep"], o["khong_phep"],
                    o.get("cong_tac", 0), o.get("tang_ca", 0)])
    _ke_tieu_de(ws1, [10, 26, 11, 16, 18, 11, 11, 10, 13])

    ws2 = wb.create_sheet("Chi tiết chấm công")
    ws2.append(["Ngày", "Mã NV", "Họ tên", "Giờ vào", "Giờ ra", "Điểm chấm công",
               "Đi trễ (phút)", "Về sớm (phút)", "Nghỉ không phép", "Nghi fake GPS"])
    for c in ban_ghi:
        ws2.append([
            c.ngay.strftime("%d/%m/%Y"),
            c.nguoi_dung.ma_dinh_danh,
            c.nguoi_dung.ho_ten,
            c.gio_vao.strftime("%H:%M") if c.gio_vao else "",
            c.gio_ra.strftime("%H:%M") if c.gio_ra else "",
            c.diem_vao.ten if c.diem_vao else "",
            c.so_phut_tre if c.di_tre else "",
            c.so_phut_som if c.ve_som else "",
            "Có" if c.nghi_khong_phep else "",
            "Có" if c.nghi_ngo else "",
        ])
    _ke_tieu_de(ws2, [12, 10, 26, 10, 10, 22, 14, 14, 15, 14])

    ws3 = wb.create_sheet("Nghỉ phép")
    ws3.append(["Ngày", "Mã NV", "Họ tên", "Buổi", "Ghi chú"])
    for x in don_nghi:
        ws3.append([
            x.ngay.strftime("%d/%m/%Y"),
            x.nguoi_dung.ma_dinh_danh,
            x.nguoi_dung.ho_ten,
            x.ten_buoi,
            x.ghi_chu or "",
        ])
    _ke_tieu_de(ws3, [12, 10, 26, 12, 30])

    dem = BytesIO()
    wb.save(dem)
    dem.seek(0)
    return dem


def xuat_excel_tro_ly_su_dung(thang: str, chi_tiet: list, tong: list) -> BytesIO:
    """Xuất thống kê sử dụng Trợ lý AI ra file Excel — 2 sheet: Tổng hợp
    theo người (cả tháng) và Chi tiết theo từng ngày."""
    wb = Workbook()

    ws1 = wb.active
    ws1.title = "Tổng hợp"
    ws1.append(["Mã NV", "Họ tên", "Vai trò", "Tổng số câu hỏi", "Tổng số token"])
    for o in tong:
        ws1.append([o["ma"], o["ho_ten"], o["vai_tro"], o["so_cau_hoi"], o["so_token"]])
    _ke_tieu_de(ws1, [10, 26, 18, 16, 16])

    ws2 = wb.create_sheet("Chi tiết theo ngày")
    ws2.append(["Ngày", "Mã NV", "Họ tên", "Vai trò", "Số câu hỏi", "Số token"])
    for su_dung in chi_tiet:
        ws2.append([
            su_dung.ngay.strftime("%d/%m/%Y"),
            su_dung.nguoi_dung.ma_dinh_danh,
            su_dung.nguoi_dung.ho_ten,
            su_dung.nguoi_dung.ten_vai_tro,
            su_dung.so_cau_hoi,
            su_dung.so_token,
        ])
    _ke_tieu_de(ws2, [12, 10, 26, 18, 12, 12])

    dem = BytesIO()
    wb.save(dem)
    dem.seek(0)
    return dem


# ---------------------------------------------------------------------------
# CẤU HÌNH HỆ THỐNG (key-value đơn giản)
# ---------------------------------------------------------------------------

def lay_cai_dat(khoa: str, mac_dinh: str | None = None) -> str | None:
    from models import CaiDat
    cd = db.session.get(CaiDat, khoa)
    return cd.gia_tri if cd and cd.gia_tri else mac_dinh


def dat_cai_dat(khoa: str, gia_tri: str):
    from models import CaiDat
    cd = db.session.get(CaiDat, khoa)
    if not cd:
        cd = CaiDat(khoa=khoa)
        db.session.add(cd)
    cd.gia_tri = gia_tri


def la_ngay_nghi(ngay: date) -> bool:
    """True nếu 'ngay' là ngày nghỉ công ty — Chủ nhật (nếu bật cài đặt
    NGHI_CHU_NHAT, mặc định BẬT) hoặc trùng 1 ngày lễ đã khai báo trong
    NgayNghiLe. Dùng để: bỏ qua chấm công/nghỉ không phép, chặn giao việc
    có hạn rơi đúng ngày này, và tạm ngưng mọi tin nhắc/bản tin Zalo tự
    động trong ngày."""
    from models import NgayNghiLe
    if ngay.weekday() == 6 and lay_cai_dat("NGHI_CHU_NHAT", "1") == "1":
        return True
    # Chỉ lễ nghỉ CẢ NGÀY; lễ nghỉ nửa buổi thì buổi còn lại vẫn đi làm.
    return db.session.query(NgayNghiLe.id).filter_by(ngay=ngay, buoi=BuoiNghi.CA_NGAY).first() is not None


def nghi_le_trong_ngay(ngay: date):
    """Ngày nghỉ lễ của công ty khai cho ngày này (cả ngày hoặc nửa buổi), hoặc None."""
    from models import NgayNghiLe
    return NgayNghiLe.query.filter_by(ngay=ngay).first()


def ly_do_khong_lam_don(ngay: date, buoi: str | None = None) -> str | None:
    """Ngày (và buổi) này công ty đã nghỉ thì không làm đơn xin nghỉ / đi
    trễ / về sớm / bổ sung công được — trả về câu báo lỗi, None nếu được.
    buoi = "sang"/"chieu": còn chặn khi công ty cho nghỉ đúng buổi đó."""
    thu = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ nhật"][ngay.weekday()]
    le = nghi_le_trong_ngay(ngay)
    if ngay.weekday() == 6 and lay_cai_dat("NGHI_CHU_NHAT", "1") == "1":
        return f"{ngay:%d/%m/%Y} là Chủ nhật — công ty nghỉ, không cần làm đơn."
    if le and le.buoi == BuoiNghi.CA_NGAY:
        return f"{thu} {ngay:%d/%m/%Y} là ngày nghỉ của công ty ({le.ten}) — không cần làm đơn."
    if le and buoi and le.buoi == buoi:
        return (f"{thu} {ngay:%d/%m/%Y} công ty đã cho nghỉ {le.ten_buoi.lower()} ({le.ten}) "
                f"— không cần làm đơn cho buổi này.")
    return None


def lich_nghi_cho_form(hom_nay: date) -> dict:
    """Dữ liệu cho form đơn từ chặn ngay ngày nghỉ trên trình duyệt:
    {"chu_nhat": bool, "ca_ngay": {iso: tên}, "nua_buoi": {iso: [buổi, tên]}}
    trong khoảng ±6 tháng quanh hôm nay."""
    from models import NgayNghiLe
    ds = NgayNghiLe.query.filter(NgayNghiLe.ngay >= hom_nay - timedelta(days=190),
                                 NgayNghiLe.ngay <= hom_nay + timedelta(days=190)).all()
    return {
        "chu_nhat": lay_cai_dat("NGHI_CHU_NHAT", "1") == "1",
        "ca_ngay": {n.ngay.isoformat(): n.ten for n in ds if n.buoi == BuoiNghi.CA_NGAY},
        "nua_buoi": {n.ngay.isoformat(): [n.buoi, n.ten] for n in ds if n.buoi != BuoiNghi.CA_NGAY},
    }


def cong_ty_nghi_buoi(ngay: date, buoi: str) -> bool:
    """Công ty cho nghỉ đúng buổi này (khai ở Ngày nghỉ: cả ngày hoặc buổi đó)."""
    le = nghi_le_trong_ngay(ngay)
    return bool(le and le.buoi in (buoi, BuoiNghi.CA_NGAY))


def la_hom_nay_nghi() -> bool:
    return la_ngay_nghi(ngay_vn_hien_tai())


# ---------------------------------------------------------------------------
# DỌN DẸP DỮ LIỆU CŨ — tách "--- Kết quả lần N ---" khỏi mô tả
# ---------------------------------------------------------------------------
_MAU_GHI_CHU_CU = re.compile(r"\n\n--- Kết quả lần (\d+) ---\n")


def tach_ghi_chu_nop_cu() -> tuple[int, int]:
    """Dọn dữ liệu cũ: trước đây khi nhân viên gửi đối chứng kèm ghi chú,
    hệ thống nối thẳng ghi chú đó vào CongViec.mo_ta (đánh dấu bằng
    "--- Kết quả lần N ---"), khiến mô tả gốc bị lẫn với ghi chú của từng
    lần nộp và ghi chú không hiện đúng chỗ "Lần nộp N" nữa.

    Hàm này quét mọi CongViec còn dính mẫu trên, tách từng đoạn ghi chú
    ra thành 1 dòng GhiChuNop riêng (đúng lan_gui), rồi cắt mô tả về lại
    đúng phần gốc (trước đoạn "--- Kết quả lần" đầu tiên).

    Chạy lại nhiều lần vẫn an toàn: đã tách rồi (đã có GhiChuNop cho đúng
    cong_viec_id + lan_gui) thì bỏ qua, không tạo trùng.

    Trả về (số CongViec đã xử lý, số GhiChuNop mới tạo).
    """
    so_viec_xu_ly = 0
    so_ghi_chu_tao = 0

    viecs = CongViec.query.filter(
        CongViec.mo_ta.ilike("%--- Kết quả lần%")
    ).all()

    for v in viecs:
        cac_phan = _MAU_GHI_CHU_CU.split(v.mo_ta or "")
        if len(cac_phan) < 3:
            continue  # có chữ "--- Kết quả lần" nhưng không đúng mẫu -> bỏ qua, an toàn

        mo_ta_goc = cac_phan[0].rstrip()
        da_dong_nao = False

        i = 1
        while i < len(cac_phan) - 1:
            lan = int(cac_phan[i])
            noi_dung = cac_phan[i + 1].rstrip("\n")
            i += 2

            if not noi_dung:
                continue
            da_ton_tai = GhiChuNop.query.filter_by(
                cong_viec_id=v.id, lan_gui=lan
            ).first()
            if da_ton_tai:
                continue

            db.session.add(GhiChuNop(
                cong_viec_id=v.id, lan_gui=lan, noi_dung=noi_dung,
                tao_luc=v.gui_doi_chung_luc or v.tao_luc,
            ))
            so_ghi_chu_tao += 1
            da_dong_nao = True

        if da_dong_nao:
            v.mo_ta = mo_ta_goc or None
            so_viec_xu_ly += 1

    db.session.commit()
    return so_viec_xu_ly, so_ghi_chu_tao

# ---------------------------------------------------------------------------
# BIÊN BẢN PHẠT
# ---------------------------------------------------------------------------

_CHU_SO = ["không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín"]


def _doc_ba_so(n: int, day_du: bool) -> str:
    tram, chuc, dv = n // 100, (n // 10) % 10, n % 10
    phan = []
    if day_du or tram:
        phan.append(f"{_CHU_SO[tram]} trăm")
    if chuc == 0:
        if dv and (day_du or tram):
            phan.append("lẻ")
    elif chuc == 1:
        phan.append("mười")
    else:
        phan.append(f"{_CHU_SO[chuc]} mươi")
    if dv:
        if dv == 1 and chuc > 1:
            phan.append("mốt")
        elif dv == 5 and chuc > 0:
            phan.append("lăm")
        elif dv == 4 and chuc > 1:
            phan.append("tư")
        else:
            phan.append(_CHU_SO[dv])
    return " ".join(phan)


def doc_so_tien(so: int) -> str:
    """12500000 -> "Mười hai triệu năm trăm nghìn đồng"."""
    so = int(so or 0)
    if so == 0:
        return "Không đồng"
    don_vi = ["", " nghìn", " triệu", " tỷ"]
    nhom = []
    while so > 0:
        nhom.append(so % 1000)
        so //= 1000
    phan = []
    for i in range(len(nhom) - 1, -1, -1):
        if nhom[i] == 0:
            continue
        dv = don_vi[i % 4] if i < 4 else don_vi[i % 3 + 1]
        phan.append(_doc_ba_so(nhom[i], day_du=(i != len(nhom) - 1)) + dv)
    chu = " ".join(phan).strip() + " đồng"
    return chu[0].upper() + chu[1:]


def dinh_dang_tien(so: int | None) -> str:
    return f"{int(so or 0):,} đ".replace(",", ".")


def tao_pdf_bien_ban(bb: "BienBanPhat") -> bytes:
    """Sinh (lại) PDF biên bản vi phạm — luôn đọc trạng thái hiện tại của bb
    (chờ ký / đã ký / NV không ký / đã huỷ) để PDF không lệch với DB."""
    from reportlab.lib.colors import HexColor
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Image as RLImage
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.platypus.flowables import HRFlowable

    from models import TrangThaiBienBan

    _dang_ky_font_unicode()

    VANG_DAM = HexColor("#8A6A1E")
    XAM = HexColor("#75746E")
    XAM_VIEN = HexColor("#E8E6E1")
    DEN = HexColor("#1C1C1A")
    XANH, XANH_NHAT = HexColor("#3F7D55"), HexColor("#EAF3EC")
    DO, DO_NHAT = HexColor("#B3402A"), HexColor("#FBECE8")
    CAM, CAM_NHAT = HexColor("#B3792A"), HexColor("#FBF2E8")

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=1.4 * cm, bottomMargin=1.4 * cm,
                            leftMargin=2.3 * cm, rightMargin=2.3 * cm,
                            title=f"Biên bản vi phạm {bb.so_bien_ban}")
    rong = A4[0] - 4.6 * cm

    k_qh = ParagraphStyle("qh", fontName="DejaVu-Bold", fontSize=13, alignment=TA_CENTER, leading=16)
    k_tn = ParagraphStyle("tn", fontName="DejaVu", fontSize=11.5, alignment=TA_CENTER, leading=15)
    k_td = ParagraphStyle("td", fontName="DejaVu-Bold", fontSize=16, leading=20, alignment=TA_CENTER, textColor=DEN,
                          spaceBefore=8, spaceAfter=4)
    k_so = ParagraphStyle("so", fontName="DejaVu", fontSize=10, alignment=TA_CENTER, textColor=XAM, spaceAfter=12)
    k_dm = ParagraphStyle("dm", fontName="DejaVu-Bold", fontSize=10.5, textColor=VANG_DAM, spaceBefore=12, spaceAfter=6)
    k_th = ParagraphStyle("th", fontName="DejaVu", fontSize=10.5, alignment=TA_JUSTIFY, leading=15,
                          spaceAfter=6, textColor=DEN)
    k_nhan = ParagraphStyle("nhan", fontName="DejaVu-Bold", fontSize=10, textColor=XAM)
    k_gt = ParagraphStyle("gt", fontName="DejaVu", fontSize=11, textColor=DEN, leading=14)
    k_phai = ParagraphStyle("phai", fontName="DejaVu", fontSize=10.5, alignment=TA_RIGHT, textColor=DEN)
    k_phai_dam = ParagraphStyle("phai_dam", fontName="DejaVu-Bold", fontSize=11, alignment=TA_RIGHT, textColor=DEN)
    k_phai_nho = ParagraphStyle("phai_nho", fontName="DejaVu", fontSize=9, alignment=TA_RIGHT, textColor=XAM)
    k_trai_dam = ParagraphStyle("trai_dam", fontName="DejaVu-Bold", fontSize=11, textColor=DEN)
    k_trai_nho = ParagraphStyle("trai_nho", fontName="DejaVu", fontSize=9, textColor=XAM)

    nv, nl = bb.nguoi_vi_pham, bb.nguoi_lap
    pdf = [
        Paragraph("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", k_qh),
        Paragraph("Độc lập - Tự do - Hạnh phúc", k_tn),
        HRFlowable(width="32%", thickness=1, color=DEN, hAlign="CENTER", spaceBefore=3, spaceAfter=6),
        Paragraph("BIÊN BẢN VI PHẠM", k_td),
        Paragraph(f"Số: {bb.so_bien_ban}", k_so),
        Paragraph(f"Hôm nay, lúc {bb.tao_luc:%H:%M} ngày {bb.tao_luc:%d/%m/%Y}, tại Công ty BRICON, "
                  f"chúng tôi lập biên bản về việc vi phạm nội quy của nhân viên dưới đây.", k_th),
    ]

    def _bang(hang):
        t = Table([[Paragraph(a, k_nhan), Paragraph(b, k_gt)] for a, b in hang],
                  colWidths=[rong * 0.3, rong * 0.7])
        t.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LINEBELOW", (0, 0), (-1, -2), 0.5, XAM_VIEN),
            ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ]))
        return t

    pdf.append(Paragraph("NGƯỜI LẬP BIÊN BẢN", k_dm))
    pdf.append(_bang([
        ("Họ và tên", _pdf_txt(nl.ho_ten)),
        ("Chức vụ", _pdf_txt(nl.chuc_vu.ten if nl.chuc_vu else nl.ten_vai_tro)),
    ]))
    pdf.append(Paragraph("NHÂN VIÊN VI PHẠM", k_dm))
    pdf.append(_bang([
        ("Họ và tên", _pdf_txt(nv.ho_ten)),
        ("Mã nhân viên", _pdf_txt(nv.ma_dinh_danh)),
        ("Chức vụ", _pdf_txt(nv.chuc_vu.ten if nv.chuc_vu else "—")),
        ("Bộ phận", _pdf_txt(nv.ten_cac_bo_phan or "—")),
    ]))
    pdf.append(Paragraph("NỘI DUNG VI PHẠM", k_dm))
    pdf.append(_bang([
        ("Lỗi vi phạm", f"<b>{_pdf_txt(bb.ten_loi)}</b>"),
        ("Ngày vi phạm", f"{bb.ngay_vi_pham:%d/%m/%Y}"),
    ]))
    pdf.append(Spacer(1, 6))
    pdf.append(Paragraph(f"<b>Diễn biến sự việc:</b> {_pdf_txt(bb.noi_dung)}", k_th))
    if bb.dinh_kem:
        pdf.append(Paragraph(f"<i>Kèm theo {len(bb.dinh_kem)} ảnh/tệp bằng chứng (lưu trên hệ thống BRICON WORK).</i>", k_th))

    pdf.append(Paragraph("HÌNH THỨC XỬ LÝ", k_dm))
    if bb.so_tien:
        pdf.append(Paragraph(f"Phạt tiền: <b>{dinh_dang_tien(bb.so_tien)}</b> "
                             f"(Bằng chữ: {doc_so_tien(bb.so_tien)}). Khoản phạt được trừ vào lương tháng.", k_th))
    else:
        pdf.append(Paragraph("Nhắc nhở, không phạt tiền.", k_th))

    pdf.append(Paragraph("Ý KIẾN CỦA NHÂN VIÊN", k_dm))
    if bb.trang_thai == TrangThaiBienBan.CHO_KY:
        mau, chu, dong1, dong2 = CAM_NHAT, CAM, "⏳ ĐANG CHỜ NHÂN VIÊN KÝ XÁC NHẬN", "Nhân viên chưa xem và ký biên bản."
    elif bb.trang_thai == TrangThaiBienBan.DA_KY:
        mau, chu, dong1 = XANH_NHAT, XANH, f"✓ NHÂN VIÊN ĐÃ KÝ XÁC NHẬN lúc {bb.ky_luc:%H:%M %d/%m/%Y}"
        dong2 = bb.y_kien_nv or "Không có ý kiến."
    elif bb.trang_thai == TrangThaiBienBan.KHONG_KY:
        mau, chu = CAM_NHAT, CAM
        dong1 = (f"NHÂN VIÊN KHÔNG KÝ — ghi nhận bởi {bb.xu_ly_boi.ho_ten if bb.xu_ly_boi else '—'} "
                 f"lúc {bb.xu_ly_luc:%H:%M %d/%m/%Y}" if bb.xu_ly_luc else "NHÂN VIÊN KHÔNG KÝ")
        dong2 = (bb.ly_do_xu_ly or "") + "\nBiên bản vẫn có hiệu lực."
    else:
        mau, chu = DO_NHAT, DO
        dong1 = (f"✗ BIÊN BẢN ĐÃ HUỶ — bởi {bb.xu_ly_boi.ho_ten if bb.xu_ly_boi else '—'}"
                 + (f" lúc {bb.xu_ly_luc:%H:%M %d/%m/%Y}" if bb.xu_ly_luc else ""))
        dong2 = "Lý do huỷ: " + (bb.ly_do_xu_ly or "—")
        if bb.y_kien_nv:
            dong2 += "\nÝ kiến nhân viên: " + bb.y_kien_nv
    k_o1 = ParagraphStyle("o1", fontName="DejaVu-Bold", fontSize=10, textColor=chu)
    k_o2 = ParagraphStyle("o2", fontName="DejaVu", fontSize=10, textColor=DEN, leading=14)
    o = Table([[[Paragraph(_pdf_txt(dong1), k_o1), Spacer(1, 4), Paragraph(_pdf_txt(dong2.strip()), k_o2)]]],
              colWidths=[rong])
    o.setStyle(TableStyle([
        ("BOX", (0, 0), (0, 0), 0.75, chu), ("BACKGROUND", (0, 0), (0, 0), mau),
        ("TOPPADDING", (0, 0), (0, 0), 8), ("BOTTOMPADDING", (0, 0), (0, 0), 8),
        ("LEFTPADDING", (0, 0), (0, 0), 10), ("RIGHTPADDING", (0, 0), (0, 0), 10),
    ]))
    pdf.append(o)
    pdf.append(Spacer(1, 10))

    def _anh_ky(duong_dan, can_phai=False):
        if not duong_dan:
            return Paragraph("(chưa ký)", k_phai_nho if can_phai else k_trai_nho)
        tuyet_doi = os.path.join(current_app.config["UPLOAD_ROOT"], *duong_dan.split("/"))
        try:
            with open(tuyet_doi, "rb") as f:
                anh = RLImage(BytesIO(f.read()))
        except OSError:
            return Paragraph("(không đọc được chữ ký)", k_phai_nho if can_phai else k_trai_nho)
        ti_le = min(1.0, (5.2 * cm) / anh.imageWidth)
        anh.drawWidth, anh.drawHeight = anh.imageWidth * ti_le, anh.imageHeight * ti_le
        if not can_phai:
            return anh
        bang = Table([[anh]], colWidths=[rong * 0.5])
        bang.setStyle(TableStyle([
            ("ALIGN", (0, 0), (0, 0), "RIGHT"), ("VALIGN", (0, 0), (0, 0), "TOP"),
            ("LEFTPADDING", (0, 0), (0, 0), 0), ("RIGHTPADDING", (0, 0), (0, 0), 0),
            ("TOPPADDING", (0, 0), (0, 0), 0), ("BOTTOMPADDING", (0, 0), (0, 0), 0),
        ]))
        return bang

    pdf.append(Paragraph(f"TP.HCM, ngày {bb.tao_luc:%d} tháng {bb.tao_luc:%m} năm {bb.tao_luc:%Y}", k_phai))
    pdf.append(Spacer(1, 4))
    o_lap = [Paragraph("NGƯỜI LẬP BIÊN BẢN", k_trai_dam), Paragraph("(ký, ghi rõ họ tên)", k_trai_nho),
             Spacer(1, 6), _anh_ky(bb.chu_ky_lap) if bb.chu_ky_lap
             else Paragraph("(lập theo lệnh trong nhóm Quản lý trên Zalo)", k_trai_nho), Paragraph(_pdf_txt(nl.ho_ten), k_trai_dam)]
    if bb.trang_thai == TrangThaiBienBan.KHONG_KY:
        anh_nv = Paragraph("(Nhân viên không ký)", k_phai_nho)
    else:
        anh_nv = _anh_ky(bb.chu_ky_nv, can_phai=True)
    o_nv = [Paragraph("NHÂN VIÊN VI PHẠM", k_phai_dam), Paragraph("(ký, ghi rõ họ tên)", k_phai_nho),
            Spacer(1, 6), anh_nv, Paragraph(_pdf_txt(nv.ho_ten), k_phai_dam)]
    bang_ky = Table([[o_lap, o_nv]], colWidths=[rong * 0.5, rong * 0.5])
    bang_ky.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    pdf.append(bang_ky)
    doc.build(pdf)
    return buf.getvalue()


def luu_pdf_bien_ban(pdf_bytes: bytes) -> str:
    tuong_doi, tuyet_doi = _duong_dan_moi("bien-ban.pdf", "bien-ban")
    with open(tuyet_doi, "wb") as f:
        f.write(pdf_bytes)
    return tuong_doi


def _link_bien_ban(bb) -> str:
    return f"{current_app.config['BASE_URL']}/bien-ban/{bb.id}"


def bao_bien_ban_moi(bb: "BienBanPhat"):
    """Báo vào nhóm Zalo của nhân viên bị lập biên bản, nhắc vào ký xác nhận."""
    tien = f"\nHình thức: phạt {dinh_dang_tien(bb.so_tien)}" if bb.so_tien else "\nHình thức: nhắc nhở"
    nd = (
        f"⚠️ BIÊN BẢN VI PHẠM {bb.so_bien_ban}\n\n"
        f"Nhân viên: {bb.nguoi_vi_pham.ho_ten}\n"
        f"Lỗi: {bb.ten_loi}\n"
        f"Ngày vi phạm: {bb.ngay_vi_pham:%d/%m/%Y}{tien}\n"
        f"Người lập: {bb.nguoi_lap.ho_ten}\n\n"
        f"Vui lòng vào xem và ký xác nhận (có thể ghi ý kiến giải trình):\n{_link_bien_ban(bb)}"
    )
    gui_cho_nhan_vien(bb.nguoi_vi_pham, nd)


def bao_bien_ban_da_ky(bb: "BienBanPhat"):
    """Báo cho người lập biết nhân viên đã ký."""
    y_kien = f"\nÝ kiến NV: {bb.y_kien_nv}" if bb.y_kien_nv else ""
    nd = (f"✅ {bb.nguoi_vi_pham.ho_ten} đã ký biên bản {bb.so_bien_ban} ({bb.ten_loi}){y_kien}\n"
          f"{_link_bien_ban(bb)}")
    if bb.nguoi_lap.zalo_group_id:
        gui_cho_nhan_vien(bb.nguoi_lap, nd)


def bao_bien_ban_xu_ly(bb: "BienBanPhat"):
    """Báo nhân viên khi biên bản bị huỷ hoặc được ghi nhận "không ký"."""
    from models import TrangThaiBienBan
    if bb.trang_thai == TrangThaiBienBan.DA_HUY:
        nd = f"🗑 Biên bản {bb.so_bien_ban} ({bb.ten_loi}) đã được HUỶ.\nLý do: {bb.ly_do_xu_ly or '—'}"
    else:
        nd = (f"📌 Biên bản {bb.so_bien_ban} ({bb.ten_loi}) được ghi nhận: nhân viên không ký. "
              f"Biên bản vẫn có hiệu lực.\n{_link_bien_ban(bb)}")
    gui_cho_nhan_vien(bb.nguoi_vi_pham, nd)


# ---------------------------------------------------------------------------
# VIỆC ĐỊNH KỲ — tự giao việc cố định hằng ngày theo chức vụ
# ---------------------------------------------------------------------------

def nguoi_giao_mac_dinh(nv: NguoiDung) -> NguoiDung | None:
    """Người đứng tên giao/duyệt việc định kỳ của nv: Quản lý bộ phận của nv
    (ưu tiên cùng bộ phận CHÍNH), không có thì Ban giám đốc, rồi Quản trị."""
    ds_ql = [q for q in NguoiDung.query.filter_by(vai_tro=VaiTro.QUAN_LY, dang_hoat_dong=True).all()
             if q.id != nv.id and q.cung_bo_phan(nv)]
    if ds_ql:
        ds_ql.sort(key=lambda q: (q.bo_phan_id != nv.bo_phan_id, q.id))
        return ds_ql[0]
    for vt in (VaiTro.SEP, VaiTro.ADMIN):
        q = (NguoiDung.query.filter_by(vai_tro=vt, dang_hoat_dong=True)
             .filter(NguoiDung.id != nv.id).order_by(NguoiDung.id).first())
        if q:
            return q
    return None


def mau_hop_nhan_vien(m, nv) -> bool:
    """Mẫu nhiệm vụ m có áp dụng cho nhân viên nv không: đúng giai đoạn
    (mẫu không ghi giai đoạn = mọi giai đoạn) và đúng mảng phụ trách (mẫu
    không ghi mảng, hoặc nhân viên chưa được phân mảng = nhận mọi mảng)."""
    if m.giai_doan and m.giai_doan != (nv.giai_doan or "chinh_thuc"):
        return False
    if m.mang and nv.ds_mang and m.mang.lower() not in {x.lower() for x in nv.ds_mang}:
        return False
    return True


def mo_ta_tu_mau(m) -> str | None:
    """Mô tả việc sinh từ mẫu: mô tả + kết quả cần đạt + minh chứng."""
    dong = [m.mo_ta] if m.mo_ta else []
    if m.ket_qua:
        dong.append(f"Kết quả cần đạt: {m.ket_qua}")
    if m.minh_chung:
        dong.append(f"Minh chứng: {m.minh_chung}")
    return "\n".join(dong) or None


def giao_viec_tu_mau(m, nv, han: datetime, nguoi_giao) -> "CongViec":
    """Giao ngay 1 việc từ mẫu (dùng cho mẫu có điều kiện — khi phát sinh
    lệnh pha, dự án…). Nguồn = Hằng ngày vì thuộc bộ nhiệm vụ của vị trí."""
    from models import NguonViec, TrangThai
    v = CongViec(tieu_de=m.tieu_de, mo_ta=mo_ta_tu_mau(m), han=han, do_uu_tien="thuong",
                 nguoi_giao_id=nguoi_giao.id, nguoi_nhan_id=nv.id, trang_thai=TrangThai.MOI,
                 viec_dinh_ky_id=m.id, nguon=NguonViec.HANG_NGAY)
    db.session.add(v)
    db.session.flush()
    gan_ma(v)
    return v


def tao_viec_dinh_ky(ngay: date | None = None, gui_zalo_bao: bool = True) -> dict:
    """Tạo việc định kỳ cho ngày `ngay` (mặc định hôm nay) — chạy bằng cron
    mỗi sáng. An toàn khi chạy lại nhiều lần: việc đã tạo (cùng mẫu, cùng
    người, cùng ngày) thì bỏ qua. Bỏ qua ngày nghỉ công ty; nhân viên xin
    nghỉ cả ngày thì không giao, nghỉ buổi sáng/chiều thì bỏ việc có hạn
    rơi vào buổi đó (hạn trước 12:00 = sáng)."""
    from models import BuoiNghi, NguonViec, TrangThai, ViecDinhKy, XinNghi
    ngay = ngay or ngay_vn_hien_tai()
    from tu_dong_viec import bat_giao_lan_luot, giao_viec_ke_tiep, trang_thai_khi_giao
    kq = {"ngay": ngay, "so_viec": 0, "so_nguoi": 0, "bo_qua": "", "qua_gio": 0}
    bay_gio = gio_vn_hien_tai()
    if la_ngay_nghi(ngay):
        kq["bo_qua"] = "ngày nghỉ công ty"
        return kq
    # Mẫu "có điều kiện" (tu_dong=False: khi có lệnh pha, khi có dự án…)
    # không tự tạo — quản lý bấm giao khi phát sinh.
    mau = [m for m in ViecDinhKy.query.filter_by(dang_dung=True, tu_dong=True).all() if ngay.weekday() in m.ds_thu]
    if not mau:
        return kq
    dau_ngay = datetime.combine(ngay, datetime.min.time())
    cuoi_ngay = dau_ngay + timedelta(days=1)
    theo_nguoi: dict[int, list] = {}
    for m in sorted(mau, key=lambda x: x.gio_han):
        for nv in NguoiDung.query.filter_by(chuc_vu_id=m.chuc_vu_id, dang_hoat_dong=True).all():
            if nv.vai_tro in (VaiTro.ADMIN, VaiTro.SEP):
                continue
            if not mau_hop_nhan_vien(m, nv):
                continue
            nghi = {x.buoi for x in XinNghi.query.filter_by(nguoi_dung_id=nv.id, ngay=ngay).all()}
            le_buoi = nghi_le_trong_ngay(ngay)
            if le_buoi:
                nghi.add(le_buoi.buoi)  # công ty cho nghỉ nửa buổi
            try:
                gio, phut = (int(x) for x in m.gio_han.split(":"))
            except ValueError:
                continue
            han = datetime(ngay.year, ngay.month, ngay.day, gio, phut)
            if BuoiNghi.CA_NGAY in nghi or (BuoiNghi.SANG in nghi and gio < 12) \
                    or (BuoiNghi.CHIEU in nghi and gio >= 12):
                continue
            if han <= bay_gio:
                # Chạy trễ (VD bấm "Tạo việc hôm nay" lúc 10h) -> không giao việc
                # đã quá giờ hạn, tránh bị tự đóng 0★ oan.
                kq["qua_gio"] += 1
                continue
            da_co = CongViec.query.filter(CongViec.viec_dinh_ky_id == m.id, CongViec.nguoi_nhan_id == nv.id,
                                          CongViec.han >= dau_ngay, CongViec.han < cuoi_ngay).first()
            if da_co:
                continue
            giao = nguoi_giao_mac_dinh(nv)
            if not giao:
                continue
            v = CongViec(tieu_de=m.tieu_de, mo_ta=mo_ta_tu_mau(m), han=han, do_uu_tien="thap",
                         nguoi_giao_id=giao.id, nguoi_nhan_id=nv.id, trang_thai=trang_thai_khi_giao("thap"),
                         viec_dinh_ky_id=m.id, nguon=NguonViec.HANG_NGAY)
            db.session.add(v)
            theo_nguoi.setdefault(nv.id, []).append(v)
    db.session.flush()
    for ds in theo_nguoi.values():
        for v in ds:
            gan_ma(v)
    db.session.commit()
    kq["so_viec"] = sum(len(x) for x in theo_nguoi.values())
    kq["so_nguoi"] = len(theo_nguoi)
    if bat_giao_lan_luot():
        for nid in theo_nguoi:
            giao_viec_ke_tiep(nid)  # nhắn việc đầu tiên, các việc sau chờ tới lượt
    elif gui_zalo_bao:
        base = current_app.config["BASE_URL"]
        for nid, ds in theo_nguoi.items():
            nv = db.session.get(NguoiDung, nid)
            nd = (f"📋 Việc cố định hôm nay {ngay:%d/%m} ({len(ds)} việc):\n\n"
                  + "\n".join(f"• {v.han:%H:%M} — {v.tieu_de}" for v in sorted(ds, key=lambda x: x.han))
                  + f"\n\nLàm xong việc nào thì nộp đối chứng việc đó trước giờ hạn.\n{base}/viec")
            gui_cho_nhan_vien(nv, nd)
        db.session.commit()
    return kq


def tat_viec_hang_ngay(giu: list[str], lam: bool = False) -> dict:
    """Tắt mẫu việc hằng ngày của các chức vụ có tên KHÔNG chứa từ nào trong
    `giu`, huỷ việc đã sinh ra từ các mẫu đó mà nhân viên chưa nộp. Việc đã
    nộp hoặc đã chấm giữ nguyên để không mất KPI. lam=False: chỉ đếm."""
    from dich_vu_ai import _chuan_hoa_khong_dau
    from models import NguonViec, TrangThai, ViecDinhKy

    def chuan(s):
        return f" {' '.join(_chuan_hoa_khong_dau(s).split())} "
    can = [chuan(x) for x in giu]
    nhom = {True: {}, False: {}}
    tat = []
    for m in ViecDinhKy.query.filter_by(dang_dung=True).all():
        duoc_giu = any(c in chuan(m.chuc_vu.ten) for c in can)
        nhom[duoc_giu][m.chuc_vu.ten] = nhom[duoc_giu].get(m.chuc_vu.ten, 0) + 1
        if not duoc_giu:
            tat.append(m)
    # Tính cả mẫu đã tắt tay từ trước mà việc còn treo
    ngoai = [m.id for m in ViecDinhKy.query.all() if not any(c in chuan(m.chuc_vu.ten) for c in can)]
    viec = CongViec.query.filter(
        CongViec.viec_dinh_ky_id.in_(ngoai), CongViec.nguon == NguonViec.HANG_NGAY,
        CongViec.trang_thai.in_((TrangThai.XEP_HANG, TrangThai.MOI, TrangThai.DANG_LAM, TrangThai.LAM_LAI))).all()
    kq = {"giu": sorted(nhom[True].items()), "tat": sorted(nhom[False].items()), "huy": len(viec),
          "so_nguoi": len({v.nguoi_nhan_id for v in viec})}
    if not lam:
        return kq
    da_giao = {v.nguoi_nhan_id: v.nguoi_nhan for v in viec if v.trang_thai != TrangThai.XEP_HANG}
    for m in tat:
        m.dang_dung = False
    for v in viec:
        v.trang_thai = TrangThai.HUY
    db.session.commit()
    for nv in da_giao.values():
        gui_cho_nhan_vien(nv, "📋 Công ty tạm dừng giao việc hằng ngày cho vị trí của bạn. Các việc hằng ngày chưa nộp "
                              "đã được huỷ, bạn không cần làm nữa. Việc sếp giao riêng vẫn làm bình thường nhé.")
    db.session.commit()
    from tu_dong_viec import _giao_cho_nhieu
    _giao_cho_nhieu(list({v.nguoi_nhan_id for v in viec}))  # đang kẹt sau việc hằng ngày thì giao việc kế
    return kq


MAU_VIEC_KHO = [
    # (tiêu đề, mô tả, các thứ 0=T2..5=T7, giờ hạn)
    ("Kiểm tra kho, vệ sinh sàn và đổ rác", "Khung giờ 08:00 – 08:30. Chụp ảnh kho sau khi vệ sinh làm đối chứng.",
     "0,1,2,3,4,5", "08:30"),
    ("Sản xuất, đóng gói, xử lý đơn hỏa tốc/đơn gấp (buổi sáng)",
     "Khung giờ 08:30 – 11:30. Sản xuất, đóng gói và xử lý các đơn hàng hỏa tốc, đơn hàng gấp.", "0,1,2,3,4,5", "11:30"),
    ("Sản xuất, đóng gói, xử lý đơn hỏa tốc/đơn gấp (buổi chiều)",
     "Khung giờ 13:00 – 16:00. Tiếp tục sản xuất, đóng gói và xử lý các đơn hàng hỏa tốc, đơn hàng gấp.",
     "0,1,2,3,4,5", "16:00"),
    ("Lấy phiếu kiểm kê – kiểm kê nhóm công cụ thi công",
     "Khung giờ 16:00 – 16:30 (thứ Hai). Ghi số liệu thực tế vào phiếu, chụp phiếu làm đối chứng.", "0", "16:30"),
    ("Lấy phiếu kiểm kê – kiểm kê nhóm keo dán gạch và nguyên liệu đóng gói",
     "Khung giờ 16:00 – 16:30 (thứ Ba). Ghi số liệu thực tế vào phiếu, chụp phiếu làm đối chứng.", "1", "16:30"),
    ("Lấy phiếu kiểm kê – kiểm kê nhóm keo chà ron bột",
     "Khung giờ 16:00 – 16:30 (thứ Tư). Ghi số liệu thực tế vào phiếu, chụp phiếu làm đối chứng.", "2", "16:30"),
    ("Lấy phiếu kiểm kê – kiểm kê nhóm sơn, chống thấm và epoxy",
     "Khung giờ 16:00 – 16:30 (thứ Năm). Ghi số liệu thực tế vào phiếu, chụp phiếu làm đối chứng.", "3", "16:30"),
    ("Lấy phiếu kiểm kê – kiểm kê nhóm sản phẩm khuyến mãi",
     "Khung giờ 16:00 – 16:30 (thứ Sáu). Ghi số liệu thực tế vào phiếu, chụp phiếu làm đối chứng.", "4", "16:30"),
    ("Họp kho", "Khung giờ 16:00 – 16:30 (thứ Bảy).", "5", "16:30"),
    ("Gửi hàng", "Khung giờ 16:30 – 17:00. Chụp ảnh bàn giao hàng làm đối chứng.", "0,1,2,3,4,5", "17:00"),
    ("Che phủ hàng hóa, vệ sinh kho, trả sổ xuất nhập kho",
     "Khung giờ 17:00 – 17:30. Kiểm tra việc che phủ hàng hóa, đặc biệt là keo dán gạch. Vệ sinh kho trước khi "
     "ra về. Trả sổ xuất, nhập kho về phòng kế toán.", "0,1,2,3,4,5", "17:30"),
    ("Bàn giao toàn bộ phiếu nhập, xuất hàng trong tuần cho anh Long",
     "Riêng thứ Bảy, khung giờ 17:00 – 17:30.", "5", "17:30"),
]


def nap_mau_viec_kho(chuc_vu_id: int) -> int:
    """Nạp bộ việc cố định của kho (theo ảnh "Kế hoạch làm việc cố định của
    kho") cho 1 chức vụ — mẫu nào trùng tên đã có thì bỏ qua."""
    from models import ViecDinhKy
    co_san = {m.tieu_de for m in ViecDinhKy.query.filter_by(chuc_vu_id=chuc_vu_id).all()}
    so = 0
    for tieu_de, mo_ta, thu, gio in MAU_VIEC_KHO:
        if tieu_de in co_san:
            continue
        db.session.add(ViecDinhKy(chuc_vu_id=chuc_vu_id, tieu_de=tieu_de, mo_ta=mo_ta, cac_thu=thu, gio_han=gio))
        so += 1
    db.session.commit()
    return so

# ---------------------------------------------------------------------------
# ĐƠN TỪ (xin nghỉ, đi trễ/về sớm, bổ sung công, công tác, tăng ca, đổi ca)
# ---------------------------------------------------------------------------

def don_da_duyet(nguoi_dung_id: int, ngay: date, loai: str) -> list:
    """Các đơn ĐÃ DUYỆT của 1 người, đúng 1 loại, áp dụng cho đúng ngày."""
    from models import DonTu, TrangThaiDonTu
    return (DonTu.query.filter_by(nguoi_dung_id=nguoi_dung_id, ngay=ngay, loai=loai,
                                  trang_thai=TrangThaiDonTu.DA_DUYET)
            .order_by(DonTu.duyet_luc.desc()).all())


def ca_lam_viec(nguoi_dung_id: int, ngay: date) -> tuple[tuple[int, int], tuple[int, int]]:
    """(giờ vào, giờ ra) chuẩn của 1 người trong 1 ngày: mặc định theo cấu
    hình chung, có đơn Đổi ca đã duyệt thì theo ca mới trong đơn."""
    from models import LoaiDonTu
    for d in don_da_duyet(nguoi_dung_id, ngay, LoaiDonTu.DOI_CA):
        if d.gio_tu and d.gio_den:
            return (d.gio_tu.hour, d.gio_tu.minute), (d.gio_den.hour, d.gio_den.minute)
    return current_app.config["GIO_VAO"], current_app.config["GIO_RA"]


def danh_dau_tre_som_co_phep(cc: "ChamCong"):
    """Bật cờ trễ/sớm CÓ PHÉP nếu có đơn Đi trễ / Về sớm đã duyệt cho ngày
    đó. Giờ chấm thực tế + số phút trễ giữ nguyên. Không tự commit."""
    from models import LoaiDonTu, PhanLoaiTreSom
    ds = don_da_duyet(cc.nguoi_dung_id, cc.ngay, LoaiDonTu.TRE_SOM)
    cc.tre_co_phep = any(d.phan_loai == PhanLoaiTreSom.DI_TRE for d in ds)
    cc.som_co_phep = any(d.phan_loai == PhanLoaiTreSom.VE_SOM for d in ds)


def _gio_ngay(ngay: date, gio) -> datetime | None:
    return datetime.combine(ngay, gio) if gio else None


def _cham_cong_cua(nguoi_dung_id: int, ngay: date, tao_moi: bool = False) -> "ChamCong | None":
    cc = ChamCong.query.filter_by(nguoi_dung_id=nguoi_dung_id, ngay=ngay).first()
    if cc is None and tao_moi:
        cc = ChamCong(nguoi_dung_id=nguoi_dung_id, ngay=ngay)
        db.session.add(cc)
    return cc


def mo_ta_cham_cong(cc: "ChamCong | None") -> str:
    if cc is None:
        return "Chưa có chấm công"
    if cc.nghi_khong_phep and not cc.gio_vao:
        return "Bị ghi nghỉ không phép"
    vao = cc.gio_vao.strftime("%H:%M") if cc.gio_vao else "—"
    ra = cc.gio_ra.strftime("%H:%M") if cc.gio_ra else "—"
    return f"Vào {vao} · Ra {ra}"


def ap_dung_don_tu(don: "DonTu"):
    """Cập nhật bảng công khi 1 đơn vừa được DUYỆT (gọi sau khi đã đặt
    trang_thai = DA_DUYET). Không tự commit."""
    from models import LoaiDonTu, XinNghi
    db.session.flush()
    nguoi_duyet = don.nguoi_duyet.ho_ten if don.nguoi_duyet else "quản lý"
    dau_vet = f"[Đơn #{don.id} {don.ten_loai} duyệt {gio_vn_hien_tai():%H:%M %d/%m/%Y} bởi {nguoi_duyet}]"

    if don.loai == LoaiDonTu.XIN_NGHI:
        buoi = don.buoi or BuoiNghi.CA_NGAY
        ngay, ngay_cuoi = don.ngay, don.ngay_den or don.ngay
        while ngay <= ngay_cuoi:
            if la_ngay_nghi(ngay):  # Chủ nhật / lễ nằm giữa khoảng nghỉ: không tính là ngày nghỉ phép
                ngay += timedelta(days=1)
                continue
            if not XinNghi.query.filter_by(nguoi_dung_id=don.nguoi_dung_id, ngay=ngay, buoi=buoi).first():
                db.session.add(XinNghi(
                    nguoi_dung_id=don.nguoi_dung_id, ngay=ngay, buoi=buoi,
                    anh_minh_chung=don.duong_dan_pdf or "", ghi_chu=don.ly_do,
                    ban_giao_cho_id=don.ban_giao_cho_id, don_tu_id=don.id,
                ))
            db.session.flush()
            cc = _cham_cong_cua(don.nguoi_dung_id, ngay)
            if cc is not None:
                if not cc.gio_vao and cc.nghi_khong_phep and buoi == BuoiNghi.CA_NGAY:
                    db.session.delete(cc)  # dấu "nghỉ không phép" do cron đã ghi trước khi duyệt
                elif cc.gio_vao:
                    tinh_lai_tre_som(cc)
            ngay += timedelta(days=1)

    elif don.loai == LoaiDonTu.TRE_SOM:
        cc = _cham_cong_cua(don.nguoi_dung_id, don.ngay)
        if cc is not None:
            danh_dau_tre_som_co_phep(cc)

    elif don.loai == LoaiDonTu.BO_SUNG_CONG:
        cc = _cham_cong_cua(don.nguoi_dung_id, don.ngay, tao_moi=True)
        don.du_lieu_cu = mo_ta_cham_cong(cc if cc.id else None)
        if don.gio_tu:
            cc.gio_vao = _gio_ngay(don.ngay, don.gio_tu)
        if don.gio_den:
            cc.gio_ra = _gio_ngay(don.ngay, don.gio_den)
        cc.nghi_khong_phep = False
        cc.di_tre, cc.so_phut_tre, cc.ve_som, cc.so_phut_som = False, 0, False, 0
        tinh_lai_tre_som(cc)
        cc.ghi_chu = ((cc.ghi_chu or "") + "\n" + f"{dau_vet} trước đó: {don.du_lieu_cu}").strip()

    elif don.loai == LoaiDonTu.CONG_TAC:
        # Công tác cả ngày không về chấm công -> điền giờ theo đơn; đã chấm
        # vào ở công ty rồi đi công tác -> chỉ điền phần còn thiếu.
        cc = _cham_cong_cua(don.nguoi_dung_id, don.ngay, tao_moi=True)
        if not cc.gio_vao and don.gio_tu:
            cc.gio_vao = _gio_ngay(don.ngay, don.gio_tu)
        if not cc.gio_ra and don.gio_den:
            cc.gio_ra = _gio_ngay(don.ngay, don.gio_den)
        if cc.gio_vao:
            cc.nghi_khong_phep = False
            tinh_lai_tre_som(cc)
        cc.ghi_chu = ((cc.ghi_chu or "") + "\n" + f"{dau_vet} {don.dia_diem or ''}").strip()

    elif don.loai == LoaiDonTu.DOI_CA:
        cc = _cham_cong_cua(don.nguoi_dung_id, don.ngay)
        if cc is not None and cc.gio_vao:
            tinh_lai_tre_som(cc)
    # TANG_CA: không sửa chấm công, bảng công cộng giờ từ các đơn đã duyệt.


def bao_don_tu_moi(don: "DonTu"):
    nv = don.nguoi_dung
    nd = (
        f"📝 Đơn mới chờ duyệt: {don.ten_loai}\n\n"
        f"{nv.ho_ten} ({nv.ma_dinh_danh})\n"
        f"{don.tom_tat}\n"
        f"Lý do: {don.ly_do}\n\n"
        f"Duyệt tại:\n{current_app.config['BASE_URL']}/don-tu/{don.id}"
    )
    gui_nhom_ql(nd)


def bao_ket_qua_don_tu(don: "DonTu"):
    from models import TrangThaiDonTu
    duyet = don.trang_thai == TrangThaiDonTu.DA_DUYET
    nd = (
        f"{'✅' if duyet else '🚫'} Đơn {don.ten_loai.lower()} của bạn "
        f"{'ĐÃ ĐƯỢC DUYỆT' if duyet else 'KHÔNG ĐƯỢC DUYỆT'}\n\n"
        f"{don.tom_tat}\n"
        f"Người duyệt: {don.nguoi_duyet.ho_ten if don.nguoi_duyet else '—'}"
    )
    if don.y_kien_duyet:
        nd += f"\nÝ kiến: {don.y_kien_duyet}"
    nd += f"\n\nXem đơn:\n{current_app.config['BASE_URL']}/don-tu/{don.id}"
    gui_cho_nhan_vien(don.nguoi_dung, nd)


# ===========================================================================
# LƯƠNG — tính tự động từ chấm công + tạm ứng + biên bản phạt
# Công thức giữ đúng như app Phiếu Lương cũ:
#   Công chuẩn       = số ngày trong tháng trừ Chủ nhật (T2 → T7)
#   Lương CB thực tế = Lương CB / công chuẩn × công thực tế
#   Trách nhiệm      = mức trách nhiệm × công thực tế / công chuẩn
#   Năng lực         = cộng đủ (không chia công)
#   Khấu trừ         = khấu trừ cố định của vị trí + tạm ứng + phạt
#   Thực lĩnh        = Lương CB thực tế + Trách nhiệm + Năng lực − Khấu trừ
# Công thực tế = ngày có chấm công + ngày nghỉ lễ công ty (nghỉ phép loại nào cũng không
# tính công); tăng ca không cộng tiền.
# Tháng có đổi vị trí (VD 2 tuần thử việc rồi lên chính thức) -> chia giai
# đoạn theo ngày áp dụng, mỗi giai đoạn tính theo mức lương của nó với số
# công trong giai đoạn đó, rồi cộng lại.
# ===========================================================================
def cong_chuan_thang(nam: int, thg: int) -> int:
    dau = date(nam, thg, 1)
    cuoi = date(nam + (thg == 12), thg % 12 + 1, 1)
    return sum(1 for i in range((cuoi - dau).days) if (dau + timedelta(days=i)).weekday() != 6)


def _tien(x) -> int:
    try:
        return int(x.get("so_tien") or 0)
    except (TypeError, ValueError):
        return 0


def tinh_luong(nd, nam: int, thg: int) -> dict | None:
    """Phiếu lương tháng thg/nam của nd. None nếu nd chưa được gán vị trí
    lương nào có hiệu lực trong tháng."""
    from models import (BienBanPhat, DeXuat, KhenThuong, LoaiDeXuat, LuongNhanVien, TrangThaiBienBan,
                        TrangThaiDeXuat, ngay_vn_hien_tai)
    dau = date(nam, thg, 1)
    cuoi = date(nam + (thg == 12), thg % 12 + 1, 1)
    qd = cong_chuan_thang(nam, thg)

    moc = (LuongNhanVien.query.filter(LuongNhanVien.nguoi_dung_id == nd.id, LuongNhanVien.tu_ngay < cuoi)
           .order_by(LuongNhanVien.tu_ngay).all())
    if not moc:
        return None
    # Mốc đang hiệu lực tại ngày 1 (mốc cuối cùng <= ngày 1) + các mốc giữa tháng
    truoc = [m for m in moc if m.tu_ngay <= dau]
    trong = [m for m in moc if m.tu_ngay > dau]
    ds_moc = ([truoc[-1]] if truoc else []) + trong
    giai_doan = []
    for i, m in enumerate(ds_moc):
        # Mới vào giữa tháng: những ngày trước mốc đầu tiên gộp vào giai đoạn đầu
        bd = dau if i == 0 else m.tu_ngay
        kt = ds_moc[i + 1].tu_ngay if i + 1 < len(ds_moc) else cuoi
        giai_doan.append({"vt": m.vi_tri, "tu": bd, "den": kt - timedelta(days=1), "_kt": kt, "cong": 0.0})

    ngay_co_cham, cc_theo_ngay = set(), {}
    for c in ChamCong.query.filter(ChamCong.nguoi_dung_id == nd.id, ChamCong.ngay >= dau, ChamCong.ngay < cuoi):
        cc_theo_ngay[c.ngay] = c
        if c.gio_vao:
            ngay_co_cham.add(c.ngay)
        cong = gio_cong_trong_ngay(c)
        for g in giai_doan:
            if g["tu"] <= c.ngay < g["_kt"]:
                g["cong"] += cong
                break

    # Ngày nghỉ lễ do CÔNG TY cho nghỉ (khai ở Quản trị → Ngày nghỉ, trừ Chủ
    # nhật vốn đã không nằm trong công chuẩn) — trả lương theo cài đặt
    # "luong_ngay_le" (Bảng lương → Cách trả lương ngày lễ):
    #   luong_co_ban : cộng riêng 1 ngày lương cơ bản vào mục Năng lực/thưởng
    #                  ("Lương ngày 24/11: 1 ngày lương căn bản") — mặc định
    #   cong_day_du  : tính như 1 công đi làm (cả cơ bản lẫn trách nhiệm)
    #   khong        : không trả
    # Đi làm ngày lễ thì đã có công theo chấm công, không trả thêm. Chưa vào
    # làm thì không tính. Ngày nhân viên tự xin nghỉ không liên quan.
    from models import NgayNghiLe
    cach_tra_le = lay_cai_dat("luong_ngay_le", "luong_co_ban")
    so_ngay_le, ngay_le_tra = 0.0, []   # ngay_le_tra: [(lễ, phần công được trả, vị trí lương)]
    if cach_tra_le != "khong":
        h_s, m_s = current_app.config["GIO_KET_THUC_SANG"]
        h_c, m_c = current_app.config["GIO_BAT_DAU_CHIEU"]
        dem = timedelta(minutes=PHUT_TOI_THIEU_BUOI)
        for le in NgayNghiLe.query.filter(NgayNghiLe.ngay >= dau, NgayNghiLe.ngay < cuoi).order_by(NgayNghiLe.ngay):
            if not le.co_luong or le.ngay.weekday() == 6:
                continue
            if nd.ngay_vao_lam and le.ngay < nd.ngay_vao_lam:
                continue
            # Đi làm ngay trong buổi được nghỉ thì đã có công theo chấm công -> không trả thêm
            cc_le = cc_theo_ngay.get(le.ngay)
            if cc_le and cc_le.gio_vao:
                lam_sang = cc_le.gio_vao < cc_le.gio_vao.replace(hour=h_s, minute=m_s, second=0, microsecond=0) - dem
                lam_chieu = bool(cc_le.gio_ra) and cc_le.gio_ra > cc_le.gio_vao.replace(
                    hour=h_c, minute=m_c, second=0, microsecond=0) + dem
                if (le.buoi == BuoiNghi.CA_NGAY) or (le.buoi == BuoiNghi.SANG and lam_sang) \
                        or (le.buoi == BuoiNghi.CHIEU and lam_chieu):
                    continue
            for g in giai_doan:
                if g["tu"] <= le.ngay < g["_kt"]:
                    if cach_tra_le == "cong_day_du":
                        g["cong"] += le.so_buoi
                        so_ngay_le += le.so_buoi
                    else:
                        ngay_le_tra.append((le, le.so_buoi, g["vt"]))
                    break

    luong_cb = trach_nhiem = 0
    for g in giai_doan:
        vt, tt = g["vt"], g["cong"]
        g["muc_cb"] = vt.luong_co_ban
        g["cb_ngay"] = vt.luong_co_ban / qd if qd else 0
        g["cb"] = round(g["cb_ngay"] * tt)
        g["tn"] = [{"noi_dung": x.get("noi_dung") or "Trách nhiệm", "muc": _tien(x),
                    "ngay": _tien(x) / qd if qd else 0,
                    "tien": round(_tien(x) * tt / qd) if qd else 0}
                   for x in (vt.trach_nhiem or []) if _tien(x)]
        g["tong_tn"] = sum(x["tien"] for x in g["tn"])
        luong_cb += g["cb"]
        trach_nhiem += g["tong_tn"]

    # Dự kiến cả tháng (tháng đang chạy): cộng thêm lương của các ngày làm
    # việc còn lại (T2–T7, trừ lễ; hôm nay tính nếu chưa chấm công) nếu đi đủ.
    hn = ngay_vn_hien_tai()
    them_du_kien, con_lai = 0, 0
    if dau <= hn < cuoi:
        for g in giai_doan:
            d = max(g["tu"], hn)
            while d <= g["den"]:
                if not la_ngay_nghi(d) and d.weekday() != 6 and not (d == hn and d in ngay_co_cham):
                    con_lai += 1
                    them_du_kien += g["cb_ngay"] + sum(x["ngay"] for x in g["tn"])
                d += timedelta(days=1)

    vt_cuoi = giai_doan[-1]["vt"]  # năng lực + khấu trừ cố định theo vị trí cuối tháng
    nang_luc = [{"noi_dung": x.get("noi_dung") or "Năng lực", "tien": _tien(x), "loai": "nang_luc"}
                for x in (vt_cuoi.nang_luc or []) if _tien(x)]
    for le, phan, vt_le in ngay_le_tra:
        nhan = "1 ngày" if phan >= 1 else f"nửa ngày ({le.ten_buoi.lower()})"
        nang_luc.append({"noi_dung": f"Lương ngày {le.ngay.strftime('%d/%m')}: {nhan} lương căn bản",
                         "tien": round(vt_le.luong_co_ban * phan / qd) if qd else 0, "loai": "ngay_le"})
    for kt in (KhenThuong.query.filter(KhenThuong.nguoi_dung_id == nd.id, KhenThuong.ngay >= dau,
                                       KhenThuong.ngay < cuoi).order_by(KhenThuong.ngay).all()):
        nang_luc.append({"noi_dung": f"Thưởng {kt.ngay.strftime('%d/%m')} — {kt.ly_do}", "tien": int(kt.so_tien),
                         "loai": "thuong", "id": kt.id})
    khau_tru = [{"noi_dung": x.get("noi_dung") or "Khấu trừ", "tien": _tien(x), "loai": "co_dinh"}
                for x in (vt_cuoi.khau_tru or []) if _tien(x)]

    tam_ung = (DeXuat.query.filter(DeXuat.nguoi_de_xuat_id == nd.id, DeXuat.loai == LoaiDeXuat.TAM_UNG,
                                   DeXuat.trang_thai == TrangThaiDeXuat.DA_DUYET,
                                   DeXuat.duyet_luc >= datetime.combine(dau, datetime.min.time()),
                                   DeXuat.duyet_luc < datetime.combine(cuoi, datetime.min.time()))
               .order_by(DeXuat.duyet_luc).all())
    for dx in tam_ung:
        khau_tru.append({"noi_dung": f"Tạm ứng duyệt ngày {dx.duyet_luc.strftime('%d/%m')}",
                         "tien": int(dx.chi_phi_du_kien or 0), "loai": "tam_ung", "id": dx.id})
    phat = (BienBanPhat.query.filter(BienBanPhat.nguoi_vi_pham_id == nd.id,
                                     BienBanPhat.trang_thai.in_(TrangThaiBienBan.CO_HIEU_LUC),
                                     BienBanPhat.ngay_vi_pham >= dau, BienBanPhat.ngay_vi_pham < cuoi,
                                     BienBanPhat.so_tien > 0)
            .order_by(BienBanPhat.ngay_vi_pham).all())
    for bb in phat:
        khau_tru.append({"noi_dung": f"Phạt {bb.ngay_vi_pham.strftime('%d/%m')} — {bb.ten_loi}",
                         "tien": int(bb.so_tien), "loai": "phat", "id": bb.id})

    tong_nl = sum(x["tien"] for x in nang_luc)
    tong_kt = sum(x["tien"] for x in khau_tru)
    thu = luong_cb + trach_nhiem + tong_nl
    ngay_thieu = _ngay_thieu_cong(nd, dau, cuoi, hn, giai_doan, cc_theo_ngay, ngay_le_tra, cach_tra_le, qd)
    return {
        "nd": nd, "nam": nam, "thg": thg, "dau": dau, "cuoi": cuoi - timedelta(days=1),
        "cong_chuan": qd, "cong": sum(g["cong"] for g in giai_doan), "giai_doan": giai_doan,
        "so_ngay_le": so_ngay_le,
        "luong_cb": luong_cb, "trach_nhiem": trach_nhiem, "nang_luc": nang_luc, "tong_nang_luc": tong_nl,
        "khau_tru": khau_tru, "tong_khau_tru": tong_kt,
        "tam_ung": sum(x["tien"] for x in khau_tru if x["loai"] == "tam_ung"),
        "phat": sum(x["tien"] for x in khau_tru if x["loai"] == "phat"),
        "khau_tru_khac": sum(x["tien"] for x in khau_tru if x["loai"] == "co_dinh"),
        "thu": thu, "thuc_linh": thu - tong_kt,
        "thuong": sum(x["tien"] for x in nang_luc if x["loai"] == "thuong"),
        "ten_vi_tri": " → ".join(g["vt"].ten for g in giai_doan),
        "dang_chay": dau <= hn < cuoi, "hom_nay": hn, "con_lai": con_lai,
        "du_kien": thu - tong_kt + round(them_du_kien),
        "ngay_thieu": ngay_thieu,
        "tong_tru_ngay_thieu": sum(x["tru"] - x["tra_lai"] for x in ngay_thieu),
    }


def _ngay_thieu_cong(nd, dau, cuoi, hn, giai_doan, cc_theo_ngay, ngay_le_tra, cach_tra_le, qd) -> list[dict]:
    """Những ngày làm việc (T2–T7) trong tháng bị thiếu công, kèm lý do và
    số tiền bị trừ, để nhân viên tự đối chiếu phiếu lương. Tháng đang chạy
    chỉ xét tới hôm qua (hôm nay chưa xong). Tiền trừ = phần công thiếu ×
    (lương cơ bản + trách nhiệm) / công chuẩn của vị trí áp dụng ngày đó;
    ngày lễ có lương thì ghi rõ phần được trả lại."""
    from models import NgayNghiLe, XinNghi
    if not qd:
        return []
    den = min(cuoi, hn)  # không xét hôm nay / tương lai
    le_theo_ngay = {n.ngay: n for n in NgayNghiLe.query.filter(NgayNghiLe.ngay >= dau, NgayNghiLe.ngay < cuoi)}
    nghi_theo_ngay: dict = {}
    for x in XinNghi.query.filter(XinNghi.nguoi_dung_id == nd.id, XinNghi.ngay >= dau, XinNghi.ngay < cuoi):
        nghi_theo_ngay.setdefault(x.ngay, []).append(x)
    tra_le = {le.ngay: round(vt.luong_co_ban * phan / qd) for le, phan, vt in ngay_le_tra}
    h_s, m_s = current_app.config["GIO_KET_THUC_SANG"]
    h_c, m_c = current_app.config["GIO_BAT_DAU_CHIEU"]
    kq, d = [], dau
    while d < den:
        if d.weekday() == 6 or (nd.ngay_vao_lam and d < nd.ngay_vao_lam):
            d += timedelta(days=1)
            continue
        g = next((x for x in giai_doan if x["tu"] <= d < x["_kt"]), None)
        cc = cc_theo_ngay.get(d)
        cong = gio_cong_trong_ngay(cc) if cc else 0.0
        le = le_theo_ngay.get(d)
        if le and cach_tra_le == "cong_day_du" and le.co_luong:
            cong = min(1.0, cong + le.so_buoi)  # kiểu "tính như đi làm": ngày lễ đã cộng vào công
        if cong >= 1 or not g:
            d += timedelta(days=1)
            continue
        ly_do = []
        if le:
            ly_do.append(("Nghỉ lễ" if le.buoi == BuoiNghi.CA_NGAY else f"Công ty nghỉ {le.ten_buoi.lower()}")
                         + f": {le.ten}" + ("" if le.co_luong else " (không lương)"))
        for x in nghi_theo_ngay.get(d, []):
            ly_do.append(f"Nghỉ phép {x.ten_buoi.lower()}")
        if cc and cc.nghi_khong_phep:
            ly_do.append("Nghỉ không phép")
        if cc and cc.gio_vao:
            if cc.gio_vao >= cc.gio_vao.replace(hour=h_s, minute=m_s, second=0, microsecond=0) - timedelta(minutes=PHUT_TOI_THIEU_BUOI):
                ly_do.append(f"Vào lúc {cc.gio_vao:%H:%M} (không kịp buổi sáng)")
            if not cc.gio_ra:
                if not any(x.buoi in (BuoiNghi.CHIEU, BuoiNghi.CA_NGAY) for x in nghi_theo_ngay.get(d, [])) \
                        and not (le and le.buoi in (BuoiNghi.CHIEU, BuoiNghi.CA_NGAY)):
                    ly_do.append("Quên chấm ra")
            elif cc.gio_ra <= cc.gio_vao.replace(hour=h_c, minute=m_c, second=0, microsecond=0) + timedelta(minutes=PHUT_TOI_THIEU_BUOI)                     and not co_nghi_phep_buoi(nd.id, d, BuoiNghi.CHIEU):
                ly_do.append(f"Về lúc {cc.gio_ra:%H:%M}")
        if not ly_do:
            ly_do.append("Không chấm công")
        don_gia = g["cb_ngay"] + sum(x["ngay"] for x in g["tn"])
        thieu = 1 - cong
        kq.append({"ngay": d, "cong": cong, "thieu": thieu, "ly_do": " · ".join(ly_do),
                   "tru": round(thieu * don_gia), "tra_lai": tra_le.get(d, 0)})
        d += timedelta(days=1)
    return kq


def so_tien_bang_chu(n) -> str:
    """Đọc số tiền bằng chữ, VD 8000000 -> "Tám triệu đồng chẵn"."""
    dv = ["không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín"]
    hang = ["", "nghìn", "triệu", "tỷ"]
    n = int(round(n))
    if n == 0:
        return "Không đồng"
    if n < 0:
        return "Âm " + so_tien_bang_chu(-n).lower()

    def ba_so(g: int, day_du: bool) -> str:
        h, t, d = g // 100, (g % 100) // 10, g % 10
        s = []
        if h or day_du:
            s.append(f"{dv[h]} trăm")
        if t > 1:
            s.append(f"{dv[t]} mươi")
        elif t == 1:
            s.append("mười")
        elif d and (h or day_du):
            s.append("lẻ")
        if d:
            s.append("mốt" if t > 1 and d == 1 else "lăm" if t > 0 and d == 5 else dv[d])
        return " ".join(s)

    nhom = []
    while n > 0:
        nhom.append(n % 1000)
        n //= 1000
    phan = [(ba_so(nhom[i], i < len(nhom) - 1) + " " + hang[i]).strip()
            for i in range(len(nhom) - 1, -1, -1) if nhom[i]]
    s = " ".join(phan) + " đồng chẵn"
    return s[0].upper() + s[1:]


def xuat_excel_bang_luong(thang: str, ds: list) -> BytesIO:
    wb = Workbook()
    ws = wb.active
    ws.title = f"Luong {thang}"
    ws.append([f"BẢNG LƯƠNG THÁNG {thang[5:]}/{thang[:4]}"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append(["Họ tên", "Mã NV", "Vị trí", "Công thực tế", "Công chuẩn", "Lương CB thực tế", "Trách nhiệm",
               "Năng lực", "Thưởng", "Tổng thu nhập", "Tạm ứng", "Phạt", "Khấu trừ khác", "Thực lĩnh"])
    for o in ws[2]:
        o.font = Font(bold=True, color="FFFFFF")
        o.fill = PatternFill("solid", fgColor="A9822A")
        o.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    khoa = ("luong_cb", "trach_nhiem", "nang_luc_rieng", "thuong", "thu", "tam_ung", "phat", "khau_tru_khac",
            "thuc_linh")
    for p in ds:
        p = dict(p, nang_luc_rieng=p["tong_nang_luc"] - p["thuong"])
        ws.append([p["nd"].ho_ten, p["nd"].ma_dinh_danh, p["ten_vi_tri"], p["cong"], p["cong_chuan"],
                   *[p[k] for k in khoa]])
    ws.append(["TỔNG", "", "", "", "", *[sum((p["tong_nang_luc"] - p["thuong"]) if k == "nang_luc_rieng" else p[k]
                                              for p in ds) for k in khoa]])
    for o in ws[ws.max_row]:
        o.font = Font(bold=True)
    for hang in ws.iter_rows(min_row=3, min_col=6, max_col=14):
        for o in hang:
            o.number_format = "#,##0"
    for i, rong in enumerate([26, 12, 30, 12, 11, 16, 14, 12, 12, 16, 13, 12, 14, 16], start=1):
        ws.column_dimensions[ws.cell(row=2, column=i).column_letter].width = rong
    ws.freeze_panes = "B3"
    out = BytesIO()
    wb.save(out)
    out.seek(0)
    return out
