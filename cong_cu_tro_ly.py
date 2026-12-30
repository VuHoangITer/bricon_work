"""Công cụ tra cứu dữ liệu cho Trợ lý AI (function calling), dùng chung cho
khung chat trên web và bot Zalo.

Quy tắc: phạm vi dữ liệu LUÔN lấy theo người hỏi (nd), không nhận từ AI — AI
chỉ truyền được bộ lọc. Phân quyền giống hệt các trang web tương ứng.
"""
from datetime import date, datetime, timedelta

import services
from extensions import db
from ke_hoach import nap_ke_hoach
from models import (BienBanPhat, ChamCong, CongViec, DonTu, GhiNhoAI, NguoiDung, ThanhToanCongNo, ThongBao,
                    TrangThai, VaiTro, gio_vn_hien_tai, ngay_vn_hien_tai)

_TOI_DA = 40


class PhamViZalo:
    """nd khi hỏi qua Zalo. Mọi quyền tính lại trên vai trò của lớp này:
    - ca_nhan: chỉ như nhân viên thường (chưa rõ ai nhắn, hoặc nhóm có người
      khác cùng đọc) dù người đó là quản lý/sếp.
    - kenh_chung: đang ở nhóm nhiều người -> không trả lời chuyện lương.
    - nguoi_that: tài khoản thật đã liên kết (None nếu chưa biết là ai).
    - ra_lenh: tin từ nhóm Quản lý -> quyền Ban giám đốc, được ra lệnh (lenh_sep)."""

    def __init__(self, nd: NguoiDung, ca_nhan: bool, kenh_chung: bool, nguoi_that: NguoiDung | None,
                 ra_lenh: bool = False):
        self._goc, self.kenh_chung, self.nguoi_that = nd, kenh_chung, nguoi_that
        self.ra_lenh, self.ten_ra_lenh, self.da_lam = ra_lenh, nd.ho_ten, []
        if ra_lenh:
            self.vai_tro = VaiTro.SEP
        if ca_nhan:
            self.vai_tro = VaiTro.NHAN_VIEN
            for quyen in ("nap_kien_thuc_ai", "quan_ly_giay_to", "quyen_lap_bien_ban", "quyen_tinh_luong",
                          "quyen_cham_cong"):
                setattr(self, quyen, False)

    def __getattr__(self, ten):
        # Thuộc tính/hàm viết trong lớp NguoiDung phải chạy với self = lớp
        # này, nếu không sẽ tính theo vai trò gốc.
        khai_bao = NguoiDung.__dict__.get(ten)
        if isinstance(khai_bao, property):
            return khai_bao.fget(self)
        if callable(khai_bao) and hasattr(khai_bao, "__get__") and hasattr(khai_bao, "__code__"):
            return khai_bao.__get__(self)
        return getattr(self._goc, ten)


def _pham_vi(nd, toan_cty: bool = False) -> set[int] | None:
    """Id những người nd được xem; None = cả công ty."""
    if nd.la_admin_sep or toan_cty:
        return None
    ids = {nd.id}
    if nd.la_quan_ly and nd.ds_bo_phan_id:
        ids |= {i for (i,) in db.session.query(NguoiDung.id).filter(NguoiDung.thuoc_bo_phan(nd.ds_bo_phan_id))}
    return ids


def _loc_nguoi(q, cot, nd, ten: str | None, toan_cty: bool = False):
    ids = _pham_vi(nd, toan_cty)
    if ids is not None:
        q = q.filter(cot.in_(ids))
    if ten and str(ten).strip():
        q = q.filter(cot.in_(_id_theo_ten(ten)))
    return q


def _id_theo_ten(ten: str) -> list[int]:
    from dich_vu_ai import _chuan_hoa_khong_dau
    can = _chuan_hoa_khong_dau(str(ten))
    return [n.id for n in NguoiDung.query.all()
            if can in _chuan_hoa_khong_dau(n.ho_ten) or can == _chuan_hoa_khong_dau(n.ma_dinh_danh)]


def _ngay(s, mac_dinh: date | None = None) -> date | None:
    try:
        return date.fromisoformat(str(s).strip()[:10]) if s else mac_dinh
    except ValueError:
        return mac_dinh


def _khoang(tu, den, so_ngay: int) -> tuple[date, date]:
    d_den = _ngay(den, ngay_vn_hien_tai())
    return _ngay(tu, d_den - timedelta(days=so_ngay)), d_den


