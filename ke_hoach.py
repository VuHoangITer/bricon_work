"""Kế hoạch của nhân viên và báo cáo cuối ngày.

1. ĐẦU NGÀY — bot hỏi "hôm nay bạn định làm gì" những nhân viên không có sẵn
   việc định kỳ (VD kho thì có rồi, không hỏi). Họ nhắn lại cho bot hoặc điền
   ở /cong-viec/ke-hoach, cho hôm nay hoặc cả tuần; mỗi dòng thành 1 công việc
   của đúng ngày đó. Đầu tuần thì hỏi luôn cả tuần.
2. CUỐI NGÀY — mọi Nhân viên và Quản lý bộ phận có 1 việc "Báo cáo cuối ngày",
   nộp file Word như bình thường, bot đọc cả chữ lẫn ảnh rồi chấm.

Bật/tắt và đặt giờ ở Thiết lập → AI.
"""
import re
from datetime import date, datetime, time as gio, timedelta

from flask import current_app

import services
from extensions import db
from models import (BuoiNghi, ChamCong, CongViec, DoUuTien, NguoiDung, NguonViec, TrangThai, VaiTro,
                    ViecDinhKy, gio_vn_hien_tai)

TEN_BAO_CAO = "Báo cáo cuối ngày"
GIO_HAN_MAC_DINH = "17:00"
_XA_NHAT = 14            # chỉ lên kế hoạch trước tối đa chừng này ngày
_MOI_NGAY = 15           # số việc tự lên tối đa 1 ngày
_KHOA_KE_HOACH, _KHOA_BAO_CAO = 726121, 726122
_LUOT_HOI = ((gio(8, 0), gio(10, 0)), (gio(10, 0), gio(11, 30)))   # hỏi, rồi nhắc lại 1 lần
_CACH_LUOT = timedelta(minutes=75)
TEN_THU = ("thứ Hai", "thứ Ba", "thứ Tư", "thứ Năm", "thứ Sáu", "thứ Bảy", "Chủ nhật")


def bat_hoi_dau_ngay() -> bool:
    return services.lay_cai_dat("ke_hoach_dau_ngay", "1") == "1"


def bat_bao_cao() -> bool:
    return services.lay_cai_dat("bao_cao_cuoi_ngay", "1") == "1"


def doc_gio(s) -> gio | None:
    """"16:30", "16h30", "9h" -> giờ."""
    k = re.fullmatch(r"\s*(\d{1,2})\s*(?:[:hg]\s*(\d{2})?)?\s*", str(s or "").lower())
    if not k or int(k[1]) > 23 or int(k[2] or 0) > 59:
        return None
    return gio(int(k[1]), int(k[2] or 0))


def gio_bao_cao() -> tuple[gio, gio]:
    """(giờ bot giao, giờ hạn nộp). Mặc định: hạn đúng giờ tan làm, giao
    trước đó 1 tiếng."""
    ra = gio(*current_app.config["GIO_RA"])
    truoc = (datetime.combine(date.today(), ra) - timedelta(hours=1)).time()
    giao = doc_gio(services.lay_cai_dat("bao_cao_gio_giao")) or truoc
    han = doc_gio(services.lay_cai_dat("bao_cao_gio_han")) or ra
    return (giao, han) if giao < han else (truoc, ra)


# ------------------------------------------------------------ nạp kế hoạch
def co_viec_dinh_ky(nv: NguoiDung) -> bool:
    if not nv.chuc_vu_id:
        return False
    return any(services.mau_hop_nhan_vien(m, nv) for m in
               ViecDinhKy.query.filter_by(chuc_vu_id=nv.chuc_vu_id, dang_dung=True, tu_dong=True))


def _viec_ke_hoach(nv_id: int, ngay: date):
    dau = datetime.combine(ngay, gio.min)
    return CongViec.query.filter(CongViec.nguoi_nhan_id == nv_id, CongViec.nguon == NguonViec.KE_HOACH,
                                 CongViec.trang_thai != TrangThai.HUY, CongViec.han >= dau,
                                 CongViec.han < dau + timedelta(days=1))


