import base64
import binascii
import os
from datetime import date, datetime, timedelta

from flask import (Blueprint, Response, abort, current_app, flash, redirect,
                   render_template, request, send_file, url_for)
from flask_login import current_user, login_required

import services
from extensions import db
from models import (BuoiNghi, ChamCong, DiemChamCong, DonTu, LoaiDonTu, NguoiDung, PhanLoaiNghi,
                    TrangThaiDonTu, VaiTro, XinNghi, gio_vn_hien_tai, ngay_vn_hien_tai)

bp = Blueprint("attendance", __name__, url_prefix="/cham-cong")


def _toa_do_tu_form():
    try:
        lat = float(request.form["lat"])
        lng = float(request.form["lng"])
    except (KeyError, ValueError, TypeError):
        return None, None, None
    do_chinh_xac = request.form.get("do_chinh_xac", type=float) or 9999.0
    return lat, lng, do_chinh_xac


def _thong_bao_ngoai_pham_vi(diem, kc) -> str:
    o_dau = f" — {diem.ten}" if diem else ""
    return (f"Vị trí ngoài phạm vi cho phép (cách {kc:.0f}m điểm gần nhất{o_dau}). "
            f"Ra đúng khu vực rồi chấm công lại.")


def _lich_thang(nd, ngay_hn) -> dict:
    """Dữ liệu lịch công tháng của nhân viên nd (?thang=YYYY-MM, mặc định
    tháng hiện tại) — dùng chung cho trang của chính mình và trang quản lý
    xem 1 nhân viên."""
    try:
        nam, thg = (int(x) for x in (request.args.get("thang") or ngay_hn.strftime("%Y-%m")).split("-"))
        dau = date(nam, thg, 1)
    except ValueError:
        dau = ngay_hn.replace(day=1)
    cuoi = (dau + timedelta(days=32)).replace(day=1)

    cc_thang = {c.ngay: c for c in ChamCong.query.filter(
        ChamCong.nguoi_dung_id == nd.id, ChamCong.ngay >= dau, ChamCong.ngay < cuoi)}
    nghi_thang = {}
    for x in XinNghi.query.filter(XinNghi.nguoi_dung_id == nd.id,
                                  XinNghi.ngay >= dau, XinNghi.ngay < cuoi):
        nghi_thang.setdefault(x.ngay, []).append(x)
    don_thang = {}
    for d in DonTu.query.filter(DonTu.nguoi_dung_id == nd.id,
                                DonTu.trang_thai.in_((TrangThaiDonTu.CHO_DUYET, TrangThaiDonTu.DA_DUYET)),
                                DonTu.ngay >= dau, DonTu.ngay < cuoi):
        don_thang.setdefault(d.ngay, []).append(d)

    o_ngay, dem = [], {"dung": 0, "tre": 0, "som": 0, "thieu_ra": 0, "nghi_phep": 0, "nghi_kp": 0}
    d = dau
    while d < cuoi:
        c, nghi = cc_thang.get(d), nghi_thang.get(d, [])
        ra = None  # tình trạng giờ RA, ghi nhận riêng với giờ vào
        if c and c.gio_vao and d <= ngay_hn:
            # Giờ vào: đúng giờ / đi trễ — luôn được ghi nhận đầy đủ.
            tt = "tre" if (c.di_tre and not c.tre_co_phep) else "dung"
            # Giờ ra: về sớm / quên chấm ra (ngày đã qua) — đếm thêm, hiện
            # bằng viền màu trên ô, không ghi đè kết quả giờ vào.
            if not c.gio_ra:
                if d < ngay_hn and not nghi:
                    ra = "thieu_ra"
            elif c.ve_som and not c.som_co_phep:
                ra = "som"
        elif services.la_ngay_nghi(d):
            # Chủ nhật / lễ: công ty nghỉ sẵn, không phải "nghỉ" của nhân viên
            tt = "cty_nghi"
        elif d > ngay_hn:
            tt = "tuong_lai"
        elif c and c.nghi_khong_phep:
            tt = "nghi_kp"
        elif nghi:
            tt = "nghi_phep"
        elif d == ngay_hn:
            tt = "chua"
        else:
            tt = "trong"
        if tt in dem:
            dem[tt] += 1
        if ra:
            dem[ra] += 1
        o_ngay.append({"ngay": d, "tt": tt, "ra": ra, "cc": c, "nghi": nghi, "don": don_thang.get(d, []),
                       "ngay_nghi_cty": services.la_ngay_nghi(d)})
        d += timedelta(days=1)

    ca_vao, ca_ra = services.ca_lam_viec(nd.id, ngay_hn)
    return dict(
        nv=nd, ngay_hn=ngay_hn,
        hom_nay=ChamCong.query.filter_by(nguoi_dung_id=nd.id, ngay=ngay_hn).first(),
        dau_thang=dau, o_ngay=o_ngay, o_trong_dau=dau.weekday(), dem=dem,
        thang_truoc=(dau - timedelta(days=1)).strftime("%Y-%m"),
        thang_sau=cuoi.strftime("%Y-%m") if cuoi <= ngay_hn.replace(day=1) else None,
        ca_vao=ca_vao, ca_ra=ca_ra,
    )


# Bấm nhầm "Chấm công ra" (VD vừa chấm vào xong bấm luôn nút ra): được tự
# huỷ trong chừng này phút sau khi chấm ra.
PHUT_HUY_CHAM_RA = 10