def _dau(d: date) -> datetime:
    return datetime.combine(d, datetime.min.time())


def _cat(s, n: int = 300) -> str:
    return " ".join(str(s or "").split())[:n]


def tra_cuu_cong_viec(nd, ten_nhan_vien=None, trang_thai=None, tu_khoa=None, tu_ngay=None, den_ngay=None, **_):
    q = CongViec.query.filter(CongViec.trang_thai != TrangThai.HUY)
    ids = _pham_vi(nd)
    if ids is not None:
        q = q.filter(db.or_(CongViec.nguoi_nhan_id.in_(ids), CongViec.nguoi_giao_id == nd.id))
    if not nd.la_quan_ly:  # việc đang xếp hàng chưa giao thì nhân viên chưa được biết
        q = q.filter(CongViec.trang_thai != TrangThai.XEP_HANG)
    if ten_nhan_vien:
        q = q.filter(CongViec.nguoi_nhan_id.in_(_id_theo_ten(ten_nhan_vien)))
    if tu_khoa:
        k = str(tu_khoa).strip()
        q = q.filter(db.or_(CongViec.tieu_de.ilike(f"%{k}%"), CongViec.mo_ta.ilike(f"%{k}%"), CongViec.ma == k.upper()))
    if trang_thai == "qua_han":
        q = q.filter(CongViec.trang_thai.in_(TrangThai.CHUA_XONG), CongViec.han < gio_vn_hien_tai())
    elif trang_thai in TrangThai.NHAN:
        q = q.filter(CongViec.trang_thai == trang_thai)
    elif trang_thai == "chua_xong":
        q = q.filter(CongViec.trang_thai.in_(TrangThai.CHUA_XONG))
    moc = db.func.coalesce(CongViec.hoan_thanh_luc, CongViec.han, CongViec.tao_luc)
    if _ngay(tu_ngay):
        q = q.filter(moc >= _dau(_ngay(tu_ngay)))
    if _ngay(den_ngay):
        q = q.filter(moc < _dau(_ngay(den_ngay) + timedelta(days=1)))
    tong = q.count()
    return {"tong": tong, "chi_hien": min(tong, _TOI_DA), "viec": [{
        "ma": v.ma, "ten": v.tieu_de, "nguoi_lam": v.nguoi_nhan.ho_ten, "nguoi_giao": v.nguoi_giao.ho_ten,
        "trang_thai": v.ten_trang_thai, "han": f"{v.han:%H:%M %d/%m/%Y}" if v.han else None, "qua_han": v.qua_han,
        "sao": v.so_sao_cuoi, "nhan_xet": _cat(v.danh_gia[-1].ghi_chu, 200) if v.danh_gia else None,
        "yeu_cau": _cat(v.mo_ta, 200), "duong_dan": f"/viec/{v.id}",
    } for v in q.order_by(moc.desc()).limit(_TOI_DA)]}


def tra_cuu_cham_cong(nd, ten_nhan_vien=None, tu_ngay=None, den_ngay=None, **_):
    tu, den = _khoang(tu_ngay, den_ngay, 7)
    q = ChamCong.query.filter(ChamCong.ngay >= tu, ChamCong.ngay <= den)
    q = _loc_nguoi(q, ChamCong.nguoi_dung_id, nd, ten_nhan_vien, nd.cham_cong_toan_cty)
    ds = q.order_by(ChamCong.ngay.desc()).all()
    tong: dict[str, dict] = {}
    for c in ds:
        o = tong.setdefault(c.nguoi_dung.ho_ten, {"cong": 0.0, "di_tre": 0, "ve_som": 0, "nghi_khong_phep": 0})
        o["cong"] += services.gio_cong_trong_ngay(c)
        o["di_tre"] += bool(c.di_tre and not c.tre_co_phep)
        o["ve_som"] += bool(c.ve_som and not c.som_co_phep)
        o["nghi_khong_phep"] += bool(c.nghi_khong_phep)
    return {"tu": f"{tu:%d/%m/%Y}", "den": f"{den:%d/%m/%Y}", "tong_theo_nguoi": tong,
            "chi_tiet_moi_nhat": [{
                "ten": c.nguoi_dung.ho_ten, "ngay": f"{c.ngay:%d/%m}",
                "vao": f"{c.gio_vao:%H:%M}" if c.gio_vao else None, "ra": f"{c.gio_ra:%H:%M}" if c.gio_ra else None,
                "tre_phut": c.so_phut_tre if c.di_tre else 0, "som_phut": c.so_phut_som if c.ve_som else 0,
                "nghi_khong_phep": bool(c.nghi_khong_phep)} for c in ds[:60]]}