def nap(nv: NguoiDung, ds: list[dict]) -> tuple[list[CongViec], list[tuple[dict, str]]]:
    """Tạo việc từ kế hoạch. ds = [{tieu_de, ngay: date, gio_han: str|None, mo_ta}].
    Trả về (việc đã tạo, [(dòng, lý do không nhận)]). Dòng lỗi không làm hỏng
    các dòng khác."""
    from tu_dong_viec import giao_viec_ke_tiep_nen, trang_thai_khi_giao
    # Bấm gửi 2 lần liền nhau thì lần sau phải thấy việc lần trước đã tạo
    db.session.execute(db.select(db.func.pg_advisory_xact_lock(_KHOA_KE_HOACH, nv.id)))
    bay_gio = gio_vn_hien_tai()
    giao = services.nguoi_giao_mac_dinh(nv)
    tao, hong = [], []
    da_co: dict[date, set[str]] = {}
    for d in ds:
        ten, ngay = " ".join(str(d.get("tieu_de") or "").split())[:255], d.get("ngay")
        h = doc_gio(d.get("gio_han") or GIO_HAN_MAC_DINH)
        if len(ten) < 2:
            hong.append((d, "thiếu tên việc"))
        elif not ngay:
            hong.append((d, "ngày không hợp lệ"))
        elif not h:
            hong.append((d, "giờ không hợp lệ"))
        elif ngay < bay_gio.date() or datetime.combine(ngay, h) <= bay_gio:
            hong.append((d, f"đã qua {h:%H:%M} {ngay:%d/%m}, cho giờ khác"))
        elif ngay > bay_gio.date() + timedelta(days=_XA_NHAT):
            hong.append((d, f"chỉ lên trước tối đa {_XA_NHAT} ngày"))
        elif services.la_ngay_nghi(ngay):
            hong.append((d, f"{ngay:%d/%m} công ty nghỉ"))
        elif not giao:
            hong.append((d, "chưa có quản lý để giao việc"))
        else:
            if ngay not in da_co:
                da_co[ngay] = {v.tieu_de.lower() for v in _viec_ke_hoach(nv.id, ngay)}
            if ten.lower() in da_co[ngay]:
                hong.append((d, "đã có trong kế hoạch ngày này"))
            elif len(da_co[ngay]) >= _MOI_NGAY:
                hong.append((d, f"mỗi ngày tối đa {_MOI_NGAY} việc"))
            else:
                da_co[ngay].add(ten.lower())
                v = CongViec(tieu_de=ten, mo_ta=str(d.get("mo_ta") or "").strip()[:2000] or None,
                             han=datetime.combine(ngay, h), ngay_bat_dau=ngay, do_uu_tien=DoUuTien.THUONG,
                             nguoi_giao_id=giao.id, nguoi_nhan_id=nv.id, nguon=NguonViec.KE_HOACH,
                             trang_thai=trang_thai_khi_giao(DoUuTien.THUONG))
                db.session.add(v)
                tao.append(v)
    db.session.flush()
    for v in tao:
        services.gan_ma(v)
    db.session.commit()
    if tao:
        services.gui_nhom_ql(f"🗓 {nv.ho_ten} vừa lên kế hoạch:\n" + tom_tat(tao))
        db.session.commit()
        giao_viec_ke_tiep_nen(nv.id)
    return tao, hong


def tom_tat(ds: list[CongViec], toi_da: int = 25) -> str:
    dong, ngay = [], None
    for v in sorted(ds, key=lambda x: x.han)[:toi_da]:
        if v.han.date() != ngay:
            ngay = v.han.date()
            dong.append(f"\n{TEN_THU[ngay.weekday()].capitalize()} {ngay:%d/%m}")
        dong.append(f"• {v.han:%H:%M} [{v.ma}] {v.tieu_de[:90]}")
    if len(ds) > toi_da:
        dong.append(f"… và {len(ds) - toi_da} việc khác")
    return "\n".join(dong)


def duoc_bo(v: CongViec, nd: NguoiDung) -> bool:
    """Nhân viên tự bỏ được việc mình lên khi nó CHƯA tới lượt/tới ngày —
    việc đã giao rồi thì không, tránh bỏ việc để né quá hạn."""
    return (v.nguoi_nhan_id == nd.id and v.nguon == NguonViec.KE_HOACH
            and (v.trang_thai == TrangThai.XEP_HANG
                 or (v.trang_thai == TrangThai.MOI and v.han and v.han.date() > gio_vn_hien_tai().date())))