def _gio_ra_chuan(nguoi_dung_id: int, ngay: date) -> tuple[int, int]:
    """Giờ ra chuẩn để so về sớm: nghỉ phép buổi chiều -> hết buổi sáng,
    còn lại theo ca (kể cả đơn Đổi ca)."""
    if services.co_nghi_phep_buoi(nguoi_dung_id, ngay, BuoiNghi.CHIEU):
        return current_app.config["GIO_KET_THUC_SANG"]
    return services.ca_lam_viec(nguoi_dung_id, ngay)[1]


@bp.route("/")
@login_required
def trang_cham_cong():
    if current_user.la_admin_sep:
        # Sếp/Quản trị không tự chấm công — bấm vào đây thấy luôn bảng công.
        return redirect(url_for("attendance.bang_cong"))
    ngay_hn, bay_gio = ngay_vn_hien_tai(), gio_vn_hien_tai()
    lich = _lich_thang(current_user, ngay_hn)
    hn = lich["hom_nay"]
    huy_ra_con = 0  # số phút còn được huỷ chấm ra
    if hn and hn.gio_ra:
        con = PHUT_HUY_CHAM_RA * 60 - (bay_gio - hn.gio_ra).total_seconds()
        huy_ra_con = max(0, int(-(-con // 60)))
    return render_template(
        "attendance.html", xem_nv=False,
        diems=DiemChamCong.query.filter_by(dang_hoat_dong=True).all(),
        la_hom_nay_nghi=services.la_hom_nay_nghi(),
        gio_ra_chuan=_gio_ra_chuan(current_user.id, ngay_hn),
        phut_hien_tai=bay_gio.hour * 60 + bay_gio.minute + bay_gio.second / 60,
        huy_ra_con=huy_ra_con,
        **lich,
    )


@bp.route("/nhan-vien/<int:id>")
@login_required
def cham_cong_nhan_vien(id):
    """Quản lý/Sếp bấm vào 1 nhân viên -> xem lịch chấm công tháng của
    người đó (chỉ xem, không chấm hộ)."""
    nd = db.session.get(NguoiDung, id) or abort(404)
    if nd.id == current_user.id:
        return redirect(url_for("attendance.trang_cham_cong", thang=request.args.get("thang")))
    if not (current_user.cham_cong_toan_cty or (current_user.la_quan_ly and current_user.cung_bo_phan(nd))):
        abort(403)
    return render_template("attendance.html", xem_nv=True, **_lich_thang(nd, ngay_vn_hien_tai()))


@bp.route("/vao", methods=["POST"])
@login_required
def cham_cong_vao():
    if current_user.la_admin_sep:
        flash("Sếp/Quản trị không cần chấm công.", "info")
        return redirect(url_for("attendance.bang_cong"))

    lat, lng, do_chinh_xac = _toa_do_tu_form()
    if lat is None:
        flash("Không lấy được vị trí. Bật GPS rồi thử lại.", "error")
        return redirect(url_for("attendance.trang_cham_cong"))
    if do_chinh_xac > current_app.config["GPS_ACCURACY_MAX"]:
        flash(f"Sai số GPS quá lớn ({do_chinh_xac:.0f}m). Ra chỗ thoáng rồi thử lại.", "error")
        return redirect(url_for("attendance.trang_cham_cong"))

    if ChamCong.query.filter_by(nguoi_dung_id=current_user.id, ngay=ngay_vn_hien_tai()).first():
        flash("Hôm nay bạn đã chấm công vào rồi.", "info")
        return redirect(url_for("attendance.trang_cham_cong"))

    diem, kc, trong_pham_vi = services.diem_gan_nhat(lat, lng)
    if not trong_pham_vi:
        flash(_thong_bao_ngoai_pham_vi(diem, kc), "error")
        return redirect(url_for("attendance.trang_cham_cong"))

    bay_gio = gio_vn_hien_tai()
    # Có nghỉ phép buổi sáng (hoặc cả ngày) hôm nay -> so trễ với giờ bắt
    # đầu buổi chiều, dùng mức trễ cho phép riêng của nửa ngày (5 phút).
    # Có nghỉ phép buổi chiều -> vẫn so với giờ vào chuẩn buổi sáng như
    # thường, nhưng cũng chỉ được trễ 5 phút thay vì 10 phút ngày thường.
    if services.co_nghi_phep_buoi(current_user.id, ngay_vn_hien_tai(), BuoiNghi.SANG):
        tre, phut_tre = services.tinh_di_tre(
            bay_gio, current_app.config["GIO_BAT_DAU_CHIEU"],
            current_app.config["PHUT_TRE_CHO_PHEP_NUA_NGAY"],
        )
    elif services.co_nghi_phep_buoi(current_user.id, ngay_vn_hien_tai(), BuoiNghi.CHIEU):
        tre, phut_tre = services.tinh_di_tre(
            bay_gio, current_app.config["GIO_VAO"],
            current_app.config["PHUT_TRE_CHO_PHEP_NUA_NGAY"],
        )
    else:
        tre, phut_tre = services.tinh_di_tre(
            bay_gio, services.ca_lam_viec(current_user.id, ngay_vn_hien_tai())[0])

    cc = ChamCong(
        nguoi_dung_id=current_user.id, ngay=ngay_vn_hien_tai(), gio_vao=bay_gio,
        lat_vao=lat, lng_vao=lng, do_chinh_xac_vao=do_chinh_xac,
        diem_vao_id=diem.id if diem else None,
        khoang_cach_vao=int(kc) if kc is not None else None,
        di_tre=tre, so_phut_tre=phut_tre,
        ip=request.headers.get("X-Forwarded-For", request.remote_addr),
        user_agent=(request.user_agent.string or "")[:300],
        nghi_ngo=services.trung_toa_do_dang_ngo(current_user.id, lat, lng),
        ghi_chu=(request.form.get("ghi_chu") or "").strip() or None,
    )
    services.danh_dau_tre_som_co_phep(cc)
    db.session.add(cc)
    db.session.commit()

    msg = f"Đã chấm công vào lúc {bay_gio:%H:%M}."
    if tre:
        msg += f" Ghi nhận đi trễ {phut_tre} phút" + (" (đã có đơn được duyệt)." if cc.tre_co_phep else ".")
    flash(msg, "warning" if tre else "success")

    if cc.nghi_ngo:
        services.gui_nhom_ql(
            f"⚠️ Chấm công bất thường\n{current_user.ho_ten} ({current_user.ma_dinh_danh}) "
            f"lúc {bay_gio:%H:%M %d/%m}\nLý do: toạ độ trùng khít nhiều ngày (nghi fake GPS)"
        )
        db.session.commit()

    return redirect(url_for("attendance.trang_cham_cong"))


@bp.route("/ra", methods=["POST"])
@login_required
def cham_cong_ra():
    if current_user.la_admin_sep:
        flash("Sếp/Quản trị không cần chấm công.", "info")
        return redirect(url_for("attendance.bang_cong"))

    cc = ChamCong.query.filter_by(nguoi_dung_id=current_user.id, ngay=ngay_vn_hien_tai()).first()
    if not cc or not cc.gio_vao:
        flash("Chưa có chấm công vào cho hôm nay.", "error")
        return redirect(url_for("attendance.trang_cham_cong"))
    if cc.gio_ra:
        flash("Hôm nay bạn đã chấm công ra rồi.", "info")
        return redirect(url_for("attendance.trang_cham_cong"))

    lat, lng, do_chinh_xac = _toa_do_tu_form()
    if lat is None:
        flash("Không lấy được vị trí. Bật GPS rồi thử lại.", "error")
        return redirect(url_for("attendance.trang_cham_cong"))

    diem, kc, trong_pham_vi = services.diem_gan_nhat(lat, lng)
    if not trong_pham_vi:
        flash(_thong_bao_ngoai_pham_vi(diem, kc), "error")
        return redirect(url_for("attendance.trang_cham_cong"))

    bay_gio = gio_vn_hien_tai()
    # Có nghỉ phép buổi chiều (hoặc cả ngày) hôm nay -> so về sớm với giờ
    # kết thúc buổi sáng (11h30 mặc định) thay vì giờ ra chuẩn cả ngày, vì
    # buổi chiều đã được duyệt nghỉ, chỉ cần làm đủ buổi sáng thôi.
    gio_chuan = _gio_ra_chuan(current_user.id, ngay_vn_hien_tai())
    som, phut_som = services.tinh_ve_som(bay_gio, gio_chuan)
    # Chưa tới giờ ra mà bấm "Chấm công ra" -> phải xác nhận "về sớm" thì mới
    # ghi, tránh bấm nhầm (VD vừa chấm vào xong bấm luôn nút ra).
    if som and request.form.get("xac_nhan_som") != "1":
        flash(f"Bây giờ mới {bay_gio:%H:%M}, chưa tới giờ ra {gio_chuan[0]:02d}:{gio_chuan[1]:02d} — "
              "CHƯA chấm ra. Nếu thật sự về sớm, bấm Chấm công ra rồi chọn \"Vẫn chấm ra\".", "warning")
        return redirect(url_for("attendance.trang_cham_cong"))

    cc.gio_ra = bay_gio
    cc.lat_ra, cc.lng_ra, cc.do_chinh_xac_ra = lat, lng, do_chinh_xac
    cc.diem_ra_id = diem.id if diem else None
    cc.khoang_cach_ra = int(kc) if kc is not None else None
    cc.ve_som, cc.so_phut_som = som, phut_som
    services.danh_dau_tre_som_co_phep(cc)
    db.session.commit()

    msg = f"Đã chấm công ra lúc {bay_gio:%H:%M}."
    if som:
        msg += f" Ghi nhận về sớm {phut_som} phút."
    flash(msg, "warning" if som else "success")
    return redirect(url_for("attendance.trang_cham_cong"))


@bp.route("/ra/huy", methods=["POST"])
@login_required
def huy_cham_ra():
    """Bấm nhầm chấm ra -> tự huỷ trong PHUT_HUY_CHAM_RA phút, quay về trạng
    thái "đã vào, chưa ra" để chấm ra lại đúng lúc. Ghi lại vào ghi chú."""
    cc = ChamCong.query.filter_by(nguoi_dung_id=current_user.id, ngay=ngay_vn_hien_tai()).first()
    bay_gio = gio_vn_hien_tai()
    if not cc or not cc.gio_ra:
        flash("Hôm nay chưa chấm công ra, không có gì để huỷ.", "info")
        return redirect(url_for("attendance.trang_cham_cong"))
    if (bay_gio - cc.gio_ra).total_seconds() > PHUT_HUY_CHAM_RA * 60:
        flash(f"Đã quá {PHUT_HUY_CHAM_RA} phút, không tự huỷ được nữa — làm đơn Bổ sung công "
              "hoặc báo quản trị để sửa giờ ra.", "error")
        return redirect(url_for("attendance.trang_cham_cong"))
    ghi = f"[Tự huỷ chấm ra {cc.gio_ra:%H:%M} lúc {bay_gio:%H:%M} — bấm nhầm]"
    cc.ghi_chu = f"{cc.ghi_chu}\n{ghi}" if cc.ghi_chu else ghi
    cc.gio_ra = cc.lat_ra = cc.lng_ra = cc.do_chinh_xac_ra = None
    cc.diem_ra_id = cc.khoang_cach_ra = None
    cc.ve_som, cc.so_phut_som, cc.som_co_phep = False, 0, False
    db.session.commit()
    flash("Đã huỷ lần chấm ra. Nhớ bấm Chấm công ra lại khi về.", "success")
    return redirect(url_for("attendance.trang_cham_cong"))


# --------------------------------------------------------------- xin nghỉ
@bp.route("/xin-nghi", methods=["GET", "POST"])
@login_required
def xin_nghi():
    if current_user.la_admin_sep:
        flash("Sếp/Quản trị không cần xin nghỉ phép.", "info")
        return redirect(url_for("attendance.bang_cong"))

    if request.method == "POST":
        try:
            ngay_dau = date.fromisoformat(request.form.get("ngay_dau", ""))
        except ValueError:
            flash("Ngày bắt đầu không hợp lệ.", "error")
            return redirect(url_for("attendance.xin_nghi"))
        try:
            ngay_cuoi = date.fromisoformat(request.form.get("ngay_cuoi") or request.form.get("ngay_dau"))
        except ValueError:
            flash("Ngày kết thúc không hợp lệ.", "error")
            return redirect(url_for("attendance.xin_nghi"))
        if ngay_cuoi < ngay_dau:
            flash("Ngày kết thúc phải từ ngày bắt đầu trở đi.", "error")
            return redirect(url_for("attendance.xin_nghi"))

        buoi = request.form.get("buoi") or BuoiNghi.CA_NGAY
        if buoi not in BuoiNghi.NHAN:
            buoi = BuoiNghi.CA_NGAY
        if ngay_dau != ngay_cuoi:
            buoi = BuoiNghi.CA_NGAY  # nghỉ nhiều ngày thì luôn tính cả ngày mỗi ngày
        # Ngày bắt đầu / kết thúc không được là Chủ nhật, ngày lễ (hoặc buổi công
        # ty đã cho nghỉ). Chủ nhật / lễ nằm GIỮA khoảng nghỉ thì tự bỏ qua khi duyệt.
        for ngay_kt in {ngay_dau, ngay_cuoi}:
            loi_ngay = services.ly_do_khong_lam_don(ngay_kt, buoi if buoi != BuoiNghi.CA_NGAY else None)
            if loi_ngay:
                flash(loi_ngay, "error")
                return redirect(url_for("attendance.xin_nghi"))

        ly_do = (request.form.get("ly_do") or "").strip()
        if not ly_do:
            flash("Cần nhập lý do nghỉ.", "error")
            return redirect(url_for("attendance.xin_nghi"))

        so_dien_thoai = (request.form.get("so_dien_thoai") or "").strip()
        if not so_dien_thoai:
            flash("Cần nhập số điện thoại liên hệ để ghi vào đơn xin nghỉ.", "error")
            return redirect(url_for("attendance.xin_nghi"))
        if current_user.so_dien_thoai != so_dien_thoai:
            current_user.so_dien_thoai = so_dien_thoai  # đồng bộ luôn vào hồ sơ cho lần sau

        ban_giao_cho = None
        ban_giao_cho_id_raw = (request.form.get("ban_giao_cho_id") or "").strip()
        if ban_giao_cho_id_raw:
            ban_giao_cho = db.session.get(NguoiDung, int(ban_giao_cho_id_raw))
            if not ban_giao_cho or ban_giao_cho.id == current_user.id or not ban_giao_cho.dang_hoat_dong:
                flash("Người bàn giao công việc không hợp lệ.", "error")
                return redirect(url_for("attendance.xin_nghi"))

        chu_ky_raw = request.form.get("chu_ky") or ""
        if "," not in chu_ky_raw:
            flash("Cần ký tên trước khi gửi đơn xin nghỉ.", "error")
            return redirect(url_for("attendance.xin_nghi"))
        try:
            chu_ky_png = base64.b64decode(chu_ky_raw.split(",", 1)[1])
        except (ValueError, binascii.Error):
            flash("Chữ ký không hợp lệ, thử ký lại.", "error")
            return redirect(url_for("attendance.xin_nghi"))
        if len(chu_ky_png) < 200:  # canvas trắng xuất ra vẫn vài trăm byte PNG rỗng
            flash("Cần ký tên trước khi gửi đơn xin nghỉ.", "error")
            return redirect(url_for("attendance.xin_nghi"))

        phan_loai = request.form.get("phan_loai") or PhanLoaiNghi.PHEP
        if phan_loai not in PhanLoaiNghi.NHAN:
            phan_loai = PhanLoaiNghi.PHEP

        trung = DonTu.query.filter(
            DonTu.nguoi_dung_id == current_user.id, DonTu.loai == LoaiDonTu.XIN_NGHI,
            DonTu.trang_thai == TrangThaiDonTu.CHO_DUYET, DonTu.ngay == ngay_dau,
            DonTu.buoi == buoi,
        ).first()
        if trung:
            flash("Bạn đã có đơn xin nghỉ đúng ngày + buổi này đang chờ duyệt.", "info")
            return redirect(url_for("don_tu.chi_tiet", id=trung.id))

        ly_do_pdf = f"{PhanLoaiNghi.NHAN[phan_loai]}: {ly_do}" if phan_loai != PhanLoaiNghi.PHEP else ly_do
        pdf_bytes = services.tao_pdf_don_xin_nghi(
            current_user, ngay_dau, ngay_cuoi, buoi, ly_do_pdf, ban_giao_cho, chu_ky_png,
        )
        duong_dan = services.luu_pdf_don_xin_nghi(pdf_bytes)

        don = DonTu(
            loai=LoaiDonTu.XIN_NGHI, nguoi_dung_id=current_user.id,
            ngay=ngay_dau, ngay_den=ngay_cuoi if ngay_cuoi != ngay_dau else None,
            buoi=buoi, phan_loai=phan_loai, ly_do=ly_do,
            ban_giao_cho_id=ban_giao_cho.id if ban_giao_cho else None,
            duong_dan_pdf=duong_dan,
        )
        db.session.add(don)
        db.session.commit()
        services.bao_don_tu_moi(don)
        db.session.commit()
        flash("Đã gửi đơn xin nghỉ — chờ quản lý duyệt.", "success")
        return redirect(url_for("don_tu.chi_tiet", id=don.id))

    dong_nghiep = (
        NguoiDung.query.filter(
            NguoiDung.id != current_user.id,
            NguoiDung.dang_hoat_dong.is_(True),
            NguoiDung.vai_tro != VaiTro.ADMIN,
        )
        .order_by(NguoiDung.ho_ten)
        .all()
    )
    lich_su = (
        XinNghi.query.filter_by(nguoi_dung_id=current_user.id)
        .order_by(XinNghi.ngay.desc())
        .limit(30)
        .all()
    )
    return render_template("xin_nghi.html", lich_su=lich_su, dong_nghiep=dong_nghiep,
                           PhanLoaiNghi=PhanLoaiNghi, lich_nghi=services.lich_nghi_cho_form(ngay_vn_hien_tai()))


@bp.route("/xin-nghi/xem-truoc-don", methods=["POST"])
@login_required
def xem_truoc_don():
    """AJAX — sinh thử NGUYÊN TỜ đơn xin nghỉ (đúng hàm dùng khi gửi thật:
    services.tao_pdf_don_xin_nghi) từ dữ liệu đang điền dở trên form + chữ
    ký vừa vẽ, để nhân viên xem trước đầy đủ cả đơn trước khi bấm gửi hẳn.
    KHÔNG lưu bất kỳ thay đổi nào xuống DB (luôn rollback ở cuối)."""
    if current_user.la_admin_sep:
        abort(403)

    try:
        ngay_dau = date.fromisoformat(request.form.get("ngay_dau", ""))
        ngay_cuoi = date.fromisoformat(request.form.get("ngay_cuoi") or request.form.get("ngay_dau"))
    except ValueError:
        abort(400)
    if ngay_cuoi < ngay_dau:
        abort(400)

    buoi = request.form.get("buoi") or BuoiNghi.CA_NGAY
    if buoi not in BuoiNghi.NHAN:
        buoi = BuoiNghi.CA_NGAY
    if ngay_dau != ngay_cuoi:
        buoi = BuoiNghi.CA_NGAY

    ly_do = (request.form.get("ly_do") or "").strip() or "(chưa nhập lý do)"
    so_dien_thoai = (request.form.get("so_dien_thoai") or "").strip() or "(chưa nhập số điện thoại)"

    ban_giao_cho = None
    ban_giao_cho_id_raw = (request.form.get("ban_giao_cho_id") or "").strip()
    if ban_giao_cho_id_raw:
        ban_giao_cho = db.session.get(NguoiDung, int(ban_giao_cho_id_raw))

    chu_ky_raw = request.form.get("chu_ky") or ""
    if "," not in chu_ky_raw:
        abort(400)
    try:
        chu_ky_png = base64.b64decode(chu_ky_raw.split(",", 1)[1])
    except (ValueError, binascii.Error):
        abort(400)

    # Đổi tạm SĐT trên object đang có trong session để đơn xem trước hiện
    # đúng số vừa gõ (kể cả khi khác số đã lưu) — không commit, rollback
    # ngay sau khi sinh xong để chắc chắn không lỡ lưu xuống DB.
    so_dien_thoai_cu = current_user.so_dien_thoai
    current_user.so_dien_thoai = so_dien_thoai
    try:
        pdf_bytes = services.tao_pdf_don_xin_nghi(
            current_user, ngay_dau, ngay_cuoi, buoi, ly_do, ban_giao_cho, chu_ky_png,
        )
    finally:
        current_user.so_dien_thoai = so_dien_thoai_cu
        db.session.rollback()

    return Response(pdf_bytes, mimetype="application/pdf")


@bp.route("/xin-nghi/<int:id>/xoa", methods=["POST"])
@login_required
def xoa_xin_nghi(id):
    if not current_user.la_admin_sep:
        abort(403)
    x = db.session.get(XinNghi, id) or abort(404)
    ten, ngay, duong_dan_pdf = x.nguoi_dung.ho_ten, x.ngay, x.anh_minh_chung

    services.bao_tu_choi_xin_nghi(x, current_user)
    db.session.delete(x)
    db.session.commit()

    # Xoá vĩnh viễn file PDF trên đĩa — CHỈ khi không còn dòng XinNghi nào
    # khác (của cùng đợt nghỉ nhiều ngày) đang dùng chung đúng file này,
    # tránh làm hỏng link "Xem đơn" của các ngày còn lại chưa bị xoá.
    con_dung_chung = XinNghi.query.filter_by(anh_minh_chung=duong_dan_pdf).first()
    if not con_dung_chung:
        duong_dan_tuyet_doi = os.path.join(
            current_app.config["UPLOAD_ROOT"], *duong_dan_pdf.split("/"))
        try:
            os.remove(duong_dan_tuyet_doi)
        except OSError:
            pass

    flash(f"Đã xoá vĩnh viễn nghỉ phép của {ten} ngày {ngay:%d/%m/%Y}, đã báo Zalo cho nhân viên.", "success")
    return redirect(request.referrer or url_for("attendance.bang_cong"))


# ---------------------------------------------------------------------------
def _du_lieu_bang_cong(thang: str, nguoi_id: int | None = None):
    """Query dùng chung cho trang xem và trang xuất Excel.

    Ngày công CHỈ tính khi có chấm công thật tại địa điểm — nghỉ phép (có
    phép hay không phép đều vậy) không cộng vào Ngày công, chỉ hiện riêng
    ở cột Nghỉ phép để biết, không ảnh hưởng số ngày công/lương.

    nguoi_id: lọc riêng 1 nhân viên (bộ lọc trên trang) — None thì lấy hết
    (trong phạm vi bộ phận nếu là Quản lý bộ phận, như cũ)."""
    nam, thg = (int(x) for x in thang.split("-"))
    dau = date(nam, thg, 1)
    cuoi = date(nam + (thg == 12), (thg % 12) + 1, 1)

    q_cc = ChamCong.query.filter(ChamCong.ngay >= dau, ChamCong.ngay < cuoi)
    q_xn = XinNghi.query.filter(XinNghi.ngay >= dau, XinNghi.ngay < cuoi)
    if not current_user.cham_cong_toan_cty and current_user.vai_tro == VaiTro.QUAN_LY and current_user.ds_bo_phan_id:
        q_cc = q_cc.join(NguoiDung).filter(NguoiDung.thuoc_bo_phan(current_user.ds_bo_phan_id))
        q_xn = q_xn.join(NguoiDung, XinNghi.nguoi_dung_id == NguoiDung.id).filter(
            NguoiDung.thuoc_bo_phan(current_user.ds_bo_phan_id))
    if nguoi_id:
        q_cc = q_cc.filter(ChamCong.nguoi_dung_id == nguoi_id)
        q_xn = q_xn.filter(XinNghi.nguoi_dung_id == nguoi_id)

    ban_ghi = q_cc.order_by(ChamCong.ngay.desc()).all()
    don_nghi = q_xn.order_by(XinNghi.ngay.desc()).all()

    tong: dict[int, dict] = {}

    def _o(nguoi_dung: NguoiDung) -> dict:
        return tong.setdefault(nguoi_dung.id, {
            "ho_ten": nguoi_dung.ho_ten, "ma": nguoi_dung.ma_dinh_danh,
            "so_ngay": 0.0, "tre": 0, "som": 0, "khong_phep": 0, "nghi_phep": 0,
            "tang_ca": 0.0, "cong_tac": 0,
        })

    for c in ban_ghi:
        o = _o(c.nguoi_dung)
        o["so_ngay"] += services.gio_cong_trong_ngay(c)
        o["tre"] += int(bool(c.di_tre and not c.tre_co_phep))
        o["som"] += int(bool(c.ve_som and not c.som_co_phep))
        o["khong_phep"] += int(bool(c.nghi_khong_phep))

    for x in don_nghi:
        o = _o(x.nguoi_dung)
        o["nghi_phep"] += 1

    q_don = DonTu.query.filter(
        DonTu.trang_thai == TrangThaiDonTu.DA_DUYET,
        DonTu.loai.in_((LoaiDonTu.TANG_CA, LoaiDonTu.CONG_TAC)),
        DonTu.ngay >= dau, DonTu.ngay < cuoi,
    )
    if not current_user.cham_cong_toan_cty and current_user.vai_tro == VaiTro.QUAN_LY and current_user.ds_bo_phan_id:
        q_don = q_don.join(NguoiDung, DonTu.nguoi_dung_id == NguoiDung.id).filter(
            NguoiDung.thuoc_bo_phan(current_user.ds_bo_phan_id))
    if nguoi_id:
        q_don = q_don.filter(DonTu.nguoi_dung_id == nguoi_id)
    for d in q_don.all():
        o = _o(d.nguoi_dung)
        if d.loai == LoaiDonTu.TANG_CA:
            o["tang_ca"] += d.so_gio
        else:
            o["cong_tac"] += 1

    return ban_ghi, don_nghi, sorted(tong.values(), key=lambda x: x["ho_ten"])


def _nhan_vien_bo_loc():
    """Danh sách nhân viên cho ô lọc trên Bảng công — Quản lý bộ phận chỉ
    thấy người trong bộ phận mình (khớp phạm vi dữ liệu _du_lieu_bang_cong
    đã lọc sẵn); Sếp/Admin thấy toàn bộ."""
    q = NguoiDung.query.filter_by(dang_hoat_dong=True)
    if not current_user.cham_cong_toan_cty and current_user.vai_tro == VaiTro.QUAN_LY and current_user.ds_bo_phan_id:
        q = q.filter(NguoiDung.thuoc_bo_phan(current_user.ds_bo_phan_id))
    return q.order_by(NguoiDung.ho_ten).all()


@bp.route("/bang-cong")
@login_required
def bang_cong():
    if not current_user.duoc_xem_bang_cong:
        abort(403)
    thang = request.args.get("thang") or ngay_vn_hien_tai().strftime("%Y-%m")
    nguoi = request.args.get("nguoi", type=int)
    ban_ghi, don_nghi, tong = _du_lieu_bang_cong(thang, nguoi)
    return render_template("bang_cong.html", ban_ghi=ban_ghi, don_nghi=don_nghi,
                           chi_tiet=_gop_chi_tiet(ban_ghi, don_nghi, thang), hom_nay=ngay_vn_hien_tai(),
                           tong=tong, thang=thang, nhan_vien=_nhan_vien_bo_loc(), f_nguoi=nguoi)


def _ngay_nghi_trong_thang(thang: str) -> dict:
    """{ngày: nhãn} các ngày công ty nghỉ (Chủ nhật / ngày lễ đã khai báo)
    trong tháng, tính tới hôm nay — để bảng hiện dòng mờ thay vì "mất" ngày."""
    from models import NgayNghiLe
    nam, thg = (int(x) for x in thang.split("-"))
    dau = date(nam, thg, 1)
    cuoi = date(nam + (thg == 12), (thg % 12) + 1, 1)
    hom_nay = ngay_vn_hien_tai()
    le = {n.ngay: n for n in NgayNghiLe.query.filter(NgayNghiLe.ngay >= dau, NgayNghiLe.ngay < cuoi)}
    kq, d = {}, dau
    while d < cuoi and d <= hom_nay:
        n = le.get(d)
        if n and n.buoi in ("sang", "chieu") and d.weekday() != 6:
            # Nghỉ nửa buổi: buổi còn lại vẫn làm, vẫn hiện dòng để biết
            kq[d] = f"Công ty nghỉ {n.ten_buoi.lower()}: {n.ten}" + ("" if n.co_luong else " · không lương")
        elif services.la_ngay_nghi(d):
            kq[d] = (f"Nghỉ lễ: {n.ten}" + ("" if n.co_luong else " · không lương")) if n else "Công ty nghỉ"
        d += timedelta(days=1)
    return kq


def _gop_chi_tiet(ban_ghi, don_nghi, thang: str | None = None):
    """Gộp chấm công + đơn nghỉ phép thành 1 danh sách theo ngày cho bảng
    "Chi tiết chấm công từng ngày": ngày nghỉ phép không có chấm công vẫn
    hiện thành 1 dòng riêng; nghỉ nửa buổi mà vẫn chấm công thì gắn nhãn
    nghỉ phép vào chính dòng chấm công đó."""
    dong = {}
    for c in ban_ghi:
        dong[(c.nguoi_dung_id, c.ngay)] = {"ngay": c.ngay, "nguoi_dung": c.nguoi_dung,
                                           "cc": c, "nghi": []}
    for x in don_nghi:
        d = dong.setdefault((x.nguoi_dung_id, x.ngay), {"ngay": x.ngay, "nguoi_dung": x.nguoi_dung,
                                                         "cc": None, "nghi": []})
        d["nghi"].append(x)

    ds = list(dong.values())
    if thang:
        for ngay, nhan in _ngay_nghi_trong_thang(thang).items():
            ds.append({"ngay": ngay, "nguoi_dung": None, "cc": None, "nghi": [], "ngay_nghi": nhan})

    def _khoa(d):
        if d.get("ngay_nghi"):
            return (d["ngay"], 0, False, "", "")   # dòng ngày nghỉ nằm cuối ngày đó
        c = d["cc"]
        gio = c.gio_vao.time() if c and c.gio_vao else None
        # Trong 1 ngày: ai chấm muộn hơn nằm trên (giống bảng cũ), dòng nghỉ phép xuống cuối ngày.
        return (d["ngay"], 1, gio is not None, gio.isoformat() if gio else "", d["nguoi_dung"].ho_ten)

    return sorted(ds, key=_khoa, reverse=True)


@bp.route("/sua", methods=["GET", "POST"])
@login_required
def sua_cham_cong():
    """Quản trị viên chấm bù / sửa giờ vào–ra cho 1 nhân viên 1 ngày
    (quên chấm, máy lỗi GPS, bị đánh "nghỉ không phép" nhầm…). Bắt buộc ghi
    lý do; mọi lần sửa được ghi lại vào ghi chú của bản ghi chấm công.
    CHỈ role Quản trị (Admin) — Ban giám đốc cũng không được."""
    if not current_user.duoc_sua_cong:
        abort(403)
    nguoi_id = request.values.get("nguoi", type=int)
    ngay_raw = (request.values.get("ngay") or "").strip()
    try:
        ngay = date.fromisoformat(ngay_raw) if ngay_raw else ngay_vn_hien_tai()
    except ValueError:
        ngay = ngay_vn_hien_tai()
    nv = db.session.get(NguoiDung, nguoi_id) if nguoi_id else None
    cc = ChamCong.query.filter_by(nguoi_dung_id=nv.id, ngay=ngay).first() if nv else None

    if request.method == "POST":
        def _quay_lai():
            return redirect(url_for("attendance.sua_cham_cong", nguoi=nguoi_id or "", ngay=ngay.isoformat()))

        if not nv:
            flash("Chọn nhân viên.", "error")
            return _quay_lai()
        if ngay > ngay_vn_hien_tai():
            flash("Không sửa chấm công cho ngày trong tương lai.", "error")
            return _quay_lai()
        ly_do = (request.form.get("ly_do") or "").strip()
        if not ly_do:
            flash("Cần ghi lý do sửa (VD: quên chấm công, máy lỗi GPS…).", "error")
            return _quay_lai()

        def _gio(ten):
            raw = (request.form.get(ten) or "").strip()
            if not raw:
                return None
            try:
                h, m = (int(x) for x in raw.split(":")[:2])
                return datetime.combine(ngay, datetime.min.time()).replace(hour=h, minute=m)
            except ValueError:
                return "loi"

        gio_vao, gio_ra = _gio("gio_vao"), _gio("gio_ra")
        if "loi" in (gio_vao, gio_ra):
            flash("Giờ không hợp lệ.", "error")
            return _quay_lai()
        if gio_ra and not gio_vao:
            flash("Có giờ ra thì phải có giờ vào.", "error")
            return _quay_lai()
        if gio_vao and gio_ra and gio_ra <= gio_vao:
            flash("Giờ ra phải sau giờ vào.", "error")
            return _quay_lai()

        dau_vet = (f"[Sửa tay {gio_vn_hien_tai():%H:%M %d/%m/%Y} bởi {current_user.ho_ten}] "
                   f"vào {gio_vao.strftime('%H:%M') if gio_vao else '—'}, ra {gio_ra.strftime('%H:%M') if gio_ra else '—'}"
                   f" — {ly_do}")

        if request.form.get("xoa") == "1":
            if cc:
                db.session.delete(cc)
                db.session.commit()
                flash(f"Đã xoá chấm công ngày {ngay:%d/%m} của {nv.ho_ten}.", "success")
            else:
                flash("Ngày này chưa có chấm công nào để xoá.", "info")
            return redirect(url_for("attendance.bang_cong", thang=ngay.strftime("%Y-%m"), nguoi=nv.id))

        if not gio_vao:
            # Ô giờ nhập dở (VD mới gõ giờ, chưa gõ phút) trình duyệt gửi lên RỖNG —
            # tuyệt đối không coi đó là "xoá", chỉ báo nhập lại.
            flash("Chưa nhập giờ vào (hoặc nhập chưa đủ giờ:phút) — chưa lưu gì.", "error")
            return _quay_lai()

        if cc is None:
            cc = ChamCong(nguoi_dung_id=nv.id, ngay=ngay)
            db.session.add(cc)
        diem_id = request.form.get("diem_id", type=int)
        cc.gio_vao, cc.gio_ra = gio_vao, gio_ra
        if diem_id:
            cc.diem_vao_id = diem_id
            cc.diem_ra_id = diem_id if gio_ra else None
        cc.nghi_khong_phep = False
        cc.di_tre, cc.so_phut_tre, cc.ve_som, cc.so_phut_som = False, 0, False, 0
        services.tinh_lai_tre_som(cc)
        cc.ghi_chu = ((cc.ghi_chu or "") + "\n" + dau_vet).strip()
        db.session.commit()
        flash(f"Đã lưu chấm công ngày {ngay:%d/%m} của {nv.ho_ten}.", "success")
        return redirect(url_for("attendance.bang_cong", thang=ngay.strftime("%Y-%m"), nguoi=nv.id))

    nhan_vien = NguoiDung.query.filter_by(dang_hoat_dong=True).order_by(NguoiDung.ho_ten).all()
    return render_template("cham_cong_sua.html", nv=nv, ngay=ngay, cc=cc, nhan_vien=nhan_vien,
                           diems=DiemChamCong.query.filter_by(dang_hoat_dong=True).all(),
                           la_ngay_nghi=services.la_ngay_nghi(ngay))


@bp.route("/bang-cong/xuat")
@login_required
def xuat_bang_cong():
    if not current_user.duoc_xem_bang_cong:
        abort(403)
    thang = request.args.get("thang") or ngay_vn_hien_tai().strftime("%Y-%m")
    nguoi = request.args.get("nguoi", type=int)
    ban_ghi, don_nghi, tong = _du_lieu_bang_cong(thang, nguoi)
    tep = services.xuat_excel_bang_cong(thang, ban_ghi, don_nghi, tong)
    return send_file(
        tep,
        as_attachment=True,
        download_name=f"bang-cong-{thang}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )