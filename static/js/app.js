/* ==========================================================================
   BRICON — giao việc & chấm công
   ========================================================================== */

/* ---------------------------------------------------------------- định vị */
function layViTri(form, nutBam) {
  const oTrangThai = form.querySelector('[data-vi-tri]');
  const dat = (chu, mau) => {
    if (!oTrangThai) return;
    oTrangThai.textContent = chu;
    oTrangThai.style.color = mau || 'var(--muc-mo)';
  };

  if (!navigator.geolocation) {
    dat('Trình duyệt này không hỗ trợ định vị. Dùng Chrome hoặc Safari.', 'var(--lam-lai)');
    return;
  }
  if (!window.isSecureContext) {
    dat('Cần truy cập bằng https thì trình duyệt mới cho lấy vị trí.', 'var(--lam-lai)');
    return;
  }

  nutBam.disabled = true;
  dat('Đang lấy vị trí…');

  navigator.geolocation.getCurrentPosition(
    (vt) => {
      form.querySelector('[name=lat]').value = vt.coords.latitude;
      form.querySelector('[name=lng]').value = vt.coords.longitude;
      form.querySelector('[name=do_chinh_xac]').value = vt.coords.accuracy;
      const saiSo = Math.round(vt.coords.accuracy);
      if (saiSo > 100) {
        dat('Sai số ' + saiSo + 'm — quá lớn. Ra chỗ thoáng rồi bấm lại.', 'var(--lam-lai)');
        nutBam.disabled = false;
        return;
      }
      dat('Đã có vị trí, sai số ' + saiSo + 'm. Đang gửi…', 'var(--hoan-thanh)');
      form.submit();
    },
    (loi) => {
      nutBam.disabled = false;
      const chu = {
        1: 'Bạn đã chặn quyền vị trí. Mở cài đặt trình duyệt và cho phép lại cho trang này.',
        2: 'Không xác định được vị trí. Bật GPS rồi thử lại.',
        3: 'Lấy vị trí quá lâu. Ra ngoài trời rồi thử lại.'
      }[loi.code] || 'Lỗi định vị: ' + loi.message;
      dat(chu, 'var(--lam-lai)');
    },
    { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 }
  );
}

function khoiTaoChamCong() {
  document.querySelectorAll('form[data-can-vi-tri]').forEach((form) => {
    const nut = form.querySelector('[data-nut-gui]');
    if (!nut) return;
    // Nút "Chấm công ra": chưa tới giờ ra chuẩn thì hỏi lại trước (chống
    // bấm nhầm ngay sau khi chấm vào). Giờ lấy theo máy chủ lúc tải trang.
    const hop = form.querySelector('[data-xac-nhan-som]');
    const taiLuc = Date.now();
    const phutBayGio = () => parseFloat(form.dataset.phutServer) + (Date.now() - taiLuc) / 60000;
    if (hop) {
      hop.querySelector('[data-huy-som]').addEventListener('click', () => {
        hop.hidden = true; nut.style.display = '';
      });
      hop.querySelector('[data-van-cham-ra]').addEventListener('click', () => {
        form.querySelector('[name=xac_nhan_som]').value = '1';
        hop.hidden = true; nut.style.display = '';
        layViTri(form, nut);
      });
    }
    nut.addEventListener('click', (e) => {
      e.preventDefault();
      if (hop && phutBayGio() < parseInt(form.dataset.gioRa, 10)) {
        const p = Math.floor(phutBayGio());
        hop.querySelector('[data-gio-bay-gio]').textContent =
          String(Math.floor(p / 60)).padStart(2, '0') + ':' + String(p % 60).padStart(2, '0');
        hop.hidden = false; nut.style.display = 'none';
        return;
      }
      layViTri(form, nut);
    });
  });
}

