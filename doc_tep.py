"""Đọc tệp đối chứng cho bot chấm: ảnh, video (cắt khung hình + chép lời),
ghi âm (chép lời), PDF, Word, Excel, văn bản, zip.

Phân biệt 2 kiểu hỏng, vì cách xử lý khác nhau:
- TepHong: tệp nhân viên nộp không đọc được -> yêu cầu nộp lại.
- Lỗi khác (thiếu ffmpeg, mất tệp trên server, OpenAI lỗi): lỗi phía mình
  -> KHÔNG bắt nhân viên làm lại, chuyển cho người chấm.
"""
import base64
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile

from flask import current_app
from PIL import Image as PILImage, ImageOps

try:  # ảnh HEIC của iPhone
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

CANH_ANH = 1024
_SO_KHUNG_HINH = 6
_GIAY_AM_THANH = 600        # chỉ nghe 10 phút đầu
_MB = 1024 * 1024
_TOI_DA_PDF, _TOI_DA_TEP_VP, _TOI_DA_GIAI_NEN = 15 * _MB, 20 * _MB, 120 * _MB
_TOI_DA_CHU = 8000
_DUOI_ANH = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif", ".bmp")
# Chỉ cho ffmpeg mở đúng các định dạng này — tệp giả dạng danh sách phát
# (m3u8…) có thể bắt ffmpeg đọc tệp khác trên server.
_DINH_DANG = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,aac,ogg,wav,amr"


class TepHong(Exception):
    """Tệp nhân viên nộp không đọc được; nội dung = lý do nói với nhân viên."""


def _chu(van_ban: str) -> dict:
    return {"type": "text", "text": van_ban}


def _hinh(im: PILImage.Image) -> dict:
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((CANH_ANH, CANH_ANH))
    bo_dem = io.BytesIO()
    im.save(bo_dem, "JPEG", quality=80)
    return {"type": "image_url", "image_url": {
        "url": "data:image/jpeg;base64," + base64.b64encode(bo_dem.getvalue()).decode()}}


def _anh(nguon) -> dict:
    try:
        with PILImage.open(nguon) as im:
            return _hinh(im)
    except FileNotFoundError:
        raise
    except Exception as e:  # noqa: BLE001
        raise TepHong("ảnh bị hỏng, không mở được") from e