def tra_cuu_kpi(nd, ten_nhan_vien=None, tu_ngay=None, den_ngay=None, **_):
    den = _ngay(den_ngay, ngay_vn_hien_tai())
    tu = _ngay(tu_ngay, den.replace(day=1))
    ids = _pham_vi(nd)
    ten = set(_id_theo_ten(ten_nhan_vien)) if ten_nhan_vien else None
    return {"tu": f"{tu:%d/%m/%Y}", "den": f"{den:%d/%m/%Y}", "kpi": [
        {"ten": b["ho_ten"], "sao_tb": b["sao_tb"], "xep_loai": b["xep_loai"], "hang": b["hang"],
         "tong_viec": b["tong_viec"], "da_danh_gia": b["da_danh_gia"], "cho_duyet": b["cho_duyet"]}
        for b in services.tinh_kpi(tu, den)
        if (ids is None or b["nguoi_dung_id"] in ids) and (ten is None or b["nguoi_dung_id"] in ten)]}


def tra_cuu_don_tu(nd, ten_nhan_vien=None, trang_thai=None, tu_ngay=None, den_ngay=None, **_):
    q = _loc_nguoi(DonTu.query, DonTu.nguoi_dung_id, nd, ten_nhan_vien)
    if trang_thai in ("cho_duyet", "da_duyet", "tu_choi"):
        q = q.filter(DonTu.trang_thai == trang_thai)
    if _ngay(tu_ngay):
        q = q.filter(db.func.coalesce(DonTu.ngay_den, DonTu.ngay) >= _ngay(tu_ngay))
    if _ngay(den_ngay):
        q = q.filter(DonTu.ngay <= _ngay(den_ngay))
    return {"tong": q.count(), "don": [{
        "ten": d.nguoi_dung.ho_ten, "loai": d.ten_loai, "ngay": f"{d.ngay:%d/%m/%Y}",
        "den_ngay": f"{d.ngay_den:%d/%m/%Y}" if d.ngay_den else None, "buoi": d.buoi, "ly_do": _cat(d.ly_do, 200),
        "trang_thai": d.ten_trang_thai, "y_kien": _cat(d.y_kien_duyet, 200),
    } for d in q.order_by(DonTu.tao_luc.desc()).limit(_TOI_DA)]}


def tra_cuu_cong_no(nd, tu_khoa=None, ten_nguoi_khai=None, tu_ngay=None, den_ngay=None, **_):
    from views.cong_no import duoc_vao, khong_dau
    if not duoc_vao(nd):
        return {"loi": "Người hỏi không có quyền xem công nợ."}
    q = _loc_nguoi(ThanhToanCongNo.query, ThanhToanCongNo.nguoi_tao_id, nd, ten_nguoi_khai)
    if tu_khoa:
        q = q.filter(ThanhToanCongNo.tim_kiem.like(f"%{khong_dau(str(tu_khoa))}%"))
    if _ngay(tu_ngay):
        q = q.filter(ThanhToanCongNo.tao_luc >= _dau(_ngay(tu_ngay)))
    if _ngay(den_ngay):
        q = q.filter(ThanhToanCongNo.tao_luc < _dau(_ngay(den_ngay) + timedelta(days=1)))
    return {"tong": q.count(), "luu_y": "Phiếu không ghi số tiền, số tiền nằm trong ảnh chuyển khoản.", "phieu": [{
        "khach": c.ten_kh, "ma_don": c.ma_don, "ghi_chu": c.ghi_chu, "nguoi_khai": c.nguoi_tao.ho_ten,
        "luc": f"{c.tao_luc:%H:%M %d/%m/%Y}", "duong_dan": f"/cong-no/{c.id}",
    } for c in q.order_by(ThanhToanCongNo.tao_luc.desc()).limit(_TOI_DA)]}