/* ------------------------------------------------- gửi đối chứng công việc */
function khoiTaoDoiChung(gioiHanMB) {
  const form = document.getElementById('form-doi-chung');
  if (!form) return;

  const oTep = document.getElementById('chon-tep');           // input ẩn, thực sự gửi lên server
  const oTepAnhVideo = document.getElementById('chon-anh-video');
  const oTepKhac = document.getElementById('chon-tep-khac');
  const xemTruoc = document.getElementById('xem-truoc');
  const nutGui = document.getElementById('nut-gui');
  const banGhi = [];               // các File ghi âm tạo trong trình duyệt
  let daChon = [];                 // TOÀN BỘ ảnh/video/tệp đã chọn, gộp qua nhiều lần bấm

  // App nhắn tin (Zalo, Messenger...) mở link bằng webview riêng, một số
  // phiên bản có bug đã biết: hộp thoại chọn tệp báo đã chọn xong (hiện
  // tên tệp) nhưng KHÔNG trả File thật nào về cho trang web — <input>
  // luôn rỗng dù người dùng đã chụp/chọn ảnh thật. Không có cách sửa từ
  // phía web. Nhận diện qua User-Agent không đáng tin (mỗi phiên bản/máy
  // một khác) nên dò trực tiếp: hễ 'change' bắn ra mà input.files rỗng,
  // gần như chắc chắn đang dính đúng lỗi này — báo ngay lúc đó, đúng lúc
  // người dùng cần biết nhất, thay vì chờ bấm Gửi mới báo lỗi mơ hồ.
  const canhBaoZalo = document.getElementById('canh-bao-zalo');
  function hienCanhBaoWebviewLoi() {
    if (canhBaoZalo) canhBaoZalo.style.display = 'block';
  }
  if (/zalo|messenger|fban|fbav|instagram/i.test(navigator.userAgent)) {
    hienCanhBaoWebviewLoi();
  }

  function tongDungLuong() {
    let n = 0;
    for (const f of daChon) n += f.size;
    for (const f of banGhi) n += f.size;
    return n;
  }

  function kiemTraDungLuong() {
    const mb = tongDungLuong() / 1048576;
    const qua = mb > gioiHanMB;
    nutGui.disabled = qua;
    nutGui.textContent = qua
      ? `Vượt giới hạn (${mb.toFixed(1)}MB / ${gioiHanMB}MB)`
      : 'Gửi đối chứng cho sếp';
  }

  // Đồng bộ lại oTep.files từ mảng daChon — trình duyệt luôn GHI ĐÈ
  // oTep.files mỗi lần người dùng mở hộp thoại chọn tệp, nên phải tự gộp
  // trong JS rồi gán lại bằng DataTransfer, không thì mỗi lần bấm "Chọn
  // tệp" thêm sẽ mất hết những tệp đã chọn trước đó (đây là nguyên nhân
  // chính khiến không "chọn nhiều được" khi phải mở lại hộp thoại — VD
  // chọn ảnh trước, mở lại để chọn thêm video).
  function dongBoOTep() {
    const dt = new DataTransfer();
    for (const f of daChon) dt.items.add(f);
    oTep.files = dt.files;
  }

  function veLaiXemTruoc() {
    xemTruoc.innerHTML = '';
    daChon.forEach((f, idx) => {
      const o = document.createElement('div');
      o.className = 'tep';
      if (f.type.startsWith('image/')) {
        o.innerHTML = `<img src="${URL.createObjectURL(f)}" alt="">`;
      } else if (f.type.startsWith('video/')) {
        o.innerHTML = `<video src="${URL.createObjectURL(f)}" preload="metadata" muted playsinline></video>`;
      } else {
        o.innerHTML = `<span class="tep-khac">📄<span>${f.name.slice(0, 22)}</span></span>`;
      }
      const xoa = document.createElement('button');
      xoa.type = 'button';
      xoa.className = 'tep-xoa';
      xoa.textContent = '✕';
      xoa.title = 'Bỏ tệp này';
      xoa.addEventListener('click', () => {
        daChon.splice(idx, 1);
        dongBoOTep();
        veLaiXemTruoc();
        kiemTraDungLuong();
      });
      o.appendChild(xoa);
      xemTruoc.appendChild(o);
    });
  }

  function gomTuInput(input) {
    if (!input) return;
    input.addEventListener('change', () => {
      if (input.files.length === 0) {
        hienCanhBaoWebviewLoi();
        return;
      }
      for (const f of input.files) {
        const daCo = daChon.some(
          (x) => x.name === f.name && x.size === f.size && x.lastModified === f.lastModified
        );
        if (!daCo) daChon.push(f);
      }
      input.value = '';   // reset để lần sau lỡ chọn lại đúng tệp cũ vẫn bắn 'change'
      dongBoOTep();
      veLaiXemTruoc();
      kiemTraDungLuong();
    });
  }
  gomTuInput(oTepAnhVideo);
  gomTuInput(oTepKhac);

  /* ---- ghi âm ---- */
  const nutGhi = document.getElementById('nut-ghi-am');
  const dsGhi = document.getElementById('ds-ghi-am');
  const dongHo = document.getElementById('dong-ho-ghi');
  let mr = null, cacDoan = [], demGio = null;

  function dinhDangHoTro() {
    // Safari iOS trả mp4, Chrome/Firefox trả webm — hỏi trình duyệt thay vì đoán
    for (const t of ['audio/webm', 'audio/mp4', 'audio/ogg']) {
      if (window.MediaRecorder && MediaRecorder.isTypeSupported(t)) return t;
    }
    return '';
  }

  if (nutGhi) {
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      nutGhi.disabled = true;
      nutGhi.textContent = 'Trình duyệt không hỗ trợ ghi âm';
    }
    nutGhi.addEventListener('click', async () => {
      if (mr && mr.state === 'recording') { mr.stop(); return; }
      try {
        const luong = await navigator.mediaDevices.getUserMedia({ audio: true });
        const kieu = dinhDangHoTro();
        mr = new MediaRecorder(luong, kieu ? { mimeType: kieu } : undefined);
        cacDoan = [];
        mr.ondataavailable = (e) => e.data.size && cacDoan.push(e.data);
        mr.onstop = () => {
          luong.getTracks().forEach((t) => t.stop());
          clearInterval(demGio);
          dongHo.textContent = '';
          nutGhi.textContent = '● Bắt đầu ghi âm';
          nutGhi.classList.remove('nut--do');

          const kieuThat = mr.mimeType || kieu || 'audio/webm';
          const duoi = kieuThat.includes('mp4') ? 'm4a' : kieuThat.includes('ogg') ? 'ogg' : 'webm';
          const blob = new Blob(cacDoan, { type: kieuThat });
          const file = new File([blob], `ghi-am-${Date.now()}.${duoi}`, { type: kieuThat });
          banGhi.push(file);

          const hang = document.createElement('div');
          hang.style.cssText = 'display:flex;gap:8px;align-items:center;margin-bottom:6px';
          hang.innerHTML = `<audio controls src="${URL.createObjectURL(blob)}" style="flex:1"></audio>`;
          const xoa = document.createElement('button');
          xoa.type = 'button';
          xoa.className = 'nut nut--phu nut--nho';
          xoa.textContent = 'Xoá';
          xoa.onclick = () => {
            banGhi.splice(banGhi.indexOf(file), 1);
            hang.remove();
            kiemTraDungLuong();
          };
          hang.appendChild(xoa);
          dsGhi.appendChild(hang);
          kiemTraDungLuong();
        };
        mr.start();
        nutGhi.textContent = '■ Dừng ghi';
        nutGhi.classList.add('nut--do');
        let giay = 0;
        demGio = setInterval(() => {
          giay += 1;
          dongHo.textContent = `${String((giay / 60) | 0).padStart(2, '0')}:${String(giay % 60).padStart(2, '0')}`;
          if (giay >= 600) mr.stop();     // chặn ở 10 phút
        }, 1000);
      } catch (e) {
        alert('Không truy cập được micro. Cho phép quyền micro cho trang này rồi thử lại.');
      }
    });
  }

  form.addEventListener('submit', (e) => {
    // Gắn các bản ghi âm vào input file trước khi gửi
    if (banGhi.length && oTep) {
      const dt = new DataTransfer();
      for (const f of oTep.files) dt.items.add(f);
      for (const f of banGhi) dt.items.add(f);
      oTep.files = dt.files;
      banGhi.length = 0;
    }
    if (!oTep.files.length && !form.querySelector('#ghi_chu').value.trim()) {
      e.preventDefault();
      alert('Gửi ít nhất 1 tệp hoặc viết mô tả kết quả.');
      return;
    }
    nutGui.disabled = true;
    nutGui.textContent = 'Đang tải lên…';
  });
}