# ------------------------------------------------------------ video, ghi âm
def _ffmpeg() -> str:
    co_san = shutil.which("ffmpeg")
    if co_san:
        return co_san
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _chay(*tham_so, giay: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run([_ffmpeg(), "-hide_banner", "-nostdin", *tham_so], capture_output=True, timeout=giay)


def _mo(tep: str) -> list[str]:
    return ["-protocol_whitelist", "file", "-format_whitelist", _DINH_DANG, "-i", tep]


def _thong_tin(tep: str) -> tuple[float | None, bool, bool]:
    """(số giây, có hình, có tiếng)."""
    if not os.path.isfile(tep):
        raise FileNotFoundError(tep)
    tt = _chay(*_mo(tep)).stderr.decode("utf-8", "replace")
    k = re.search(r"Duration: (\d+):(\d+):([\d.]+)", tt)
    giay = int(k[1]) * 3600 + int(k[2]) * 60 + float(k[3]) if k else None
    return giay, bool(re.search(r"Stream #.*Video:", tt)), bool(re.search(r"Stream #.*Audio:", tt))


def chep_loi_tep(tep: str) -> str:
    """Chép lời 1 tệp có tiếng. Chuỗi rỗng = không nghe ra lời nào."""
    import dich_vu_ai
    with tempfile.TemporaryDirectory() as thu_muc:
        ra = os.path.join(thu_muc, "am.mp3")
        kq = _chay(*_mo(tep), "-t", str(_GIAY_AM_THANH), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", ra)
        if kq.returncode or not os.path.exists(ra) or os.path.getsize(ra) < 500:
            raise TepHong("ghi âm bị hỏng, không nghe được")
        van_ban, loi = dich_vu_ai.chep_loi(ra)
    if loi:
        raise RuntimeError(f"chép lời lỗi: {loi}")
    return van_ban


def _khung_hinh(tep: str, giay: float | None) -> list[dict]:
    with tempfile.TemporaryDirectory() as thu_muc:
        if giay:
            for i in range(_SO_KHUNG_HINH):
                _chay("-ss", f"{giay * (i + 0.5) / _SO_KHUNG_HINH:.2f}", *_mo(tep), "-frames:v", "1",
                      "-vf", f"scale='min({CANH_ANH},iw)':-2", os.path.join(thu_muc, f"{i}.jpg"))
        else:  # video quay thẳng trên trình duyệt thường không ghi độ dài
            _chay(*_mo(tep), "-t", "60", "-vf", f"fps=1/5,scale='min({CANH_ANH},iw)':-2",
                  "-frames:v", str(_SO_KHUNG_HINH), os.path.join(thu_muc, "%d.jpg"))
        return [_anh(os.path.join(thu_muc, t)) for t in sorted(os.listdir(thu_muc))]


def _video(tep: str) -> list[dict]:
    giay, co_hinh, co_tieng = _thong_tin(tep)
    if not co_hinh:
        raise TepHong("video bị hỏng, không mở được")
    khung = _khung_hinh(tep, giay)
    if not khung:
        raise TepHong("video bị hỏng, không xem được hình")
    loi_noi = ""
    if co_tieng:
        try:
            loi_noi = chep_loi_tep(tep)
        except (TepHong, RuntimeError) as e:  # có hình là chấm được rồi
            current_app.logger.warning("Không chép được tiếng trong video: %s", e)
    dai = f"dài {giay:.0f} giây, " if giay else ""
    return [_chu(f"(Video {dai}{len(khung)} khung hình theo thứ tự thời gian"
                 + (f". Lời nói trong video: {loi_noi[:_TOI_DA_CHU]}" if loi_noi else "") + ")")] + khung


def _ghi_am(tep: str) -> list[dict]:
    giay, _, co_tieng = _thong_tin(tep)
    if not co_tieng:
        raise TepHong("ghi âm bị hỏng, không nghe được")
    loi_noi = chep_loi_tep(tep)
    if not loi_noi.strip():
        raise TepHong("ghi âm không nghe rõ lời nói")
    return [_chu(f"(Ghi âm{f' dài {giay:.0f} giây' if giay else ''}, lời nói chép lại: {loi_noi[:_TOI_DA_CHU]})")]


# ------------------------------------------------------------ tài liệu
def _mo_zip(du_lieu: bytes) -> zipfile.ZipFile:
    try:
        z = zipfile.ZipFile(io.BytesIO(du_lieu))
    except zipfile.BadZipFile as e:
        raise TepHong("tệp bị hỏng, không mở được") from e
    if sum(i.file_size for i in z.infolist()) > _TOI_DA_GIAI_NEN:
        raise TepHong("tệp quá lớn")
    return z


def _anh_trong_zip(z: zipfile.ZipFile, toi_da: int, tien_to: str = "") -> list[dict]:
    kq = []
    for ten in z.namelist():
        if len(kq) < toi_da and ten.startswith(tien_to) and ten.lower().endswith(_DUOI_ANH):
            try:
                kq.append(_anh(io.BytesIO(z.read(ten))))
            except (TepHong, RuntimeError):  # RuntimeError: zip có mật khẩu
                continue
    return kq


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_SO_ANH_WORD = 12
_KY_HIEU = {"F0FC": "✓", "F0FE": "✓", "F052": "✓", "F0FB": "✗", "F0FD": "✗"}   # dấu tick Wingdings


def _word(z: zipfile.ZipFile) -> list[dict]:
    """Đọc Word theo đúng thứ tự trên trang, ảnh nằm cạnh đoạn chữ của nó —
    để biết ảnh nào làm bằng chứng cho việc nào. Mỗi hàng của bảng 1 dòng."""
    from xml.etree import ElementTree
    try:
        xml = z.read("word/document.xml")
        if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:  # Word thật không bao giờ có
            raise TepHong("tệp Word bị hỏng, không mở được")
        goc = ElementTree.fromstring(xml)
    except (KeyError, ElementTree.ParseError, RuntimeError) as e:
        raise TepHong("tệp Word bị hỏng, không mở được") from e
    try:
        lien_ket = {r.get("Id"): r.get("Target") or "" for r in
                    ElementTree.fromstring(z.read("word/_rels/document.xml.rels"))}
    except (KeyError, ElementTree.ParseError, RuntimeError):
        lien_ket = {}
    kq, dem_chu, dem = [], [], {"chu": 0, "anh": 0, "gui": 0}

    def xa_chu():
        chu = re.sub(r"[ \t]*\n\s*", "\n", "".join(dem_chu)).strip()
        dem_chu.clear()
        con = _TOI_DA_CHU - dem["chu"]
        if chu and con > 0:
            kq.append(_chu(chu[:con]))
            dem["chu"] += len(chu)

    def them_anh(rid):
        dich = lien_ket.get(rid, "")
        try:
            du_lieu = z.read(dich.lstrip("/") if dich.startswith("/") else "word/" + dich)
        except (KeyError, RuntimeError):
            return  # ảnh liên kết từ ngoài, không nằm trong tệp
        dem["anh"] += 1
        if dem["gui"] >= _SO_ANH_WORD:
            dem_chu.append(f" (Ảnh {dem['anh']}: có trong tệp nhưng hệ thống không gửi cho bạn, đừng trừ điểm) ")
            return
        try:
            hinh = _anh(io.BytesIO(du_lieu))
        except TepHong:
            dem_chu.append(f" (Ảnh {dem['anh']}: không mở được) ")
            return
        dem_chu.append(f" (Ảnh {dem['anh']} bên dưới)")
        xa_chu()
        kq.append(hinh)
        dem["gui"] += 1

    def di(nut, trong_o=False):
        the = nut.tag if isinstance(nut.tag, str) else ""
        ten = the.rsplit("}", 1)[-1]
        if ten in ("Fallback", "instrText", "delText", "pPr", "rPr"):
            return  # bản chép lại cho Word cũ, mã trường, chữ đã xoá
        if the == _W + "t":
            dem_chu.append(nut.text or "")
        elif the == _W + "sym":
            dem_chu.append(_KY_HIEU.get((nut.get(_W + "char") or "").upper(), ""))
        elif the in (_W + "tab", _W + "br", _W + "cr"):
            dem_chu.append(" " if trong_o or the == _W + "tab" else "\n")
        elif ten in ("blip", "imagedata"):
            them_anh(nut.get(_R + "embed") or nut.get(_R + "id"))
        else:
            for con in nut:
                di(con, trong_o or the == _W + "tc")
            if the == _W + "tc":
                dem_chu.append(" | ")
            elif the == _W + "tr" or (the == _W + "p" and not trong_o):
                dem_chu.append("\n")
            elif the == _W + "p":
                dem_chu.append(" ")

    try:
        di(goc)
    except RecursionError as e:
        raise TepHong("tệp Word bị hỏng, không mở được") from e
    xa_chu()
    return kq


def _tai_lieu(ten: str, du_lieu: bytes, trong_zip: bool = False) -> list[dict]:
    duoi = os.path.splitext(ten)[1].lower()
    if duoi == ".pdf":
        if len(du_lieu) > _TOI_DA_PDF:
            raise TepHong("tệp PDF quá lớn")
        if b"%PDF" not in du_lieu[:1024]:
            raise TepHong("tệp PDF bị hỏng, không mở được")
        return [{"type": "file", "ten": ten, "du_lieu": base64.b64encode(du_lieu).decode()}]
    if len(du_lieu) > _TOI_DA_TEP_VP:
        raise TepHong("tệp quá lớn")
    if duoi in (".txt", ".csv"):
        phan = [_chu(du_lieu.decode("utf-8", "replace")[:_TOI_DA_CHU])] if du_lieu.strip() else []
    elif duoi == ".docx":
        with _mo_zip(du_lieu) as z:
            phan = _word(z)
    elif duoi == ".xlsx":
        from openpyxl import load_workbook
        with _mo_zip(du_lieu) as z:
            anh = _anh_trong_zip(z, 3, "xl/media/")
        try:
            wb = load_workbook(io.BytesIO(du_lieu), read_only=True, data_only=True)
            dong = []
            for ws in wb.worksheets[:3]:
                hang = [" | ".join("" if o is None else str(o) for o in h)
                        for h in ws.iter_rows(max_row=150, max_col=15, values_only=True)
                        if any(o is not None for o in h)]
                if hang:
                    dong += [f"[Trang tính {ws.title}]"] + hang
            wb.close()
        except Exception as e:  # noqa: BLE001
            raise TepHong("tệp Excel bị hỏng, không mở được") from e
        phan = ([_chu("\n".join(dong)[:_TOI_DA_CHU])] if dong else []) + anh
    elif duoi == ".zip" and not trong_zip:
        phan = []
        with _mo_zip(du_lieu) as z:
            phan += _anh_trong_zip(z, 6)
            for t in [t for t in z.namelist() if t.lower().endswith((".pdf", ".docx", ".xlsx", ".txt", ".csv"))][:3]:
                try:
                    phan += [_chu(f"[{t}]")] + _tai_lieu(t, z.read(t), trong_zip=True)
                except (TepHong, RuntimeError):
                    continue
    else:
        raise TepHong(f"bot không đọc được định dạng {duoi or 'này'}, bạn lưu lại thành PDF, Word (.docx), "
                      "Excel (.xlsx) hoặc chụp ảnh")
    if not phan:
        raise TepHong("tệp trống, không có nội dung")
    return phan


def doc(duong_dan: str, loai: str, ten: str) -> list[dict]:
    """Nội dung 1 tệp đối chứng ở dạng gửi được cho AI."""
    from models import LoaiDinhKem
    tep = os.path.join(current_app.config["UPLOAD_ROOT"], duong_dan)
    if loai == LoaiDinhKem.ANH:
        return [_anh(tep)]
    try:
        if loai == LoaiDinhKem.VIDEO:
            return _video(tep)
        if loai == LoaiDinhKem.GHI_AM:
            return _ghi_am(tep)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("xử lý video/ghi âm quá lâu") from e
    with open(tep, "rb") as f:
        return _tai_lieu(ten or duong_dan, f.read())