def tra_cuu_bien_ban(nd, ten_nhan_vien=None, tu_ngay=None, den_ngay=None, **_):
    q = _loc_nguoi(BienBanPhat.query, BienBanPhat.nguoi_vi_pham_id, nd, ten_nhan_vien, nd.bien_ban_toan_cty)
    if _ngay(tu_ngay):
        q = q.filter(BienBanPhat.ngay_vi_pham >= _ngay(tu_ngay))
    if _ngay(den_ngay):
        q = q.filter(BienBanPhat.ngay_vi_pham <= _ngay(den_ngay))
    return {"tong": q.count(), "bien_ban": [{
        "so": b.so_bien_ban, "ten": b.nguoi_vi_pham.ho_ten, "loi": b.ten_loi, "ngay": f"{b.ngay_vi_pham:%d/%m/%Y}",
        "so_tien": b.so_tien, "trang_thai": b.ten_trang_thai, "noi_dung": _cat(b.noi_dung, 200),
    } for b in q.order_by(BienBanPhat.ngay_vi_pham.desc()).limit(_TOI_DA)]}


def tra_cuu_luong(nd, thang=None, ten_nhan_vien=None, **_):
    if getattr(nd, "kenh_chung", False):
        return {"loi": "Không nói chuyện lương trong nhóm. Bảo người hỏi nhắn riêng cho bot hoặc xem trên web "
                       "mục Lương của tôi (/luong/cua-toi)."}
    hn = ngay_vn_hien_tai()
    try:
        nam, thg = (int(x) for x in str(thang).split("-")[:2]) if thang else (hn.year, hn.month)
        date(nam, thg, 1)
    except (ValueError, TypeError):
        return {"loi": "Tháng phải ở dạng YYYY-MM."}
    if (nam, thg) > (hn.year, hn.month):
        return {"loi": "Tháng này chưa tới."}
    if nd.duoc_tinh_luong:
        q = NguoiDung.query.filter(NguoiDung.vai_tro.notin_((VaiTro.ADMIN, VaiTro.SEP)))
        q = (q.filter(NguoiDung.id.in_(_id_theo_ten(ten_nhan_vien))) if ten_nhan_vien
             else q.filter(NguoiDung.dang_hoat_dong.is_(True)))
        ds = q.order_by(NguoiDung.ho_ten).limit(60).all()
    elif ten_nhan_vien and nd.id not in _id_theo_ten(ten_nhan_vien):
        return {"loi": "Người hỏi chỉ được xem lương của chính mình."}
    else:
        ds = [db.session.get(NguoiDung, nd.id)]
    kq = []
    for n in ds:
        p = services.tinh_luong(n, nam, thg)
        if p:
            o = {"ten": n.ho_ten, "cong": p["cong"], "cong_chuan": p["cong_chuan"], "thu_nhap": round(p["thu"]),
                 "thuong": p["thuong"], "tam_ung": p["tam_ung"], "phat": p["phat"], "thuc_linh": round(p["thuc_linh"])}
            if len(ds) == 1:
                o["ngay_thieu_cong"] = [{"ngay": f"{x['ngay']:%d/%m}", "ly_do": x["ly_do"], "tru": x["tru"]}
                                        for x in p["ngay_thieu"]]
            kq.append(o)
    return {"thang": f"{thg:02d}/{nam}", "tam_tinh_den_hom_nay": (nam, thg) == (hn.year, hn.month),
            "luong": kq or "Chưa gán vị trí lương nên chưa tính được."}


def tra_cuu_nhan_su(nd, ten_nhan_vien=None, **_):
    ids = _pham_vi(nd)
    q = NguoiDung.query.filter(NguoiDung.dang_hoat_dong.is_(True))
    if ten_nhan_vien:
        q = q.filter(NguoiDung.id.in_(_id_theo_ten(ten_nhan_vien)))
    kq = []
    for n in q.order_by(NguoiDung.ho_ten).limit(80):
        o = {"ten": n.ho_ten, "chuc_vu": n.chuc_vu.ten if n.chuc_vu else None, "bo_phan": n.ten_cac_bo_phan,
             "vai_tro": n.ten_vai_tro}
        if ids is None or n.id in ids:
            o |= {"ma": n.ma_dinh_danh, "dien_thoai": n.so_dien_thoai, "giai_doan": n.ten_giai_doan,
                  "ngay_vao_lam": f"{n.ngay_vao_lam:%d/%m/%Y}" if n.ngay_vao_lam else None,
                  "sinh_nhat": f"{n.ngay_sinh:%d/%m}" if n.ngay_sinh else None}
        kq.append(o)
    return {"nhan_su": kq}


def tra_cuu_thong_bao(nd, **_):
    kq = []
    for t in ThongBao.query.order_by(ThongBao.tao_luc.desc()).limit(40):
        if nd.la_quan_ly or t.gui_tat_ca or any(x.get("id") == nd.id for x in t.nguoi_nhan):
            kq.append({"luc": f"{t.tao_luc:%H:%M %d/%m/%Y}", "nguoi_gui": t.nguoi_dang.ho_ten, "noi_dung": _cat(t.noi_dung, 600)})
    return {"thong_bao": kq[:10]}


# ------------------------------------------------------------ học dần
def ghi_nho(nd, noi_dung=None, loai=None, chi_quan_ly=None, **_):
    nguoi = nd if getattr(nd, "ra_lenh", False) else getattr(nd, "nguoi_that", nd)
    noi_dung = _cat(noi_dung, 1000)
    if not nguoi:
        return {"loi": "Chưa biết ai đang nhắn nên chưa ghi nhớ được. Nhờ họ liên kết Zalo ở Hồ sơ của tôi."}
    if len(noi_dung) < 8:
        return {"loi": "Nội dung cần nhớ quá ngắn."}
    duyet_luon = nguoi.la_admin_sep
    db.session.add(GhiNhoAI(
        loai="cach_cham" if loai == "cach_cham" else "kien_thuc", noi_dung=noi_dung,
        # Người thường đề xuất: để người duyệt quyết định ai được biết
        chi_quan_ly=bool(chi_quan_ly) if duyet_luon else True,
        trang_thai=GhiNhoAI.DANG_DUNG if duyet_luon else GhiNhoAI.CHO_DUYET, nguoi_tao_id=nguoi.id))
    db.session.flush()
    return {"ket_qua": "Đã nhớ." if duyet_luon else "Đã ghi lại, chờ Ban giám đốc duyệt rồi mới dùng."}


def xem_tep(nd, ma_tep=None, **_):
    from bot_zalo import xem_tep as mo
    return mo(nd, ma_tep)


def bao_chua_biet(nd, cau_hoi=None, **_):
    cau_hoi = _cat(cau_hoi, 500)
    if len(cau_hoi) < 5:
        return {"loi": "Thiếu câu hỏi."}
    if not GhiNhoAI.query.filter_by(loai="cau_hoi", noi_dung=cau_hoi).first():
        db.session.add(GhiNhoAI(loai="cau_hoi", noi_dung=cau_hoi, trang_thai=GhiNhoAI.CHO_DUYET, nguoi_tao_id=nd.id))
        db.session.flush()
    return {"ket_qua": "Đã ghi lại để sếp bổ sung kiến thức."}


def nhan_sep(nd, noi_dung=None, **_):
    noi_dung = _cat(noi_dung, 800)
    if not noi_dung:
        return {"loi": "Thiếu nội dung."}
    nguoi = getattr(nd, "nguoi_that", nd)
    ten = nguoi.ho_ten if nguoi else f"Nhóm Zalo của {nd.ho_ten}"
    ok = services.gui_nhom_ql(f"💬 {ten} nhắn qua bot:\n\n{noi_dung}")
    return {"ket_qua": "Đã chuyển tới nhóm Quản lý." if ok else "Gửi không được, bảo họ báo sếp trực tiếp."}


_NGAY = {"tu_ngay": ("string", "Từ ngày, YYYY-MM-DD"), "den_ngay": ("string", "Đến hết ngày, YYYY-MM-DD")}
_TEN = {"ten_nhan_vien": ("string", "Tên hoặc một phần tên nhân viên; bỏ trống = mọi người trong phạm vi được xem")}