document.addEventListener('DOMContentLoaded', khoiTaoChamCong);

/* --------------------------------------------- sếp đính kèm ảnh khi đánh giá */
function khoiTaoDanhGia(idForm, idChonAnh, idAnhAn, idXemTruoc, idCanhBao) {
  idForm = idForm || 'form-danh-gia';
  idChonAnh = idChonAnh || 'chon-anh-danh-gia';
  idAnhAn = idAnhAn || 'anh-danh-gia-an';
  idXemTruoc = idXemTruoc || 'xem-truoc-danh-gia';
  idCanhBao = idCanhBao || 'canh-bao-zalo-danh-gia';

  const form = document.getElementById(idForm);
  if (!form) return;

  const oAnh = document.getElementById(idChonAnh);   // input hiển thị, dùng để mở hộp thoại
  const oAnhAn = document.getElementById(idAnhAn);   // input ẩn, thực sự gửi lên server
  const xemTruoc = document.getElementById(idXemTruoc);
  let daChon = [];   // TOÀN BỘ ảnh đã chọn/dán, gộp qua nhiều lần — cùng cơ chế với khoiTaoDoiChung()

  function dongBoOAnh() {
    const dt = new DataTransfer();
    for (const f of daChon) dt.items.add(f);
    oAnhAn.files = dt.files;
  }

  function veLaiXemTruoc() {
    xemTruoc.innerHTML = '';
    daChon.forEach((f, idx) => {
      const o = document.createElement('div');
      o.className = 'tep';
      o.innerHTML = `<img src="${URL.createObjectURL(f)}" alt="">`;
      const xoa = document.createElement('button');
      xoa.type = 'button';
      xoa.className = 'tep-xoa';
      xoa.textContent = '✕';
      xoa.title = 'Bỏ ảnh này';
      xoa.addEventListener('click', () => {
        daChon.splice(idx, 1);
        dongBoOAnh();
        veLaiXemTruoc();
      });
      o.appendChild(xoa);
      xemTruoc.appendChild(o);
    });
  }

  function themAnh(file) {
    const daCo = daChon.some(
      (x) => x.name === file.name && x.size === file.size && x.lastModified === file.lastModified
    );
    if (!daCo) daChon.push(file);
    dongBoOAnh();
    veLaiXemTruoc();
  }

  const canhBaoZaloDanhGia = document.getElementById(idCanhBao);
  if (canhBaoZaloDanhGia && /zalo|messenger|fban|fbav|instagram/i.test(navigator.userAgent)) {
    canhBaoZaloDanhGia.style.display = 'block';
  }

  if (oAnh) {
    oAnh.addEventListener('change', () => {
      if (oAnh.files.length === 0) {
        if (canhBaoZaloDanhGia) canhBaoZaloDanhGia.style.display = 'block';
        return;
      }
      for (const f of oAnh.files) themAnh(f);
      oAnh.value = '';   // reset để chọn lại đúng ảnh cũ vẫn bắn 'change'
    });
  }

  // Dán ảnh Ctrl+V (Cmd+V trên Mac) — vừa cắt/chụp màn hình xong dán thẳng
  // vào, không cần lưu ra file rồi mới bấm chọn. Bắt ở document (không chỉ
  // riêng ô ảnh) để dán được dù đang bấm vào đâu trên trang chi tiết việc,
  // miễn còn đang ở trang có form đánh giá này. Cả 2 form (đánh giá lần
  // đầu / đánh giá lại) không bao giờ cùng hiện 1 lúc nên không lo dán 1
  // lần bị nhân đôi vào cả 2 nơi.
  document.addEventListener('paste', (e) => {
    const items = (e.clipboardData || window.clipboardData)?.items;
    if (!items) return;
    let coAnh = false;
    for (const it of items) {
      if (it.kind === 'file' && it.type.startsWith('image/')) {
        const f = it.getAsFile();
        if (!f) continue;
        const duoi = (f.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
        const ten = f.name && f.name !== 'image.png' ? f.name : `dan-anh-${Date.now()}.${duoi}`;
        themAnh(new File([f], ten, { type: f.type }));
        coAnh = true;
      }
    }
    if (coAnh) e.preventDefault();
  });
}

// Bộ lọc gọn trên điện thoại: nút "Lọc" mở/đóng phần chọn lọc.
document.querySelectorAll('.bo-loc').forEach(function (f) {
  var nut = f.querySelector('.bo-loc-nut');
  if (!nut) return;
  nut.addEventListener('click', function () {
    var mo = f.classList.toggle('mo');
    nut.setAttribute('aria-expanded', mo ? 'true' : 'false');
  });
});

// Bảng .bang-the: gắn nhãn cột (từ <th>) vào từng ô để trên điện thoại hiện
// dạng thẻ "NHÃN / giá trị" thay vì phải cuộn ngang.
document.querySelectorAll('table.bang-the').forEach(function (t) {
  var nhan = Array.prototype.map.call(t.querySelectorAll('thead th'), function (th) {
    return th.textContent.trim();
  });
  t.querySelectorAll('tbody tr').forEach(function (tr) {
    var cot = 0;
    Array.prototype.forEach.call(tr.children, function (td) {
      var span = parseInt(td.getAttribute('colspan') || '1', 10);
      if (span === 1 && nhan[cot] && !td.hasAttribute('data-nhan')) td.setAttribute('data-nhan', nhan[cot]);
      cot += span;
    });
  });
});

// Chống gửi 2 lần: bấm nút (hoặc "Xác nhận" chữ ký) 2 lần liên tiếp, hay mạng
// chậm bấm lại — chỉ lượt gửi ĐẦU TIÊN của mỗi form POST được đi. Không dùng
// disabled cho nút (sẽ làm mất name/value của nút bấm, VD "Lưu & gửi thử").
document.addEventListener('submit', function (e) {
  var f = e.target;
  if (!f || (f.method || '').toLowerCase() !== 'post' || e.defaultPrevented) return;
  if (f.dataset.dangGui === '1') { e.preventDefault(); return; }
  f.dataset.dangGui = '1';
  var nut = e.submitter;
  if (nut && nut.tagName === 'BUTTON') {
    nut.dataset.chuCu = nut.innerHTML;
    nut.innerHTML = 'Đang gửi…';
    nut.style.opacity = '.6';
    nut.style.pointerEvents = 'none';
  }
  // Phòng khi gửi thất bại mà trang không chuyển (mất mạng): 20s sau cho gửi lại.
  setTimeout(function () { mo(f); }, 20000);
});
function mo(f) {
  delete f.dataset.dangGui;
  f.querySelectorAll('button').forEach(function (b) {
    if (b.dataset.chuCu) { b.innerHTML = b.dataset.chuCu; delete b.dataset.chuCu; }
    b.style.opacity = ''; b.style.pointerEvents = '';
  });
}
// Quay lại trang bằng nút Back (trình duyệt giữ trang cũ) -> mở khoá form.
window.addEventListener('pageshow', function (e) {
  if (e.persisted) document.querySelectorAll('form[data-dang-gui]').forEach(mo);
});

/* ---- Ô nhập có dropdown gợi ý ----
   <div class="combo"><input data-combo='["A","B"]'> hoặc data-combo-url="/..."></div>
   Bấm vào ô là hiện danh sách; gõ đến đâu lọc đến đó (không phân biệt dấu).
   data-combo-submit: chọn xong thì gửi form luôn. */
(function () {
  const boDau = (s) => (s || '').normalize('NFD').replace(/[̀-ͯ]/g, '')
    .replace(/đ/g, 'd').replace(/Đ/g, 'D').toLowerCase().replace(/\s+/g, ' ').trim();

  document.querySelectorAll('input[data-combo], input[data-combo-url]').forEach((o) => {
    const boc = o.closest('.combo');
    if (!boc) return;
    o.setAttribute('autocomplete', 'off');
    const ul = document.createElement('ul');
    ul.className = 'combo-ds';
    boc.appendChild(ul);
    let tinh = [];
    try { tinh = JSON.parse(o.dataset.combo || '[]'); } catch (e) { tinh = []; }
    const url = o.dataset.comboUrl;
    let muc = [], chon = -1, hen = null, lanGoi = 0;

    function ve(ds) {
      muc = ds; chon = -1;
      ul.innerHTML = '';
      if (!ds.length) {
        if (url && !o.value.trim()) { boc.classList.remove('mo'); return; }
        const li = document.createElement('li');
        li.className = 'trong-ds';
        li.textContent = url ? 'Không có gợi ý' : (tinh.length ? 'Không khớp — cứ gõ tiếp để nhập mới' : 'Chưa có — gõ để nhập mới');
        ul.appendChild(li);
      }
      ds.forEach((m, i) => {
        const li = document.createElement('li');
        const span = document.createElement('span');
        span.textContent = m.text;
        li.appendChild(span);
        if (m.phu) { const s = document.createElement('small'); s.textContent = m.phu; li.appendChild(s); }
        li.addEventListener('mousedown', (e) => { e.preventDefault(); lay(i); });
        ul.appendChild(li);
      });
      boc.classList.add('mo');
    }

    function lay(i) {
      const m = muc[i];
      if (!m) return;
      o.value = m.text;
      boc.classList.remove('mo');
      o.dispatchEvent(new Event('change', { bubbles: true }));
      if (o.hasAttribute('data-combo-submit') && o.form) o.form.submit();
    }

    function capNhat() {
      const tu = boDau(o.value);
      if (url) {
        clearTimeout(hen);
        if (!tu) { ve([]); return; }
        hen = setTimeout(() => {
          const lan = ++lanGoi;
          fetch(url + '?q=' + encodeURIComponent(o.value), { credentials: 'same-origin' })
            .then((r) => r.json()).then((ds) => {
              if (lan !== lanGoi) return;
              ve(ds.map((d) => ({ text: d.text, phu: d.loai === 'ma' ? 'Mã · ' + (d.phu || '') : 'Khách hàng' })));
            }).catch(() => {});
        }, 180);
      } else {
        ve(tinh.filter((t) => !tu || boDau(t).includes(tu)).slice(0, 50).map((t) => ({ text: t })));
      }
    }

    o.addEventListener('focus', capNhat);
    o.addEventListener('click', () => { if (!boc.classList.contains('mo')) capNhat(); });
    o.addEventListener('input', capNhat);
    o.addEventListener('blur', () => setTimeout(() => boc.classList.remove('mo'), 120));
    o.addEventListener('keydown', (e) => {
      if (!boc.classList.contains('mo') || !muc.length) return;
      const li = ul.querySelectorAll('li');
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        chon = (chon + (e.key === 'ArrowDown' ? 1 : -1) + muc.length) % muc.length;
        li.forEach((x, i) => x.classList.toggle('chon', i === chon));
        li[chon].scrollIntoView({ block: 'nearest' });
      } else if (e.key === 'Enter' && chon >= 0) {
        e.preventDefault(); lay(chon);
      } else if (e.key === 'Escape') {
        boc.classList.remove('mo');
      }
    });
  });
})();