# ------------------------------------------------------------ nhận kế hoạch qua trò chuyện
def nap_ke_hoach(nd, viec=None, **_):
    if getattr(nd, "ra_lenh", False) or nd.vai_tro in (VaiTro.ADMIN, VaiTro.SEP):
        return {"loi": "Công cụ này để nhân viên tự lên kế hoạch. Sếp giao việc thì dùng giao_viec hoặc trang Giao việc."}
    ds = []
    for x in (viec if isinstance(viec, list) else [])[:60]:
        if not isinstance(x, dict):
            continue
        try:
            ngay = date.fromisoformat(str(x.get("ngay") or "")[:10])
        except ValueError:
            ngay = None
        ds.append({**x, "ngay": ngay})
    if not ds:
        return {"loi": "Chưa có việc nào. Hỏi lại họ định làm gì."}
    nv = db.session.get(NguoiDung, nd.id)
    tao, hong = nap(nv, ds)
    kq = {}
    if tao:
        kq["da_lam"] = [f"[{v.ma}] {v.tieu_de}, hạn {v.han:%H:%M %d/%m}" for v in tao]
        kq["luu_y"] = "Việc của hôm nay bot giao lần lượt từng việc, việc ngày sau tới ngày mới giao."
        nd.da_lam = (getattr(nd, "da_lam", None) or []) + ["Đã nạp kế hoạch:\n" + tom_tat(tao)]
    if hong:
        kq["khong_nhan"] = [{"viec": str(d.get("tieu_de") or "")[:100], "ly_do": ly_do} for d, ly_do in hong]
    return kq


def huong_dan_tro_chuyen(bay_gio: datetime | None = None) -> str:
    hn = (bay_gio or gio_vn_hien_tai()).date()
    lich = ", ".join(f"{TEN_THU[d.weekday()]} = {d.isoformat()}" for d in (hn + timedelta(days=i) for i in range(9)))
    return (
        "\nKẾ HOẠCH: khi nhân viên kể hôm nay, ngày mai hoặc tuần này họ SẼ làm gì (nhất là khi tin trước bot vừa hỏi), "
        "gọi nap_ke_hoach ngay, tách mỗi việc một dòng, giữ đúng lời họ, đừng bịa thêm việc hay chỉ tiêu. Việc lặp lại "
        "nhiều ngày thì tạo một dòng cho mỗi ngày. gio_han là giờ phải XONG: khoảng giờ 8h30-10h thì lấy 10:00; \"xong lúc, "
        "trước 10h\" thì lấy 10:00. Còn \"8h30 trả lời khách, 10h đăng bài, 15h gọi khách\" là giờ BẮT ĐẦU: hạn của mỗi "
        "việc là giờ bắt đầu việc kế tiếp cùng buổi, việc cuối buổi sáng 11:30, việc cuối ngày 17:00. Chỉ nói buổi sáng "
        f"thì 11:30, buổi chiều thì 17:00. Không nói gì về giờ thì bỏ trống gio_han, hệ thống lấy {GIO_HAN_MAC_DINH}. Luôn "
        "đọc lại hạn từng việc để họ biết. Đừng hỏi đi hỏi lại. Kể việc ĐÃ làm thì "
        "không phải kế hoạch. Nạp xong liệt kê lại ngắn gọn kèm mã. Muốn sửa hay bỏ việc đã lên thì chỉ họ vào "
        f"/cong-viec/ke-hoach.\nTra ngày: hôm nay = {hn.isoformat()}; {lich}.")


# ------------------------------------------------------------ đầu ngày: hỏi kế hoạch
def dau_tuan_lam_viec(ngay: date) -> bool:
    """Ngày làm việc đầu tiên của tuần (thứ Hai nghỉ lễ thì là thứ Ba…)."""
    return all(services.la_ngay_nghi(ngay - timedelta(days=i)) for i in range(1, ngay.weekday() + 1))


def _dang_lam_hom_nay(bay_gio: datetime, vai_tro=(VaiTro.NHAN_VIEN,)) -> list[NguoiDung]:
    """Người đã chấm vào, chưa về và không trong buổi nghỉ phép."""
    from tu_dong_viec import _dang_nghi_phep
    ds = NguoiDung.query.filter(
        NguoiDung.dang_hoat_dong.is_(True), NguoiDung.vai_tro.in_(vai_tro),
        NguoiDung.id.in_(db.select(ChamCong.nguoi_dung_id).where(
            ChamCong.ngay == bay_gio.date(), ChamCong.gio_vao.isnot(None), ChamCong.gio_ra.is_(None)))).all()
    return [n for n in ds if not _dang_nghi_phep(n.id, bay_gio)]