_KHAI_BAO = [
    (tra_cuu_cong_viec, "Tra cứu công việc: ai làm gì, trạng thái, hạn, số sao, nhận xét. Dùng khi dữ liệu có sẵn "
     "không đủ (việc ngày khác, việc cũ, tìm theo tên/mã).",
     {**_TEN, "trang_thai": ("string", "Một trong: xep_hang, moi, dang_lam, cho_duyet, lam_lai, hoan_thanh, "
                             "qua_han, chua_xong"),
      "tu_khoa": ("string", "Từ khoá trong tên/mô tả, hoặc mã việc VD V1234"), **_NGAY}),
    (tra_cuu_cham_cong, "Chấm công theo ngày: giờ vào/ra, đi trễ, về sớm, số công. Mặc định 7 ngày qua.",
     {**_TEN, **_NGAY}),
    (tra_cuu_kpi, "KPI (sao trung bình, xếp hạng) trong khoảng ngày. Mặc định từ đầu tháng này.", {**_TEN, **_NGAY}),
    (tra_cuu_don_tu, "Đơn từ: xin nghỉ, đi trễ/về sớm, bổ sung công, công tác, tăng ca, đổi ca.",
     {**_TEN, "trang_thai": ("string", "cho_duyet, da_duyet hoặc tu_choi"), **_NGAY}),
    (tra_cuu_cong_no, "Phiếu khách thanh toán công nợ: tìm theo tên khách, mã đơn, ghi chú.",
     {"tu_khoa": ("string", "Tên khách, mã đơn hoặc ghi chú"), "ten_nguoi_khai": ("string", "Tên nhân viên khai phiếu"),
      **_NGAY}),
    (tra_cuu_bien_ban, "Biên bản vi phạm và tiền phạt.", {**_TEN, **_NGAY}),
    (tra_cuu_luong, "Lương tháng: công, thu nhập, thưởng, tạm ứng, phạt, thực lĩnh, ngày bị trừ.",
     {"thang": ("string", "YYYY-MM, bỏ trống = tháng này"), **_TEN}),
    (tra_cuu_nhan_su, "Danh bạ nhân sự: chức vụ, bộ phận, điện thoại, ngày vào làm.", _TEN),
    (tra_cuu_thong_bao, "10 thông báo nội bộ gần nhất người hỏi nhận được.", {}),
    (ghi_nho, "Ghi nhớ lâu dài điều người dùng DẠY về công ty, quy trình, cách làm, hoặc cách chấm điểm công việc. "
     "Chỉ gọi khi họ nói rõ muốn bot nhớ, hoặc đang sửa một điều bot nói sai. Viết lại thành 1 câu đầy đủ, tự hiểu "
     "được. Không ghi chuyện nhất thời, không ghi số liệu của một người (đi làm, đi trễ, KPI, lương, việc).",
     {"noi_dung": ("string", "Điều cần nhớ"),
      "loai": ("string", "cach_cham nếu là quy tắc chấm sao công việc, còn lại kien_thuc"),
      "chi_quan_ly": ("boolean", "true nếu nhắc tới tiền, lương, đánh giá về một người, hoặc chuyện chỉ quản lý nên biết")}),
    (nap_ke_hoach, "Nhân viên nói mình SẼ làm gì hôm nay, ngày mai hoặc trong tuần thì nạp thành công việc của chính họ. "
     "Không dùng cho việc đã làm xong hay việc giao cho người khác.",
     {"viec": ({"type": "array", "items": {"type": "object", "properties": {
         "tieu_de": {"type": "string", "description": "Tên việc ngắn gọn, giữ số lượng họ nói"},
         "ngay": {"type": "string", "description": "YYYY-MM-DD"},
         "gio_han": {"type": "string", "description": "Giờ phải xong HH:MM; họ không nói thì bỏ trống"},
         "mo_ta": {"type": "string", "description": "Chi tiết thêm nếu họ có nói"}},
         "required": ["tieu_de", "ngay"]}}, "Mỗi việc của mỗi ngày là 1 phần tử")}),
    (xem_tep, "Mở tệp hoặc ảnh người dùng gửi trong cuộc trò chuyện Zalo này để đọc, đánh giá, tóm tắt.",
     {"ma_tep": ("integer", "Mã trong danh sách TỆP GẦN ĐÂY")}),
    (bao_chua_biet, "Gọi khi được hỏi về công ty/quy trình/sản phẩm mà không có dữ liệu để trả lời, để sếp bổ sung.",
     {"cau_hoi": ("string", "Câu hỏi, viết gọn và đầy đủ")}),
    (nhan_sep, "Chuyển lời tới nhóm Quản lý khi nhân viên báo vướng mắc cần sếp xử lý, hoặc nhờ nhắn sếp. Nếu họ "
     "chưa nhờ thì hỏi họ có muốn chuyển không trước khi gọi.",
     {"noi_dung": ("string", "Nội dung cần chuyển, giữ đúng ý người nhắn")}),
]

KHAI_BAO_CONG_CU = [{"type": "function", "function": {
    "name": ham.__name__, "description": mo_ta,
    "parameters": {"type": "object", "properties": {k: {**(kieu if isinstance(kieu, dict) else {"type": kieu}), "description": mt}
                                                    for k, (kieu, mt) in tham_so.items()}},
}} for ham, mo_ta, tham_so in _KHAI_BAO]
CAC_HAM = {ham.__name__: ham for ham, _, _ in _KHAI_BAO}