def hoi_dau_ngay(bay_gio: datetime) -> int:
    if not bat_hoi_dau_ngay() or services.la_ngay_nghi(bay_gio.date()):
        return 0
    khung = next((datetime.combine(bay_gio.date(), tu) for tu, den in _LUOT_HOI if tu <= bay_gio.time() < den), None)
    if not khung:
        return 0
    from bot_zalo import _gui, bat_tra_loi
    link, so = f"{current_app.config['BASE_URL']}/cong-viec/ke-hoach", 0
    ca_tuan = dau_tuan_lam_viec(bay_gio.date())
    for nv in _dang_lam_hom_nay(bay_gio):
        truoc = nv.hoi_ke_hoach_luc
        if (not nv.zalo_group_id or (truoc and (truoc >= khung or bay_gio - truoc < _CACH_LUOT))
                or co_viec_dinh_ky(nv) or _viec_ke_hoach(nv.id, bay_gio.date()).first()):
            continue
        # Giữ lượt trước khi gửi: cron và web có thể chạy cùng lúc
        giu = NguoiDung.query.filter(NguoiDung.id == nv.id, NguoiDung.hoi_ke_hoach_luc.is_(None) if truoc is None
                                     else NguoiDung.hoi_ke_hoach_luc == truoc).update(
            {"hoi_ke_hoach_luc": bay_gio}, synchronize_session=False)
        db.session.commit()
        if not giu:
            continue
        if truoc and truoc.date() == bay_gio.date():
            hoi = "🗓 Mình chưa nhận được kế hoạch hôm nay của bạn. Bạn định làm những việc gì, xong lúc mấy giờ?"
        elif ca_tuan:
            hoi = ("🗓 Chào bạn, tuần mới rồi. Tuần này bạn định làm gì, từng ngày ra sao? Chưa rõ cả tuần thì cho mình "
                   "biết việc hôm nay trước cũng được.")
        else:
            hoi = "🗓 Chào bạn, hôm nay bạn định làm những việc gì, xong lúc mấy giờ?"
        if bat_tra_loi():
            hoi += ("\n\nNhắn lại cho mình ở đây (trong nhóm thì nhớ tag mình), ví dụ:\n"
                    "trả lời tin nhắn khách xong 9h30, đăng bài Facebook xong 11h, gọi 20 khách cũ xong 16h\n\nHoặc điền ở đây:\n")
        else:
            hoi += "\n\nBạn điền ở đây nhé:\n"
        _gui(nv.zalo_group_id, services._ghi_ten_neu_chung_nhom(nv, hoi + link), nguoi_dung=nv)
        so += 1
    return so


# ------------------------------------------------------------ cuối ngày: báo cáo
_YEU_CAU_BAO_CAO = (
    "Nộp file Word báo cáo công việc ngày {ngay:%d/%m/%Y}, gồm:\n"
    "1. Lịch làm việc trong ngày, đánh dấu việc đã xong.\n"
    "2. Kết quả so với chỉ tiêu (mục tiêu bao nhiêu, làm được bao nhiêu).\n"
    "3. Việc còn tồn, lý do và khi nào làm tiếp.\n"
    "4. Ảnh chụp hoặc link chứng minh cho từng việc.")


def _nguoi_giao_bao_cao(nv: NguoiDung) -> NguoiDung | None:
    """Báo cáo của quản lý thì Ban giám đốc đứng tên, không để quản lý cùng
    bộ phận chấm lẫn nhau."""
    if nv.vai_tro == VaiTro.QUAN_LY:
        sep = NguoiDung.query.filter_by(vai_tro=VaiTro.SEP, dang_hoat_dong=True).order_by(NguoiDung.id).first()
        if sep:
            return sep
    return services.nguoi_giao_mac_dinh(nv)


def tao_bao_cao(bay_gio: datetime) -> int:
    """Tạo việc báo cáo của hôm nay cho nhân viên, quản lý đang đi làm. Gọi bao nhiêu
    lần cũng chỉ có 1 việc mỗi người mỗi ngày."""
    giao_luc, han = gio_bao_cao()
    if (not bat_bao_cao() or not giao_luc <= bay_gio.time() < han or services.la_ngay_nghi(bay_gio.date())
            or services.cong_ty_nghi_buoi(bay_gio.date(), BuoiNghi.CHIEU)):
        return 0
    if not db.session.scalar(db.select(db.func.pg_try_advisory_xact_lock(_KHOA_BAO_CAO))):
        return 0  # tiến trình khác đang tạo
    dau = datetime.combine(bay_gio.date(), gio.min)
    da_co = {i for (i,) in db.session.query(CongViec.nguoi_nhan_id).filter(
        CongViec.nguon == NguonViec.BAO_CAO, CongViec.han >= dau, CongViec.han < dau + timedelta(days=1))}
    moi = []
    for nv in _dang_lam_hom_nay(bay_gio, (VaiTro.NHAN_VIEN, VaiTro.QUAN_LY)):
        giao = _nguoi_giao_bao_cao(nv) if nv.id not in da_co else None
        if giao:
            # Giao thẳng, không xếp hàng: còn việc dở vẫn phải báo cáo đúng giờ
            v = CongViec(tieu_de=TEN_BAO_CAO, mo_ta=_YEU_CAU_BAO_CAO.format(ngay=bay_gio),
                         han=datetime.combine(bay_gio.date(), han), do_uu_tien=DoUuTien.THAP, nguoi_giao_id=giao.id,
                         nguoi_nhan_id=nv.id, trang_thai=TrangThai.MOI, giao_luc=bay_gio, nguon=NguonViec.BAO_CAO)
            db.session.add(v)
            moi.append(v)
    db.session.flush()
    for v in moi:
        services.gan_ma(v)
    db.session.commit()  # nhả khoá trước khi nhắn Zalo
    for v in moi:
        services.gui_cho_nhan_vien(
            v.nguoi_nhan, f"📝 Tới giờ làm báo cáo cuối ngày rồi bạn.\n\n[{v.ma}] {v.tieu_de}\nHạn: {v.han:%H:%M} hôm nay\n\n"
                          "File Word cần có: lịch làm việc, kết quả so với chỉ tiêu, việc còn tồn, ảnh hoặc link chứng "
                          f"minh. Nộp file ở đây:\n{v.link}", v)
    db.session.commit()
    return len(moi)


HUONG_DAN_CHAM_BAO_CAO = (
    "\n\nĐÂY LÀ BÁO CÁO CUỐI NGÀY, thường là file Word có chữ, bảng và ảnh chen giữa. Cách chấm:\n"
    "- Ngày ghi TRONG báo cáo phải đúng ngày_bao_cao. Sai ngày thì nói rõ; nếu là báo cáo của ngày khác nộp lại thì 1 sao. "
    "Không xét tên file.\n"
    "- So từng việc giữa mục tiêu và thực tế. Việc không đạt chỉ tiêu, bỏ trống hoặc làm việc khác thay thế thì phải có "
    "lý do; nêu đúng tên việc đó trong nhận xét.\n"
    "- Nhìn từng ảnh xem có đúng là bằng chứng cho mục đặt cạnh nó không. Trước khi nói số liệu "
    "không khớp phải tính kỹ: nhiều ảnh thường là nhiều kênh, tài khoản khác nhau nên số khác nhau là bình thường; một "
    "buổi bị ngắt thành nhiều phiên thì cộng các phiên cùng buổi lại; lệch dưới 15% coi như khớp. Chỉ nêu khi lệch rõ và "
    "phải ghi cụ thể hai con số; không chắc thì không nhắc tới. Link thì bạn không mở được, chỉ ghi nhận là có link, đừng nói đã kiểm tra.\n"
    "- Đối chiếu với viec_trong_he_thong: việc chưa xong ở đó mà báo cáo không nhắc tới thì nêu ra. Danh sách rỗng thì bỏ "
    "qua, không trừ điểm.\n"
    "- Đủ lịch, kết quả, việc tồn và bằng chứng = 3 sao. Thêm số liệu cụ thể và kế hoạch xử lý việc tồn = 4 sao. Có chỉ "
    "tiêu chính bỏ hẳn mà không nêu lý do và khi nào làm tiếp thì tối đa 2 sao.\n"
    "- nhan_xet được dài tới 5 câu.")


def du_lieu_cham_bao_cao(v: CongViec) -> dict:
    ngay = (v.han or v.tao_luc).date()
    dau = datetime.combine(ngay, gio.min)
    ds = CongViec.query.filter(CongViec.nguoi_nhan_id == v.nguoi_nhan_id, CongViec.id != v.id,
                               CongViec.trang_thai != TrangThai.HUY, CongViec.han >= dau,
                               CongViec.han < dau + timedelta(days=1)).order_by(CongViec.han).limit(25).all()
    return {"nguoi_bao_cao": v.nguoi_nhan.ho_ten, "ngay_bao_cao": f"{TEN_THU[ngay.weekday()]} {ngay:%d/%m/%Y}",
            "viec_trong_he_thong": [{"viec": x.tieu_de[:120], "han": f"{x.han:%H:%M}", "trang_thai": x.ten_trang_thai}
                                    for x in ds]}


def chay(bay_gio: datetime | None = None):
    """Gọi mỗi 5 phút (cron) — tự biết tới giờ nào thì làm gì."""
    bay_gio = bay_gio or gio_vn_hien_tai()
    hoi_dau_ngay(bay_gio)
    tao_bao_cao(bay_gio)
