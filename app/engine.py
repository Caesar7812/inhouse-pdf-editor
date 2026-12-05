"""사내 PDF 편집기 - 편집 엔진 (PyMuPDF + numpy).

핵심 원칙
- 지우기는 흰 상자를 덮지 않는다. 글자·작은 도형은 PDF에서 실제로 빼고, 이미지 속 글자는 주변 배경으로 복원한다.
- 지정한 영역 밖은 바꾸지 않는다. 여러 페이지가 공유하는 이미지는 해당 페이지용 사본만 고친다.
"""
import io, os, re, threading, zlib, hashlib, math
from collections import Counter, OrderedDict
import numpy as np
import fitz

FONT_DIR = os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts")


def _font(name):
    p = os.path.join(FONT_DIR, name)
    return p if os.path.exists(p) else None


# (PDF 글꼴 이름에 들어가는 단어, 굵기 순 후보 파일)
FONT_FAMILIES = [
    (("malgun",), ["malgunsl.ttf", "malgun.ttf", "malgunbd.ttf"]),
    (("h2gtre", "hygothic-extra", "견고딕"), ["H2GTRE.TTF"]),
    (("h2gtrm", "hygothic-medium", "중고딕"), ["H2GTRM.TTF", "H2GTRE.TTF"]),
    (("h2gprm", "hygraphic"), ["H2GPRM.TTF"]),
    (("h2gsrb", "hysinmyeongjo"), ["H2GSRB.TTF"]),
    (("nanumgothic",), ["NanumGothicLight.ttf", "NanumGothic.ttf", "NanumGothicBold.ttf", "NanumGothicExtraBold.ttf"]),
    (("nanummyeongjo",), ["NanumMyeongjo.ttf", "NanumMyeongjoBold.ttf"]),
    (("gulim", "dotum"), ["gulim.ttc"]),
    (("batang", "gungsuh"), ["batang.ttc"]),
    (("arial",), ["arial.ttf", "arialbd.ttf"]),
    (("times",), ["times.ttf", "timesbd.ttf"]),
]
DEFAULT_FAMILY = ["malgunsl.ttf", "malgun.ttf", "malgunbd.ttf"]
JPEG_QUALITY = 90


def font_candidates(pdf_font_name):
    n = (pdf_font_name or "").lower()
    for keys, files in FONT_FAMILIES:
        if any(k in n for k in keys):
            got = [f for f in (_font(x) for x in files) if f]
            if got:
                return got
    return [f for f in (_font(x) for x in DEFAULT_FAMILY) if f]


# ---------------------------------------------------------------- 공통 이미지 연산
def _dilate(m, r):
    """이진 팽창. 반지름이 작으면 원형, 크면 정사각형(적분 영상: 반지름과 상관없이 빠르다)."""
    if r <= 0:
        return m.copy()
    if r <= 3:
        out = m.copy()
        p = np.pad(m, r)
        H, W = m.shape
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if dy * dy + dx * dx <= r * r:
                    out |= p[r + dy:r + dy + H, r + dx:r + dx + W]
        return out
    k = 2 * r + 1
    a = np.pad(m.astype(np.int32), ((0, 0), (r + 1, r))).cumsum(1)
    a = (a[:, k:] - a[:, :-k]) > 0
    b = np.pad(a.astype(np.int32), ((r + 1, r), (0, 0))).cumsum(0)
    return (b[k:] - b[:-k]) > 0


def _box_blur(a, r):
    """HxWxC 평균 필터 (적분 영상)."""
    p = np.pad(a.astype(np.float64), ((r + 1, r), (r + 1, r), (0, 0)), mode="edge").cumsum(0).cumsum(1)
    k = 2 * r + 1
    s = p[k:, k:] - p[:-k, k:] - p[k:, :-k] + p[:-k, :-k]
    return (s / (k * k)).astype(np.float32)


def _harmonic(v, mask, iters=40):
    """v[mask]를 주변 값에서 매끈하게 채운다 (다중 격자 야코비). v: HxWxC.
    가려진 부분을 둘러싼 최소 영역만 계산한다. 결과는 전체를 계산할 때와 같다."""
    v = np.array(v, dtype=np.float32, copy=True)
    if not mask.any():
        return v
    ys, xs = np.nonzero(mask)
    y0, y1 = max(int(ys.min()) - 1, 0), min(int(ys.max()) + 2, mask.shape[0])
    x0, x1 = max(int(xs.min()) - 1, 0), min(int(xs.max()) + 2, mask.shape[1])
    v[y0:y1, x0:x1] = _harmonic_core(v[y0:y1, x0:x1].copy(), mask[y0:y1, x0:x1], iters)
    return v


def _harmonic_core(v, mask, iters):
    H, W = mask.shape
    known = ~mask
    if min(H, W) >= 8 and mask.sum() > 64:
        h2, w2 = (H + 1) // 2, (W + 1) // 2
        pv = np.zeros((h2 * 2, w2 * 2, v.shape[2]), np.float32); pk = np.zeros((h2 * 2, w2 * 2), np.float32)
        pv[:H, :W] = v * known[..., None]; pk[:H, :W] = known
        sv = pv.reshape(h2, 2, w2, 2, -1).sum((1, 3)); sk = pk.reshape(h2, 2, w2, 2).sum((1, 3))
        coarse = _harmonic_core(sv / np.maximum(sk, 1)[..., None], sk == 0, iters)
        up = np.repeat(np.repeat(coarse, 2, 0), 2, 1)[:H, :W]
        v[mask] = up[mask]
    else:
        v[mask] = v[known].mean(0) if known.any() else 0
    # 가려진 화소만 상하좌우 평균으로 바꾸기를 되풀이한다 (가장자리는 바로 안쪽 화소를 이어 쓴다)
    p = np.empty((H + 2, W + 2, v.shape[2]), np.float32)
    p[1:-1, 1:-1] = v
    inner = p[1:-1, 1:-1]; m = mask[..., None]
    for _ in range(iters):
        p[0, 1:-1] = p[1, 1:-1]; p[-1, 1:-1] = p[-2, 1:-1]
        p[:, 0] = p[:, 1]; p[:, -1] = p[:, -2]
        avg = p[:-2, 1:-1] + p[2:, 1:-1]
        avg += p[1:-1, :-2]; avg += p[1:-1, 2:]; avg *= 0.25
        np.copyto(inner, avg, where=m)
    return inner


def _best_offset(a, mask, busy, max_shift):
    """구멍을 메울 '배경 견본' 위치를 찾는다. 가로·세로로 옮긴 위치 중 구멍 둘레의 무늬(격자선·질감)가
    가장 잘 이어지고 글자가 없는 곳을 고른다. 거칠게 훑은 뒤 가장 좋은 곳 주변을 촘촘히 본다."""
    H, W = mask.shape
    band = _dilate(mask, 4) & ~mask
    ys, xs = np.nonzero(band)
    my, mx = np.nonzero(mask)
    if not len(ys) or not len(my):
        return None
    y0, y1 = min(ys.min(), my.min()), max(ys.max(), my.max())
    x0, x1 = min(xs.min(), mx.min()), max(xs.max(), mx.max())
    rng = np.random.default_rng(0)
    if len(ys) > 3000:
        sel = rng.choice(len(ys), 3000, replace=False); ys, xs = ys[sel], xs[sel]
    if len(my) > 6000:
        sel = rng.choice(len(my), 6000, replace=False); my, mx = my[sel], mx[sel]
    ref = a[ys, xs]

    def evaluate(shifts):
        ok = [(dy, dx) for dy, dx in shifts if y0 + dy >= 0 and y1 + dy < H and x0 + dx >= 0 and x1 + dx < W]
        best, best_err = None, None
        for k in range(0, len(ok), 48):
            c = np.array(ok[k:k + 48]); dy = c[:, :1]; dx = c[:, 1:]
            bf = busy[my[None, :] + dy, mx[None, :] + dx].mean(1)
            d = ref[None] - a[ys[None, :] + dy, xs[None, :] + dx]
            m = d.mean(1, keepdims=True)
            err = ((d - m) ** 2).mean((1, 2)) + 0.5 * (m ** 2).mean((1, 2))
            err = err * (1 + (np.abs(c[:, 0]) + np.abs(c[:, 1])) / (8.0 * max_shift))
            err[bf > 0.01] = np.inf
            j = int(np.argmin(err))
            if np.isfinite(err[j]) and (best_err is None or err[j] < best_err):
                best, best_err = (int(c[j, 0]), int(c[j, 1])), float(err[j])
        return best, best_err

    step = max(1, max_shift // 100)
    shifts = [(0, d) for d in range(-max_shift, max_shift + 1, step) if abs(d) >= 3] + \
             [(d, 0) for d in range(-max_shift, max_shift + 1, step) if abs(d) >= 3]
    best, err = evaluate(shifts)
    if best is not None and step > 1:
        dy, dx = best
        near = [(dy, dx + e) for e in range(-step + 1, step) if dy == 0 and abs(dx + e) >= 3] + \
               [(dy + e, dx) for e in range(-step + 1, step) if dx == 0 and abs(dy + e) >= 3]
        b2, e2 = evaluate(near)
        if b2 is not None and e2 < err:
            best, err = b2, e2
    if best is None or err > 300:          # 어울리는 견본이 없다 -> 매끈한 채우기 사용
        return None
    return best



def heal_pixels(a, core, px_per_pt=2.0, jpeg=False, shape=None):
    """a: HxWxC float(0..255) 주변 여유를 포함한 잘라낸 이미지, core: 지울 영역.
    영역 안에서 배경과 다른 화소(글자)만 찾아 주변 배경으로 복원한다. 반환 (결과, 바뀐 화소 수).
    shape가 있으면(같은 표시 지우기) 그 모양의 화소만 지워 이웃 글자·선을 건드리지 않는다."""
    C = a.shape[2]
    blur3 = _box_blur(a, 1)
    ring = _dilate(core, 4) & ~core
    noise = np.median(np.abs(a - blur3).max(2)[ring]) * 1.4826 if ring.any() else 2.0
    thr = float(np.clip(4 * noise + 10, 14, 40))
    if shape is not None:
        grow = max(1, int(round(px_per_pt * 1.0))) + (4 if jpeg else 2)
        mask = _dilate(shape, grow)
        # 넓힌 둘레가 이웃 선·글자에 닿으면 그 부분은 뺀다 (바깥으로 이어진 내용 = 표시가 아님)
        cont = np.abs(a - _box_blur(a, max(3, int(px_per_pt * 3)))).max(2) > thr
        other = cont & _dilate(mask, 3) & ~mask
        for _ in range(grow + 2):
            nxt = (_dilate(other, 1) & cont & mask) | other
            if (nxt == other).all():
                break
            other = nxt
        mask &= ~(other & ~_dilate(shape, 1))
        if not mask.any():
            return a, 0
        base = _harmonic(a, mask)
        if not (shape.any() and np.abs(a - base).max(2)[shape].mean() > thr * 0.5):
            return a, 0                                   # 이 이미지에는 표시가 없다 (가려진 배경 등)
        return _fill(a, mask, blur3, thr, px_per_pt)
    # 빠른 확인: 영역 안이 둘레 색과 거의 같으면(가려진 배경 그림 등) 지울 글자가 없다
    if ring.any():
        med = np.median(a[ring], 0)
        if np.abs(a[core] - med).max() < thr:
            return a, 0
    base = _harmonic(a, core)
    ink = (np.abs(a - base).max(2) > thr) & core
    if not ink.any():
        return a, 0
    # 상자 경계에 살짝 걸친 글자·아이콘 가장자리만 따라간다 (최대 2pt).
    # 바깥으로 늘어난 부분이 크면 이웃 글자·선과 이어진 것이므로 늘리지 않는다.
    contrast = np.abs(a - _box_blur(a, max(3, int(px_per_pt * 3)))).max(2) > thr
    reach = max(1, int(px_per_pt * 2))
    limit = _dilate(core, reach)
    grown = ink.copy()
    for _ in range(reach):
        nxt = _dilate(grown, 1) & contrast & limit | grown
        if (nxt == grown).all():
            break
        grown = nxt
    if (grown & ~core).sum() > 0.35 * ink.sum():
        grown = ink
    # JPEG은 글자 둘레에 압축 잡티가 남으므로 더 넓게 덮는다
    grow = max(2, int(round(px_per_pt * 1.0))) + (4 if jpeg else 2)
    mask = _dilate(grown, grow) & (core | _dilate(grown, 2))
    return _fill(a, mask, blur3, thr, px_per_pt)


def _fill(a, mask, blur3, thr, px_per_pt):
    # 주변 글자·선 등 '바쁜' 화소: 견본 위치에서 제외
    busy = (np.abs(a - _box_blur(a, 3)).max(2) > thr) | mask
    busy = _dilate(busy, 2)
    # 채울 때 가까운 선·글자 색을 끌어오지 않도록, 구멍 둘레의 '바쁜' 화소는 채우기 기준에서 뺀다
    avoid = mask | (busy & _dilate(mask, int(px_per_pt * 4) + 6))
    H, W = mask.shape
    max_shift = int(min(max(H, W) * 0.9, 900))
    off = _best_offset(a, mask, busy, max_shift)
    out = a.copy()
    if off is not None:
        dy, dx = off
        guide = np.roll(a, (-dy, -dx), (0, 1))
        my, mx = np.nonzero(mask)
        wy0, wy1 = max(my.min() - 6, 0), min(my.max() + 7, H)
        wx0, wx1 = max(mx.min() - 6, 0), min(mx.max() + 7, W)
        win = (slice(wy0, wy1), slice(wx0, wx1))
        D = (a - guide)[win]
        D = _harmonic(D, avoid[win])                      # 견본과 주변의 밝기 차이를 부드럽게 보정
        fill = guide[win] + D
        out[win][mask[win]] = fill[mask[win]]
    else:
        base2 = _harmonic(a, avoid)
        near = _dilate(mask, int(px_per_pt * 6) + 4) & ~busy
        resid = (a - blur3)[near]
        if len(resid) < 50:
            resid = (a - blur3)[~busy]
        if len(resid) > 50:                               # 원래 화면의 잔 입자(노이즈) 재현
            rng = np.random.default_rng(7)
            lim = max(2.0, float(np.median(np.abs(resid)) * 3))
            base2[mask] += np.clip(resid[rng.integers(0, len(resid), mask.sum())], -lim, lim) * 0.7
        out[mask] = base2[mask]
    return np.clip(out, 0, 255), int(mask.sum())


# ---------------------------------------------------------------- 이미지 안의 내용 지우기
def _new_image_object(doc, pix, jpeg, smask_xref=None):
    """작은 보조 그림(투명 처리용 1x1 등)을 만든다."""
    cs = "/DeviceRGB" if pix.n == 3 else "/DeviceGray"
    nx = doc.get_new_xref()
    extra = f"/SMask {smask_xref} 0 R" if smask_xref else ""
    doc.update_object(nx, f"<</Type/XObject/Subtype/Image/Width {pix.w}/Height {pix.h}/ColorSpace {cs}/BitsPerComponent 8{extra}>>")
    doc.update_stream(nx, pix.samples, compress=True)
    return nx


_STD_LUM = [16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56,
            14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92,
            49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99]


def jpeg_quality(data):
    """JPEG 압축표(DQT)로 원래 품질(1~100)을 추정한다. 모르면 None."""
    i = data.find(b"\xff\xdb")
    if i < 0 or len(data) < i + 5 + 64 or data[i + 4] >> 4:
        return None
    s = sum(data[i + 5:i + 5 + 64]); best, err = None, None
    for Q in range(10, 101):
        scale = 5000 / Q if Q < 50 else 200 - 2 * Q
        t = sum(min(max(int((v * scale + 50) // 100), 1), 255) for v in _STD_LUM)
        e = abs(t - s)
        if err is None or e < err:
            best, err = Q, e
    return best


def source_jpeg_quality(doc, xref):
    """그림을 다시 저장할 JPEG 품질 (원래 JPEG이면 원본 품질 +3, 70~95). JPEG이 아니면 None."""
    kind, val = doc.xref_get_key(xref, "InhouseQ")            # v2.2에서 편집한 그림
    if kind != "null":
        q = int(float(val))
        return q or None
    kind, val = doc.xref_get_key(xref, "InhouseJpeg")         # v2.1에서 편집한 그림
    if kind != "null":
        return JPEG_QUALITY if val == "true" else int(float(val))
    if "DCT" not in doc.xref_get_key(xref, "Filter")[1]:
        return None
    try:
        q = jpeg_quality(doc.xref_stream_raw(xref))
    except Exception:
        q = None
    return int(min(95, max(70, (q or 87) + 3)))


_PRIVATE_KEYS = ("InhouseEdit", "InhouseQ", "InhouseJpeg")


def _finalize_images(doc):
    """저장 직전: v2.1 방식(무손실로 둔 편집 그림)이 남아 있으면 JPEG로 바꾸고, 편집기 내부 표시 키를 지운다."""
    for x in range(1, doc.xref_length()):
        try:
            kind, val = doc.xref_get_key(x, "InhouseJpeg")
            if kind != "null":
                q = JPEG_QUALITY if val == "true" else int(float(val))
                pix = fitz.Pixmap(doc, x)
                if pix.alpha:
                    pix = fitz.Pixmap(pix, 0)
                doc.update_stream(x, pix.tobytes("jpeg", jpg_quality=q), compress=False)
                doc.xref_set_key(x, "Filter", "/DCTDecode")
                doc.xref_set_key(x, "DecodeParms", "null")
            for k in _PRIVATE_KEYS:
                if doc.xref_get_key(x, k)[0] != "null":
                    doc.xref_set_key(x, k, "null")
        except Exception:
            continue


# ---------------------------------------------------------------- 편집 중인 그림 화소 보관 (빠르고 화질이 누적해 떨어지지 않게)
_PIX = OrderedDict()               # 그림 xref -> (uint8 배열 HxWxC[+알파], 색 채널 수). 지금 편집 중인 문서 하나만 기억한다
_PIX_BYTES = [0]
_PIX_LIMIT = 128 * 1024 * 1024
_CUR = {"doc": None, "users": None}  # 기억이 가리키는 문서, 그림 xref -> {그 그림을 쓰는 페이지 xref}


def reset_caches(doc=None):
    """문서를 새로 열거나 실행 취소·페이지 구조 변경·용량 줄이기 뒤에 부른다. 보관한 화소와 사용처 정보를 버린다."""
    if doc is None or doc is _CUR["doc"]:
        _PIX.clear(); _PIX_BYTES[0] = 0; _CUR["doc"] = None; _CUR["users"] = None


def _bind(doc):
    if _CUR["doc"] is not doc:                          # 다른 문서를 편집하기 시작했다
        reset_caches(); _CUR["doc"] = doc


def _pix_get(doc, xref):
    _bind(doc)
    v = _PIX.get(xref)
    if v is not None:
        _PIX.move_to_end(xref)
    return v


def _pix_put(doc, xref, arr, nc):
    _bind(doc)
    if xref in _PIX:
        _PIX_BYTES[0] -= _PIX.pop(xref)[0].nbytes
    _PIX[xref] = (arr, nc); _PIX_BYTES[0] += arr.nbytes
    while _PIX_BYTES[0] > _PIX_LIMIT and len(_PIX) > 1:
        _PIX_BYTES[0] -= _PIX.popitem(last=False)[1][0].nbytes


def images_changed(doc):
    """그림을 새로 넣은 뒤 부른다. 같은 그림을 여러 페이지가 함께 쓰는지 다시 계산하게 한다."""
    if _CUR["doc"] is doc:
        _CUR["users"] = None


def _users(doc):
    """그림 xref -> 그 그림을 쓰는 페이지 xref 모음 (필요할 때 한 번 계산)."""
    _bind(doc)
    if _CUR["users"] is None:
        m = {}
        for pno in range(len(doc)):
            px = doc.page_xref(pno)
            for im in doc.get_page_images(pno, full=True):
                m.setdefault(im[0], set()).add(px)
        _CUR["users"] = m
    return _CUR["users"]


def _write_image(doc, page, xref, arr, nc, quality):
    """편집한 화소를 문서에 쓴다. 이 페이지만 쓰는 '편집 그림'이면 그 자리에서 고치고, 아니면 새 그림을 만들어
    이 페이지만 가리키게 한다(다른 페이지는 원본 그대로). 원래 JPEG은 원래 품질로 압축한다.
    화소는 따로 보관해 다음 편집 때 압축본을 다시 풀지 않으므로 화질이 누적해 떨어지지 않는다."""
    h, w = arr.shape[:2]
    color = np.ascontiguousarray(arr[..., :nc])
    if quality:
        pix = fitz.Pixmap(fitz.csRGB if nc == 3 else fitz.csGRAY, w, h, color.tobytes(), False)
        data, filt = pix.tobytes("jpeg", jpg_quality=int(quality)), "/DCTDecode"
    else:
        data, filt = zlib.compress(color.tobytes(), 3), "/FlateDecode"
    users = _users(doc)
    px = page.xref
    here = users.get(xref, set()) <= {px}                  # 이 페이지만 쓰는 그림은 그 자리에서 고친다 (문서가 불어나지 않는다)
    ours = here and doc.xref_get_key(xref, "InhouseEdit")[1] == "true"
    nx = xref if here else doc.get_new_xref()
    smask = ""
    if arr.shape[2] > nc:                                   # 투명도(알파)는 무손실로 둔다
        sx = None
        if ours:
            sk, sv = doc.xref_get_key(xref, "SMask")
            if sk == "xref":
                sx = int(sv.split()[0])
        if sx is None:
            sx = doc.get_new_xref()
        doc.update_object(sx, f"<</Type/XObject/Subtype/Image/Width {w}/Height {h}/ColorSpace/DeviceGray/BitsPerComponent 8>>")
        doc.update_stream(sx, zlib.compress(np.ascontiguousarray(arr[..., nc]).tobytes(), 3), compress=False)
        doc.xref_set_key(sx, "Filter", "/FlateDecode")
        smask = f"/SMask {sx} 0 R"
    cs = "/DeviceRGB" if nc == 3 else "/DeviceGray"
    doc.update_object(nx, f"<</Type/XObject/Subtype/Image/Width {w}/Height {h}/ColorSpace {cs}/BitsPerComponent 8"
                          f"{smask}/InhouseEdit true/InhouseQ {int(quality or 0)}>>")
    doc.update_stream(nx, data, compress=False)
    doc.xref_set_key(nx, "Filter", filt)
    if not here:
        _point_page_to_image(page, xref, nx)
        users.setdefault(nx, set()).add(px)
        users.get(xref, set()).discard(px)
    return nx



def _point_page_to_image(page, xref, nx):
    """이 페이지가 쓰는 이미지 참조만 새 이미지로 바꾼다. 다른 페이지는 원본을 계속 쓴다."""
    doc = page.parent
    pxref = page.xref
    names = [im[7] for im in page.get_images(full=True) if im[0] == xref and im[9] == 0]
    if not names:
        return False
    kind, val = doc.xref_get_key(pxref, "Resources")
    if kind == "xref":
        doc.xref_set_key(pxref, "Resources", doc.xref_object(int(val.split()[0]), compressed=True))
    for nm in names:
        doc.xref_set_key(pxref, f"Resources/XObject/{nm}", f"{nx} 0 R")
    return True


def _resample(shape, h, w, flip_x=False, flip_y=False):
    sh, sw = shape.shape
    yi = np.minimum(((np.arange(h) + 0.5) / h * sh).astype(int), sh - 1)
    xi = np.minimum(((np.arange(w) + 0.5) / w * sw).astype(int), sw - 1)
    out = shape[yi][:, xi]
    if flip_x: out = out[:, ::-1]
    if flip_y: out = out[::-1]
    return out


def erase_raster(page, rect, shape=None):
    doc = page.parent
    report = []
    direct = {im[0] for im in page.get_images(full=True) if im[9] == 0}
    for info in page.get_image_info(xrefs=True):
        ib = fitz.Rect(info["bbox"]); xref = info["xref"]
        if not xref or not ib.intersects(rect):
            continue
        a_, b_, c_, d_ = info["transform"][:4]
        if abs(b_) > 1e-3 or abs(c_) > 1e-3:
            report.append(("skip-rotated", xref)); continue
        if doc.xref_get_key(xref, "ImageMask")[1] == "true":
            report.append(("skip-mask", xref)); continue
        if xref not in direct:
            report.append(("skip-nested", xref)); continue
        if shape is None and fitz.Rect(rect).contains(ib + (0.5, 0.5, -0.5, -0.5)):
            # 영역 안에 완전히 들어간 이미지(겹쳐 놓은 제목 그림 등)는 투명하게 만든다
            clear = fitz.Pixmap(fitz.csGRAY, 1, 1, b"\x00", False)
            smx = _new_image_object(doc, clear, jpeg=False)
            nx = _new_image_object(doc, fitz.Pixmap(fitz.csGRAY, 1, 1, b"\xff", False), jpeg=False, smask_xref=smx)
            report.append(("removed" if _point_page_to_image(page, xref, nx) else "skip-nested", xref))
            _CUR["users"] = None
            continue
        users = _users(doc)
        ours = doc.xref_get_key(xref, "InhouseEdit")[1] == "true" and users.get(xref, set()) <= {page.xref}
        hit = _pix_get(doc, xref)
        if hit is not None:
            arr, nc = hit
            if not ours:
                arr = arr.copy()                    # 다른 페이지도 쓰는 그림: 보관본은 그대로 둔다
        else:
            pix = fitz.Pixmap(doc, xref)
            if pix.alpha:
                pix = fitz.Pixmap(pix, 0)
            if pix.n not in (1, 3):
                pix = fitz.Pixmap(fitz.csRGB, pix)
            nc = pix.n
            arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, pix.n)
            sm_kind, sm_val = doc.xref_get_key(xref, "SMask")
            if sm_kind == "xref":
                sp = fitz.Pixmap(doc, int(sm_val.split()[0]))
                if (sp.w, sp.h) != (pix.w, pix.h) or sp.n != 1:
                    report.append(("skip-smask-size", xref)); continue
                arr = np.concatenate([arr, np.frombuffer(sp.samples, np.uint8).reshape(sp.h, sp.w, 1)], 2)
            else:
                arr = arr.copy()
        Hh, Ww = arr.shape[:2]
        sx, sy = Ww / ib.width, Hh / ib.height
        r = fitz.Rect(rect) if shape is not None else (rect & ib)      # 모양은 표시 상자 전체 기준
        cx0, cx1 = (r.x0 - ib.x0) * sx, (r.x1 - ib.x0) * sx
        cy0, cy1 = (r.y0 - ib.y0) * sy, (r.y1 - ib.y0) * sy
        if a_ < 0: cx0, cx1 = Ww - cx1, Ww - cx0
        if d_ < 0: cy0, cy1 = Hh - cy1, Hh - cy0
        fx0, fy0 = int(round(cx0)), int(round(cy0))
        fx1, fy1 = int(round(cx1)), int(round(cy1))
        cx0, cy0 = max(fx0, 0), max(fy0, 0)
        cx1, cy1 = min(fx1, Ww), min(fy1, Hh)
        if cx1 <= cx0 or cy1 <= cy0:
            continue
        # 주변 여유는 가로·세로를 따로 잡는다 (넓은 줄은 위아래 여유를 작게) -> 계산량이 크게 준다
        ctx_x = int(min((cx1 - cx0) * 1.2 + 12, 400))
        ctx_y = int(min((cy1 - cy0) * 1.5 + 16, 400))
        x0, x1 = max(cx0 - ctx_x, 0), min(cx1 + ctx_x, Ww)
        y0, y1 = max(cy0 - ctx_y, 0), min(cy1 + ctx_y, Hh)
        crop = arr[y0:y1, x0:x1].astype(np.float32)
        core = np.zeros(crop.shape[:2], bool); core[cy0 - y0:cy1 - y0, cx0 - x0:cx1 - x0] = True
        quality = source_jpeg_quality(doc, xref)
        shp = None
        if shape is not None:
            full = _resample(shape, fy1 - fy0, fx1 - fx0, a_ < 0, d_ < 0)
            shp = np.zeros(crop.shape[:2], bool)
            shp[cy0 - y0:cy1 - y0, cx0 - x0:cx1 - x0] = full[cy0 - fy0:cy1 - fy0, cx0 - fx0:cx1 - fx0]
        healed, n = heal_pixels(crop, core, px_per_pt=(sx + sy) / 2, jpeg=bool(quality), shape=shp)
        if n == 0:
            report.append(("clean", xref)); continue
        arr[y0:y1, x0:x1] = np.clip(np.rint(healed), 0, 255).astype(np.uint8)
        nx = _write_image(doc, page, xref, arr, nc, quality)
        _pix_put(doc, nx, arr, nc)
        report.append(("healed", xref, n))
    return report


def _needs_redaction(page, rect):
    """영역에 글자가 있거나 영역 안에 다 들어가는 도형이 있을 때만 PDF 내용을 고친다. 그림만 있으면 건너뛴다(빠르다)."""
    x0, y0, x1, y1 = fitz.Rect(rect)
    try:
        log = page.get_bboxlog()
    except Exception:
        return True
    for kind, bb in log:
        a0, b0, a1, b1 = bb
        if a0 > x1 or a1 < x0 or b0 > y1 or b1 < y0:
            continue
        if "text" in kind:
            return True
        if "path" in kind and a0 >= x0 - 0.5 and a1 <= x1 + 0.5 and b0 >= y0 - 0.5 and b1 <= y1 + 0.5:
            return True
    return False


def _redact(page, rect):
    if _needs_redaction(page, rect):
        page.add_redact_annot(rect, fill=False)
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                              graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                              text=fitz.PDF_REDACT_TEXT_REMOVE)


def erase(page, rect):
    """흔적 없이 지우기: 이미지 속 글자 복원 + 영역 안 글자 제거 + 영역 안에 완전히 들어간 작은 도형 제거.
    영역 밖으로 이어지는 배경 도형(색 띠, 표 배경 등)은 남는다."""
    rect = fitz.Rect(rect) & page.rect
    rep = erase_raster(page, rect)
    _redact(page, rect)
    return rep


def erase_mark(page, rect, tmpl):
    """찾은 표시를 모양 그대로 지운다. 같은 상자 안의 이웃 글자·선은 남긴다."""
    rect = fitz.Rect(rect)
    rep = erase_raster(page, rect, shape=tmpl["ink"])
    ys, xs = np.nonzero(tmpl["ink"])
    if len(ys):
        sh, sw = tmpl["ink"].shape
        tight = fitz.Rect(rect.x0 + xs.min() / sw * rect.width, rect.y0 + ys.min() / sh * rect.height,
                          rect.x0 + (xs.max() + 1) / sw * rect.width, rect.y0 + (ys.max() + 1) / sh * rect.height)
        _redact(page, tight & page.rect)
    return rep



# ---------------------------------------------------------------- 텍스트 줄 읽기
def _glyph_drawings(page, drawings, bbox):
    out = []
    for d in drawings:
        r = fitz.Rect(d["rect"])
        if d.get("fill") and r.intersects(bbox) and r.width < bbox.width + 6 and r.height < bbox.height * 2 + 2:
            out.append(d)
    return out


def _editable_lines(lines):
    """혼합 서식 줄은 같은 서식 구간별로 선택해 나머지 구간을 보존한다."""
    for line in lines:
        group, key = [], None
        for span in line["spans"]:
            current = (span["font"], span["size"], span["color"], span.get("flags"), round(span["origin"][1], 2))
            if group and current != key:
                box = fitz.Rect(group[0]["bbox"])
                for s in group[1:]:
                    box |= fitz.Rect(s["bbox"])
                yield {**line, "spans": group, "bbox": tuple(box)}
                group = []
            group.append(span)
            key = current
        if group:
            box = fitz.Rect(group[0]["bbox"])
            for s in group[1:]:
                box |= fitz.Rect(s["bbox"])
            yield {**line, "spans": group, "bbox": tuple(box)}


def page_lines(page):
    """페이지의 텍스트 줄. PowerPoint식 PDF처럼 '보이는 글자는 도형, 텍스트는 투명 층'인 경우도 한 줄로 묶는다."""
    drawings = page.get_drawings()
    trace = page.get_texttrace()
    lines = []
    raw = page.get_text("rawdict", flags=fitz.TEXT_PRESERVE_WHITESPACE)
    for b in raw["blocks"]:
        if b.get("type") != 0:
            continue
        for l in _editable_lines(b["lines"]):
            chars = [(c, s) for s in l["spans"] for c in s["chars"]]
            if not chars or not "".join(c["c"] for c, _ in chars).strip():
                continue
            chars.sort(key=lambda cs: cs[0]["bbox"][0]) if l["dir"][0] > 0.9 else None
            txt, prev = "", None
            for c, s in chars:
                if prev is not None:
                    gap = c["bbox"][0] - prev["bbox"][2]
                    if gap > 0.22 * s["size"] and c["c"] != " " and not txt.endswith(" "):
                        txt += " "
                txt += c["c"]; prev = c
            bbox = fitz.Rect(l["bbox"])
            s0 = max(l["spans"], key=lambda s: len(s["chars"]))
            invisible = True
            for t in trace:
                if fitz.Rect(t["bbox"]).intersects(bbox):
                    if t.get("opacity", 1) > 0 and t.get("type") != 3:
                        invisible = False
            glyphs = _glyph_drawings(page, drawings, bbox) if invisible else []
            area = fitz.Rect(bbox)
            for g in glyphs:
                area |= g["rect"]
            lines.append(dict(text=re.sub(r"\s+", " ", txt).strip(), bbox=tuple(area), text_bbox=tuple(bbox),
                              size=s0["size"], font=s0["font"], color=s0["color"], origin=tuple(l["spans"][0]["origin"]),
                              vector=bool(glyphs), invisible=invisible,
                              glyph_fill=Counter(tuple(g["fill"]) for g in glyphs).most_common(1)[0][0] if glyphs else None,
                              horizontal=abs(l["dir"][0]) > 0.9))
    return lines


def find_line(page, bbox):
    """클라이언트가 보낸 영역과 가장 많이 겹치는 줄."""
    target = fitz.Rect(bbox); best, score = None, 0
    for ln in page_lines(page):
        r = fitz.Rect(ln["bbox"]); inter = (r & target)
        if inter.is_empty:
            continue
        s = inter.get_area() / max((r | target).get_area(), 1e-6)
        if s > score:
            best, score = ln, s
    return best


# ---------------------------------------------------------------- 글꼴·크기·색 맞추기
def _render_gray(page, rect, dpi=300):
    pix = page.get_pixmap(dpi=dpi, clip=rect, colorspace=fitz.csGRAY, alpha=False)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w).astype(np.float64)


def _ink_stats(g):
    if g.size == 0:
        return None
    border = np.concatenate([g[0], g[-1], g[:, 0], g[:, -1]])
    bg = np.median(border)
    ink = np.abs(g - bg) > 60
    if ink.sum() < 5:
        return None
    ys, xs = np.nonzero(ink)
    h = ys.max() - ys.min() + 1
    w = xs.max() - xs.min() + 1
    return dict(h=h, w=w, weight=ink.sum() / (w * h), ink=ink, bg=bg)


# ---------------------------------------------------------------- 글꼴 시험 렌더 (글꼴마다 한 번만 준비)
_FONT_LOCK = threading.RLock()
_SCRATCH = {}                      # 글꼴 파일 -> 시험용 문서. 글꼴 넣기와 글자 폭 표 계산을 한 번만 한다
_FONTS = {}
_BOXES = OrderedDict()


def _fitz_font(ff):
    f = _FONTS.get(ff)
    if f is None:
        f = _FONTS[ff] = fitz.Font(fontfile=ff)
    return f


def _sample_gray(fontfile, text, size, width, height, origin, dpi=300):
    """fontfile로 text를 시험 페이지에 그려 회색조 배열과 페이지 영역을 돌려준다."""
    with _FONT_LOCK:
        d = _SCRATCH.get(fontfile)
        if d is None:
            d = fitz.open()
            d.new_page(width=100, height=100).insert_font(fontname="C", fontfile=fontfile)
            _SCRATCH[fontfile] = d
        tp = d[0]
        tp.set_mediabox(fitz.Rect(0, 0, width, height))
        d.xref_set_key(tp.xref, "Contents", "[]")
        tp.insert_text(origin, text, fontname="C", fontsize=size, color=(0, 0, 0))
        return _render_gray(tp, tp.rect, dpi), tp.rect


def _sample_box(fontfile, text, size, dpi=300):
    """기준선 원점 (20, 2.5×크기)에 그렸을 때 글자 잉크 영역(pt)과 그 원점."""
    key = (fontfile, text, round(float(size), 3), dpi)
    hit = _BOXES.get(key)
    if hit is None:
        o = fitz.Point(20, size * 2.5)
        g, pr = _sample_gray(fontfile, text, size, max(size * len(text) * 1.3 + 40, 100), size * 4, o, dpi)
        hit = _BOXES[key] = (_ink_box(g, dpi, pr), o)
        if len(_BOXES) > 256:
            _BOXES.popitem(last=False)
    return hit


def warm_fonts():
    """자주 쓰는 글꼴을 미리 준비한다 (프로그램을 켠 뒤 뒤에서 한 번)."""
    names = list(dict.fromkeys(OCR_FONTS + DEFAULT_FAMILY))
    for ff in [f for f in (_font(x) for x in names) if f]:
        try:
            _sample_gray(ff, "가힣", 12, 100, 48, (5, 30), dpi=72)
            _fitz_font(ff)
        except Exception:
            continue


def _name_key(name):
    key = re.sub(r"[^a-z0-9]", "", re.sub(r"^[A-Z]{6}\+", "", name or "").lower())
    return re.sub(r"regular$", "", key)


def available_fonts():
    """UI에는 파일 경로 대신 허용된 파일명만 노출한다."""
    names = dict.fromkeys(f for _, files in FONT_FAMILIES for f in files)
    return [dict(id=n, name=_fitz_font(_font(n)).name) for n in names if _font(n)]


def style_font(style):
    if style.get("fontbuffer"):
        return fitz.Font(fontbuffer=style["fontbuffer"])
    return _fitz_font(style["fontfile"])


def _supports(font, text):
    return all(ch in "\n\r\t" or font.has_glyph(ord(ch), fallback=False) for ch in set(text))


def _original_font(page, line):
    wanted = _name_key(line["font"])
    # 문서에 포함된 글꼴을 먼저 사용한다. 부분 포함 글꼴은 새 글자 지원 여부를 별도 검사한다.
    for entry in page.get_fonts(full=True):
        if _name_key(entry[3]) != wanted:
            continue
        try:
            data = page.parent.extract_font(entry[0])[3]
            font = fitz.Font(fontbuffer=data) if data else fitz.Font(fontname=entry[3])
            if _supports(font, line["text"]):
                return dict(fontfile=None, fontbuffer=font.buffer, font_name=line["font"], fallback=False)
        except (ValueError, RuntimeError):
            pass
    for ff in font_candidates(line["font"]):
        font = _fitz_font(ff)
        if _name_key(font.name) == wanted and _supports(font, line["text"]):
            return dict(fontfile=ff, font_name=font.name, fallback=False)
    return None


def change_style(style, text, font_id=None, size=None):
    """선택한 서식을 복사하고 글리프·크기를 검사한다. 원본 스타일 캐시는 수정하지 않는다."""
    out = dict(style)
    if font_id and font_id != "original":
        choices = {x["id"] for x in available_fonts()}
        if font_id not in choices:
            raise ValueError("사용할 수 없는 글꼴입니다. 목록에서 다시 선택해 주세요.")
        out.pop("fontbuffer", None)
        out.update(fontfile=_font(font_id), font_name=_fitz_font(_font(font_id)).name, fallback=False,
                   hscale=1.0, track=0.0)
    if size is not None:
        size = float(size)
        if not math.isfinite(size) or not 1 <= size <= 300:
            raise ValueError("글자 크기는 1~300pt 사이로 입력해 주세요.")
        out["size"] = size
    if text and not _supports(style_font(out), text):
        raise ValueError("이 글꼴에 새 글자가 포함되어 있지 않습니다. 맑은 고딕 등 다른 글꼴을 선택해 주세요.")
    return out


def detect_style(page, line):
    if not line.get("vector") and not line.get("invisible"):
        c = line["color"]
        style = _original_font(page, line)
        if style is None:
            candidates = font_candidates(line["font"])
            ff = next((f for f in candidates if _supports(_fitz_font(f), line["text"])), None)
            if ff is None:
                raise ValueError("이 글자를 표시할 글꼴이 없습니다.")
            style = dict(fontfile=ff, font_name=_fitz_font(ff).name, fallback=True)
        style.update(size=float(line["size"]), color=((c >> 16 & 255) / 255, (c >> 8 & 255) / 255, (c & 255) / 255))
        return style
    return _detect_visual_style(page, line)


def _detect_visual_style(page, line):
    """원래 줄과 가장 비슷한 글꼴 파일·크기·색을 고른다 (실제로 그려 보고 비교)."""
    rect = fitz.Rect(line["bbox"]) + (-1.5, -1.5, 1.5, 1.5)
    g = _render_gray(page, rect)
    ref = _ink_stats(g)
    # 색
    if line.get("glyph_fill"):
        color = tuple(line["glyph_fill"])
    elif not line.get("invisible"):
        c = line["color"]; color = ((c >> 16 & 255) / 255, (c >> 8 & 255) / 255, (c & 255) / 255)
    else:
        pix = page.get_pixmap(dpi=300, clip=rect, alpha=False)
        a = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, pix.n)[..., :3]
        color = tuple(np.median(a[ref["ink"]], 0) / 255) if ref else (0, 0, 0)
    size = line["size"]
    cands = font_candidates(line["font"])
    best = (cands[len(cands) // 2] if cands else None, size)
    if ref and cands and line["text"]:
        errs = []
        for ff in cands:
            g, _ = _sample_gray(ff, line["text"], size, max(rect.width * 3, 200), size * 4, (size, size * 2))
            st = _ink_stats(g)
            if not st:
                continue
            scale = float(np.clip(ref["h"] / st["h"], 0.8, 1.25))
            errs.append((abs(st["weight"] - ref["weight"]) / max(ref["weight"], 1e-3), ff, size * scale))
        if errs:
            _, ff, sz = min(errs)
            best = (ff, round(sz * 2) / 2)
    return dict(fontfile=best[0], size=best[1], color=color)


def _auto_align(page, line):
    r = fitz.Rect(line["bbox"]); W = page.rect.width
    if r.x0 > W * 0.8:
        return "right"
    if abs((r.x0 + r.x1) / 2 - W / 2) < 6 and r.width < W * 0.8:
        return "center"
    return "left"


def _edit_limits(page, line, origin):
    """표 테두리와 인접 줄을 넘지 않는 편집 공간. 표 인식 실패 시 원래 줄 폭으로 제한한다."""
    r = fitz.Rect(line["bbox"])
    area = fitz.Rect(origin[0], page.rect.y0, min(r.x1, page.rect.x1), page.rect.y1)
    vertical, horizontal = [], []
    for drawing in page.get_drawings():
        # 배경 채움 사각형은 표 테두리로 판단하지 않는다.
        if not drawing.get("color"):
            continue
        for item in drawing["items"]:
            pairs = []
            if item[0] == "l":
                pairs = [(item[1], item[2])]
            elif item[0] == "re":
                box = fitz.Rect(item[1])
                pairs = [(box.tl, box.tr), (box.tr, box.br), (box.br, box.bl), (box.bl, box.tl)]
            for a, b in pairs:
                if abs(a.x - b.x) < 0.5 and min(a.y, b.y) <= r.y0 + 1 and max(a.y, b.y) >= r.y1 - 1:
                    vertical.append(a.x)
                if abs(a.y - b.y) < 0.5 and min(a.x, b.x) <= r.x0 + 1 and max(a.x, b.x) >= r.x1 - 1:
                    horizontal.append(a.y)
    left = max((x for x in vertical if x <= r.x0), default=None)
    right = min((x for x in vertical if x >= r.x1), default=None)
    top = max((y for y in horizontal if y <= r.y0), default=None)
    bottom = min((y for y in horizontal if y >= r.y1), default=None)
    if None not in (left, right, top, bottom):
        area.x1 = min(right - 1, page.rect.x1)
        area.y0 = max(top + 1, area.y0)
        area.y1 = min(bottom - 1, area.y1)
    # 줄바꿈이나 큰 글꼴이 다음 줄을 덮지 않게 한다.
    for block in page.get_text("dict")["blocks"]:
        for other in block.get("lines", []):
            bb = fitz.Rect(other["bbox"])
            if bb.x1 <= area.x0 or bb.x0 >= area.x1:
                continue
            if bb.y0 >= r.y1 - 0.1:
                area.y1 = min(area.y1, bb.y0)
            elif bb.y1 <= r.y0 + 0.1:
                area.y0 = max(area.y0, bb.y1)
    return area


def _insert_style_font(page, style):
    font = style_font(style)
    data = font.buffer
    alias = "Edit" + hashlib.sha256(data).hexdigest()[:16]
    page.insert_font(fontname=alias, fontbuffer=data)
    return font, alias


def _draw_edited_text(page, style, text, bounds, oy, size, align, hscale=1.0, track=0.0):
    # 기존 부분 포함 글꼴과 이름이 같으면 insert_font가 낡은 글리프 표를 재사용할 수 있다.
    # 독립 PDF 리소스로 넣어 해당 문서의 글꼴 캐시/부분 포함 매핑과 분리한다.
    with fitz.open() as overlay:
        target = overlay.new_page(width=page.rect.width, height=page.rect.height)
        font, alias = _insert_style_font(target, style)
        _place_text(target, font, alias, text, bounds.x0, bounds.x1, oy, size,
                    style["color"], hscale, align, False, track)
        page.show_pdf_page(page.rect, overlay, 0)


def _layout_size(font, text, size, origin, bounds, hscale, track, fit):
    rows = text.split("\n")
    width = max((_run_width(font, t, size, hscale, track) for t in rows), default=0)
    asc, desc = max(font.ascender, 0.1), max(-font.descender, 0.1)
    ratios = [1.0, bounds.width / max(width, 1e-6),
              (origin[1] - bounds.y0) / (asc * size),
              (bounds.y1 - origin[1]) / ((desc + (len(rows) - 1) * 1.35) * size)]
    factor = min(ratios)
    if factor < 0.9999:
        if not fit:
            raise ValueError("글자가 편집 영역을 넘습니다. 영역 안에 맞추기를 켜거나 크기·내용을 줄여 주세요.")
        if factor <= 0 or size * factor < min(4, size):
            raise ValueError("영역 안에 넣으면 글자가 너무 작아집니다. 내용을 줄이거나 줄 수를 줄여 주세요.")
    factor = min(1.0, max(0, factor))
    return size * factor, track * factor


def edit_line(page, line, new_text, align="auto", style=None, fit=True):
    """줄 전체를 새 글자로 바꾼다. 빈 문자열이면 줄 삭제. 뒤쪽 글자까지 줄 단위로 다시 놓아 빈칸이 생기지 않는다."""
    text = (new_text or "").rstrip()
    style = change_style(style or detect_style(page, line), text)
    if align == "auto":
        align = "left"  # 기존 기준선 위치를 유지한다. 페이지 중앙 기준 재정렬 금지.
    r = fitz.Rect(line["bbox"])
    origin = line["origin"]
    bounds = _edit_limits(page, line, origin)
    font = style_font(style)
    hscale = style.get("hscale", 1.0)
    size, track = _layout_size(font, text, style["size"], origin, bounds, hscale, 0.0, fit) if text else (style["size"], 0)
    # 보이는 PDF 글자 수정은 배경 이미지·표 선을 건드리지 않는다.
    if not line.get("vector") and not line.get("invisible"):
        page.add_redact_annot(r, fill=False)
        page.apply_redactions(images=0, graphics=0, text=0)
    else:
        erase(page, r + (-1, -1, 1, 1))
    if not text:
        return style
    _draw_edited_text(page, style, text, bounds, origin[1], size, align, hscale)
    style["applied_size"] = size
    return style


def renumber(doc, sample_page, sample_bbox, start, first, last):
    """표본 쪽번호와 같은 위치의 번호를 first~last 페이지에 start부터 다시 매긴다. 앞뒤 기호('- 4 -' 등)는 유지."""
    sample = find_line(doc[sample_page], sample_bbox)
    if not sample or not re.search(r"\d", sample["text"]):
        raise ValueError("쪽번호로 쓸 숫자 줄을 찾지 못했습니다.")
    pattern = re.sub(r"\d+", "{n}", sample["text"], count=1)
    style = detect_style(doc[sample_page], sample)
    align = _auto_align(doc[sample_page], sample)
    sb = fitz.Rect(sample["bbox"]); changed = 0
    for i in range(first, last + 1):
        pg = doc[i]; n = start + (i - first)
        hit = None
        for ln in page_lines(pg):
            r = fitz.Rect(ln["bbox"])
            if re.search(r"\d", ln["text"]) and abs((r.y0 + r.y1) / 2 - (sb.y0 + sb.y1) / 2) < 12 and \
               (r & (sb + (-40, -6, 40, 6))).get_area() > 0:
                hit = ln; break
        new = pattern.format(n=n)
        if not hit or hit["text"] == new:
            continue                                  # 번호가 없는 페이지(표지·간지)는 건드리지 않는다
        edit_line(pg, hit, new, align=align, style=style)
        changed += 1
    return changed


# ---------------------------------------------------------------- 같은 표시 찾기
def make_template(page, rect, dpi=144):
    g = _render_gray(page, rect, dpi)
    border = np.concatenate([g[0], g[-1], g[:, 0], g[:, -1]])
    ink = np.abs(g - np.median(border)) > 25
    ink = _dilate(ink, 1) & (np.abs(g - np.median(border)) > 12)   # 흐린 가장자리까지 모양에 포함
    # 상자를 가로·세로로 거의 끝까지 가로지르는 곧은 선(격자선·표 선·카드 테두리)은 표시가 아니다.
    # 선과 맞닿은 아이콘까지 빼지 않도록 '선인 줄/칸'만 지운다.
    def _longest(v):
        best = run = 0
        for t in v:
            run = run + 1 if t else 0
            best = max(best, run)
        return best
    H0, W0 = ink.shape
    rows = np.array([_longest(r) >= 0.85 * W0 for r in ink])            # 끊김 없이 거의 끝까지 이어진 가로선
    cols = np.array([_longest(c) >= 0.85 * H0 for c in ink.T])          # 세로선
    touch = np.zeros_like(ink)
    for y in np.nonzero(rows)[0]:
        touch[max(y - 1, 0):y + 2, :] = True
    for x in np.nonzero(cols)[0]:
        touch[:, max(x - 1, 0):x + 2] = True
    touch &= ink
    if (ink & ~touch).sum() >= 20:
        ink = ink & ~touch
        ys, xs = np.nonzero(ink)                       # 표시 둘레로 템플릿을 좁힌다
        y0, y1 = max(ys.min() - 4, 0), min(ys.max() + 5, g.shape[0])
        x0, x1 = max(xs.min() - 4, 0), min(xs.max() + 5, g.shape[1])
        k = 72.0 / dpi
        rect = fitz.Rect(rect.x0 + x0 * k, rect.y0 + y0 * k, rect.x0 + x1 * k, rect.y0 + y1 * k)
        g, ink = g[y0:y1, x0:x1], ink[y0:y1, x0:x1]
    m = _dilate(ink, 2).astype(np.float64)
    return dict(img=g, mask=m, ink=ink, dpi=dpi, w=rect.width, h=rect.height)


def _fast_len(n):
    """n 이상이면서 소인수가 2·3·5뿐인 가장 작은 수 (FFT가 빠른 크기)."""
    m = max(int(n), 1)
    while True:
        k = m
        for p in (2, 3, 5):
            while k % p == 0:
                k //= p
        if k == 1:
            return m
        m += 1


def _shrink(a, f):
    """a를 f배(f<=1 부근)로 줄인다. 줄이기 전에 흐리게 해 계단 현상을 막는다."""
    h2, w2 = max(int(round(a.shape[0] * f)), 1), max(int(round(a.shape[1] * f)), 1)
    r = int(round(0.5 / f - 0.5)) if f < 1 else 0
    if r > 0:
        a = _box_blur(a[..., None].astype(np.float64), r)[..., 0].astype(np.float64)
    yi = np.clip((np.arange(h2) + 0.5) / f - 0.5, 0, a.shape[0] - 1)
    xi = np.clip((np.arange(w2) + 0.5) / f - 0.5, 0, a.shape[1] - 1)
    y0 = np.floor(yi).astype(int); x0 = np.floor(xi).astype(int)
    y1 = np.minimum(y0 + 1, a.shape[0] - 1); x1 = np.minimum(x0 + 1, a.shape[1] - 1)
    fy = (yi - y0)[:, None]; fx = (xi - x0)[None, :]
    top = a[y0][:, x0] * (1 - fx) + a[y0][:, x1] * fx
    bot = a[y1][:, x0] * (1 - fx) + a[y1][:, x1] * fx
    return top * (1 - fy) + bot * fy


def _ncc(g, t, m, cache=None, key=None):
    """가림막 상관 점수 지도 (g 안에서 t를 놓을 수 있는 모든 자리). 배경이 평평한 곳은 0."""
    H, W = g.shape; h, w = t.shape
    if H < h or W < w:
        return None
    n = m.sum()
    if n < 10:
        return None
    tm = t * m; St = tm.sum(); St2 = (t * t * m).sum(); tvar = St2 - St * St / n
    sh = (_fast_len(H), _fast_len(W))
    ks = None if cache is None else cache.get((key, sh))
    if ks is None:
        ks = (np.fft.rfft2(m[::-1, ::-1], s=sh), np.fft.rfft2(tm[::-1, ::-1], s=sh))
        if cache is not None:
            cache[(key, sh)] = ks
    Km, Kt = ks
    F = np.fft.rfft2(g, s=sh); F2 = np.fft.rfft2(g * g, s=sh)
    A = np.fft.irfft2(F * Km, s=sh)[h - 1:H, w - 1:W]
    B = np.fft.irfft2(F2 * Km, s=sh)[h - 1:H, w - 1:W]
    Ct = np.fft.irfft2(F * Kt, s=sh)[h - 1:H, w - 1:W]
    num = Ct - A * St / n
    gvar = np.maximum(B - A * A / n, 0)
    score = np.abs(num) / (np.sqrt(gvar * tvar) + 1e-6)
    score[gvar / n < 20] = 0                                    # 거의 평평한 곳 제외
    return score


def _peaks(score, k, thr, hy, hx):
    out = []
    score = score.copy()
    for _ in range(k):
        y, x = np.unravel_index(score.argmax(), score.shape)
        v = float(score[y, x])
        if v < thr:
            break
        out.append((int(y), int(x), v))
        score[max(y - hy, 0):y + hy + 1, max(x - hx, 0):x + hx + 1] = 0
    return out


def find_marks(page, tmpl, region=None, scales=(1.0, 0.9, 0.8, 0.7, 0.6), min_score=0.5, top=3):
    """가림막 상관(masked NCC)으로 같은 표시를 찾는다. 배경 격자·색은 무시하고 표시 모양만 비교.
    색이 반전된 표시(흰 바탕 검은 글자 ↔ 남색 바탕 흰 글자)도 찾는다.
    빠르게: 그린 그림을 절반으로 줄여 후보를 고른 뒤, 후보 둘레만 원래 해상도로 점수를 낸다(점수는 예전과 같다)."""
    region = fitz.Rect(region or page.rect) & page.rect
    t, m = tmpl["img"], tmpl["mask"]
    if m.sum() < 10 or region.is_empty:
        return []
    cache = tmpl.setdefault("_fft", {})
    dpi0 = tmpl["dpi"]
    imgs = {}
    def img(dpi):                                          # 배율마다 한 번만 그린다
        if dpi not in imgs:
            imgs[dpi] = _render_gray(page, region, dpi)
        return imgs[dpi]
    g0 = img(dpi0)
    c = 2 if min(t.shape) * min(scales) >= 16 and min(g0.shape) >= 32 else 1
    if c == 2:
        H2, W2 = g0.shape[0] // 2, g0.shape[1] // 2
        gc = g0[:H2 * 2, :W2 * 2].reshape(H2, 2, W2, 2).mean((1, 3))
    else:
        gc = g0
    kc = 72.0 / dpi0 * c
    found = []
    for s in scales:
        f = s / c                                             # 대략 찾기용 템플릿 배율
        tk = ("t", round(f, 4))
        if tk not in cache:
            cache[tk] = (_shrink(t, f), np.clip(_shrink(m, f), 0, 1))
        tc, mc = cache[tk]
        score = _ncc(gc, tc, mc, cache, tk)
        if score is None:
            continue
        peaks = _peaks(score, top + 2, max(min_score - 0.25, 0.2), max(tc.shape[0] // 2, 1), max(tc.shape[1] // 2, 1))
        if not peaks:
            continue
        dpi = int(round(dpi0 / s)); k = 72.0 / dpi
        G = img(dpi)
        h, w = t.shape; mg = int(np.ceil(3 * kc / k)) + 2
        for y, x, _ in peaks:
            Y, X = int(round(y * kc / k)), int(round(x * kc / k))
            y0, x0 = max(Y - mg, 0), max(X - mg, 0)
            win = G[y0:min(Y + h + mg, G.shape[0]), x0:min(X + w + mg, G.shape[1])]
            sc = _ncc(win, t, m)
            if sc is None:
                continue
            yy, xx = np.unravel_index(sc.argmax(), sc.shape)
            v = float(sc[yy, xx])
            if v >= min_score:
                found.append((fitz.Rect(region.x0 + (x0 + xx) * k, region.y0 + (y0 + yy) * k,
                                        region.x0 + (x0 + xx + w) * k, region.y0 + (y0 + yy + h) * k), v))
        if top == 1 and found and max(v for _, v in found) >= 0.9:
            break                                              # 충분히 닮은 곳을 찾았으면 다른 크기는 건너뛴다
    # 겹치는 후보 정리
    found.sort(key=lambda z: -z[1]); keep = []
    for r, v in found:
        if all((r & k2).get_area() < 0.3 * r.get_area() for k2, _ in keep):
            keep.append((r, v))
    return keep[:top]


# ---------------------------------------------------------------- 저장
def save_pdf(doc, path, password=None):
    tmp = fitz.open("pdf", doc.tobytes())
    _finalize_images(tmp)
    tmp.subset_fonts()
    kw = dict(garbage=3, deflate=True)
    if password:
        perm = int(fitz.PDF_PERM_ACCESSIBILITY | fitz.PDF_PERM_PRINT | fitz.PDF_PERM_COPY | fitz.PDF_PERM_ANNOTATE)
        kw.update(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw=password, user_pw=password, permissions=perm)
    tmp.save(path, **kw)


# ================================================================ 2단계 기능
# ---------------------------------------------------------------- 그림 속 글자(OCR) 줄
OCR_FONTS = ["malgunsl.ttf", "malgun.ttf", "malgunbd.ttf", "H2GTRM.TTF", "H2GTRE.TTF",
             "NanumGothic.ttf", "NanumGothicBold.ttf", "NanumSquareR.ttf", "NanumSquareB.ttf"]


def ocr_to_lines(page, ocr_lines, existing=None):
    """OCR 결과를 글자 도구의 줄 형식으로 바꾼다. 이미 PDF 글자로 잡힌 줄과 겹치면 뺀다."""
    existing = existing if existing is not None else page_lines(page)
    taken = [fitz.Rect(l["bbox"]) for l in existing]
    out = []
    for ol in ocr_lines:
        r = fitz.Rect(ol["bbox"])
        if any((r & t).get_area() > 0.3 * min(r.get_area(), t.get_area()) for t in taken):
            continue
        h = r.height
        out.append(dict(text=ol["text"], bbox=tuple(r), text_bbox=tuple(r), size=round(h * 0.95 * 2) / 2,
                        font="", color=0, origin=(r.x0, r.y1), vector=False, invisible=True,
                        glyph_fill=None, horizontal=True, ocr=True))
    return out


def _ink_box(g, dpi, rect):
    """회색조 렌더 g에서 글자 잉크의 영역을 PDF 좌표로."""
    st = _ink_stats(g)
    if not st:
        return None
    ys, xs = np.nonzero(st["ink"]); k = 72.0 / dpi
    return fitz.Rect(rect.x0 + xs.min() * k, rect.y0 + ys.min() * k, rect.x0 + (xs.max() + 1) * k, rect.y0 + (ys.max() + 1) * k)


def _glyph_offsets(fontfile, text, size, dpi=300):
    """글꼴로 text를 그렸을 때 기준선 원점에서 잉크 왼쪽·위쪽까지의 거리."""
    box, o = _sample_box(fontfile, text, size, dpi)
    if not box:
        return 0.0, -size * 0.75, size * 0.75
    return box.x0 - o.x, box.y0 - o.y, box.height


def detect_style_ocr(page, line):
    """그림 속 글자: 원래 잉크를 기준으로 글꼴 굵기·크기·색·위치를 맞춘다."""
    rect = fitz.Rect(line["bbox"]) + (-2, -2, 2, 2)
    g = _render_gray(page, rect)
    ref = _ink_stats(g)
    pix = page.get_pixmap(dpi=300, clip=rect, alpha=False)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, pix.n)[..., :3]
    if ref:                                                   # 번진 가장자리를 빼고 글자 한가운데 색을 쓴다
        px = a[ref["ink"]].astype(float); dist = np.abs(px.mean(1) - ref["bg"])
        core = px[dist >= np.percentile(dist, 60)]
        color = tuple(np.median(core, 0) / 255)
    else:
        color = (0, 0, 0)
    cands = [f for f in (_font(x) for x in OCR_FONTS) if f] or [f for f in (_font(x) for x in DEFAULT_FAMILY) if f]
    size0 = line["size"]; best = None
    if ref:
        for ff in cands:
            g, _ = _sample_gray(ff, line["text"], size0, max(rect.width * 3, 200), size0 * 4, (size0, size0 * 2.5))
            st = _ink_stats(g)
            if not st:
                continue
            sz = size0 * float(np.clip(ref["h"] / st["h"], 0.5, 2.0))
            wr = ref["w"] / (st["w"] * sz / size0)                # 너비 비율이 1에 가까운 글꼴이 비슷한 글꼴
            err = abs(st["weight"] - ref["weight"]) / max(ref["weight"], 1e-3) + abs(1 - wr) * 0.8
            if best is None or err < best[0]:
                best = (err, ff, sz, wr)
    ff, sz = (best[1], round(best[2] * 2) / 2) if best else (cands[1 if len(cands) > 1 else 0], size0)
    # 글자 크기는 그대로 두고 자간으로 원래 줄 너비에 맞춘다. 자간만으로 모자라면 장평을 조금 줄인다.
    hscale, track = 1.0, 0.0
    if best:
        font = _fitz_font(ff)
        n = max(sum(1 for ch in line["text"][:-1] if font.text_length(ch, sz) >= 0.7 * sz) +
                0.25 * sum(1 for ch in line["text"][:-1] if font.text_length(ch, sz) < 0.7 * sz), 1)
        want = ref["w"] * 72.0 / 300                                  # 원래 잉크 너비(pt)
        have = _ink_width_pt(ff, line["text"], sz)
        track = (want - have) / n
        if track < -0.12 * sz:
            hscale = float(np.clip((want + 0.12 * sz * n) / have, 0.75, 1.0)); track = -0.12 * sz
        track = float(np.clip(track, -0.12 * sz, 0.2 * sz))
    ink = _ink_box(g, 300, rect)
    dx, dy, _ = _glyph_offsets(ff, line["text"], sz)
    origin = (ink.x0 - dx * hscale, ink.y0 - dy) if ink else line["origin"]
    return dict(fontfile=ff, size=sz, color=color, origin=origin, hscale=hscale, track=track)


def _ink_width_pt(fontfile, text, size, dpi=300):
    box, _ = _sample_box(fontfile, text, size, dpi)
    return box.width if box else _fitz_font(fontfile).text_length(text, size)


def _adv(font, ch, sz, hs, track):
    """한 글자의 전진 폭. 자간은 한글처럼 넓은 글자에만 온전히, 점·괄호 같은 좁은 글자에는 조금만 준다."""
    w = font.text_length(ch, sz)
    return w * hs + (track if w >= 0.7 * sz else track * 0.25)


def _run_width(font, t, sz, hs, track):
    if not t:
        return 0.0
    return sum(_adv(font, ch, sz, hs, track) for ch in t[:-1]) + font.text_length(t[-1], sz) * hs


def _place_text(page, font, alias, text, x0, x1, oy, size, color, hscale, align, fit, track=0.0):
    """여러 줄 글자를 놓는다. 자간(track)이 있으면 한 글자씩 놓는다.
    fit이면 원래 줄 너비(x0~x1)를 넘지 않게 자간→장평→크기 순으로 줄인다."""
    width = x1 - x0
    for k, t in enumerate(text.split("\n")):
        hs, sz, tr = hscale, size, track
        w = _run_width(font, t, sz, hs, tr)
        if fit and w > width * 1.01 and w > 0:
            # 자간은 원래대로 두고(좁히면 글자가 겹친다) 장평을 조금 줄인 뒤, 그래도 넘치면 크기를 줄인다
            base = _run_width(font, t, sz, 1.0, 0.0); extra = w - base * hs
            hs = max((width - extra) / max(base, 1e-6), hscale * 0.88); w = _run_width(font, t, sz, hs, tr)
            if w > width * 1.01:
                f = width / w; sz *= f; tr *= f; w = _run_width(font, t, sz, hs, tr)
        x = x0 if align in ("left", "auto") else (x1 - w if align == "right" else (x0 + x1) / 2 - w / 2)
        y = oy + k * size * 1.35
        if abs(tr) < 0.01:
            p = fitz.Point(x, y)
            page.insert_text(p, t, fontname=alias, fontsize=sz, color=color,
                             morph=(p, fitz.Matrix(hs, 1)) if abs(hs - 1) > 1e-6 else None)
            continue
        for ch in t:                                          # 자간을 맞추려고 한 글자씩 놓는다
            p = fitz.Point(x, y)
            # 띄어쓰기도 글자로 넣어야 나중에 글자를 읽을 때 단어가 붙지 않는다
            page.insert_text(p, ch, fontname=alias, fontsize=sz, color=color,
                             morph=(p, fitz.Matrix(hs, 1)) if abs(hs - 1) > 1e-6 else None)
            x += _adv(font, ch, sz, hs, tr)


def text_width(style, text):
    font = style_font(style)
    return max(_run_width(font, t, style["size"], style.get("hscale", 1.0), style.get("track", 0.0)) for t in text.split("\n"))


def edit_ocr_line(page, line, new_text, align="left", style=None, fit=True):
    text = (new_text or "").rstrip()
    style = change_style(style or detect_style_ocr(page, line), text)
    r = fitz.Rect(line["bbox"]) + (-1.5, -1.5, 1.5, 1.5)
    ox, oy = style["origin"]
    bounds = _edit_limits(page, line, (ox, oy))
    font = style_font(style)
    size, track = _layout_size(font, text, style["size"], (ox, oy), bounds,
                               style.get("hscale", 1.0), style.get("track", 0.0), fit) if text else (style["size"], 0)
    erase(page, r)
    if not text:
        return style
    _draw_edited_text(page, style, text, bounds, oy, size, align, style.get("hscale", 1.0), track)
    style["applied_size"] = size
    return style


def add_text_layer(page, ocr_lines):
    """검색·복사용 투명 글자 층을 넣는다 (화면에는 보이지 않는다)."""
    ff = _font("malgun.ttf")
    page.insert_font(fontname="Kocr", fontfile=ff)
    font = _fitz_font(ff); n = 0
    for ln in ocr_lines:
        for w, r in ln["words"]:
            size = max(r.height * 0.9, 3)
            tw = font.text_length(w, size) or 1
            m = fitz.Matrix(r.width / tw, 1)                   # 단어 너비에 맞춰 가로로 늘인다
            o = fitz.Point(r.x0, r.y1 - r.height * 0.12)
            page.insert_text(o, w, fontname="Kocr", fontsize=size, render_mode=3, morph=(o, m))
            n += 1
    return n


def page_has_text(page):
    return len(page.get_text("text").strip()) > 20


def image_coverage(page):
    area = page.rect.get_area() or 1
    return sum((fitz.Rect(i["bbox"]) & page.rect).get_area() for i in page.get_image_info()) / area


# ---------------------------------------------------------------- 워터마크
def add_watermark(page, text, size=72, opacity=0.22, angle=35, color=(0.35, 0.35, 0.35), fontfile=None):
    ff = fontfile or _font("malgunbd.ttf") or _font("malgun.ttf")
    font = _fitz_font(ff)
    page.insert_font(fontname="Kwm", fontfile=ff)
    view = page.rect * page.derotation_matrix if page.rotation else page.rect
    c = fitz.Point((view.x0 + view.x1) / 2, (view.y0 + view.y1) / 2)
    lines = text.split("\n")
    total = len(lines) * size * 1.25
    for k, t in enumerate(lines):
        w = font.text_length(t, size)
        p = fitz.Point(c.x - w / 2, c.y - total / 2 + (k + 0.8) * size * 1.25)
        page.insert_text(p, t, fontname="Kwm", fontsize=size, color=color, fill_opacity=opacity,
                         morph=(c, fitz.Matrix(angle - page.rotation)), overlay=True)


# ---------------------------------------------------------------- 주석
def annotate(page, kind, rect=None, point=None, text="", color=None):
    rect = fitz.Rect(rect) if rect is not None else None
    colors = {"highlight": (1, 0.85, 0.1), "underline": (0.1, 0.35, 0.85), "strike": (0.85, 0.1, 0.1),
              "box": (0.85, 0.1, 0.1), "note": (1, 0.8, 0.2)}
    col = color or colors.get(kind, (1, 0.85, 0.1))
    if kind in ("highlight", "underline", "strike"):
        words = [fitz.Rect(w[:4]) for w in page.get_text("words", clip=rect)
                 if (fitz.Rect(w[:4]) & rect).get_area() > 0.5 * fitz.Rect(w[:4]).get_area()]
        if words:
            fn = {"highlight": page.add_highlight_annot, "underline": page.add_underline_annot,
                  "strike": page.add_strikeout_annot}[kind]
            a = fn([w.quad for w in words])
        elif kind == "highlight":                                  # 글자가 그림이면 반투명 칠하기
            a = page.add_rect_annot(rect); a.set_colors(stroke=None, fill=col); a.set_border(width=0); a.set_opacity(0.35)
            a.update(); return 1
        else:
            r = fitz.Rect(rect.x0, rect.y1 - 1.2, rect.x1, rect.y1) if kind == "underline" else \
                fitz.Rect(rect.x0, (rect.y0 + rect.y1) / 2 - 0.6, rect.x1, (rect.y0 + rect.y1) / 2 + 0.6)
            a = page.add_rect_annot(r); a.set_colors(stroke=None, fill=col); a.set_border(width=0); a.update(); return 1
        a.set_colors(stroke=col); a.update(); return len(words)
    if kind == "box":
        a = page.add_rect_annot(rect); a.set_colors(stroke=col); a.set_border(width=1.5); a.update(); return 1
    if kind == "note":
        a = page.add_text_annot(fitz.Point(point), text or "", icon="Comment")
        a.set_colors(stroke=col); a.set_info(title="메모"); a.update(); return 1
    raise ValueError("알 수 없는 주석")


def clear_annots(page):
    n = 0
    for a in list(page.annots() or []):
        page.delete_annot(a); n += 1
    return n


# ---------------------------------------------------------------- 용량 줄이기
def compress(doc, level="normal"):
    """그림을 필요한 해상도로 줄이고 JPEG로 다시 압축한다. 실제로 작아지는 그림만 바꾼다.
    normal: 110dpi·품질 70, strong: 90dpi·품질 55."""
    dpi, q = (110, 70) if level == "normal" else (90, 55)
    before = saved_size(doc)
    use = {}                                             # 그림별 화면에 그려지는 최대 크기(pt)
    for pg in doc:
        for info in pg.get_image_info(xrefs=True):
            x = info["xref"]
            if not x:
                continue
            r = fitz.Rect(info["bbox"]); w, h = use.get(x, (0, 0))
            use[x] = (max(w, r.width), max(h, r.height))
    changed = 0
    for x, (wpt, hpt) in use.items():
        if doc.xref_get_key(x, "SMask")[0] != "null" or doc.xref_get_key(x, "ImageMask")[1] == "true":
            continue                                      # 투명 그림은 JPEG로 바꾸지 않는다
        try:
            old = len(doc.xref_stream_raw(x))
            pix = fitz.Pixmap(doc, x)
            if pix.alpha:
                pix = fitz.Pixmap(pix, 0)
            if pix.n not in (1, 3):
                pix = fitz.Pixmap(fitz.csRGB, pix)
            if wpt > 0 and hpt > 0:
                tw, th = int(wpt / 72 * dpi), int(hpt / 72 * dpi)
                if pix.w > tw * 1.1 and pix.h > th * 1.1:
                    pix = fitz.Pixmap(pix, tw, th, None)
            data = pix.tobytes("jpeg", jpg_quality=q)
            lossless_edit = doc.xref_get_key(x, "InhouseJpeg")[0] != "null"
            if lossless_edit or len(data) < old * 0.9:
                cs = "/DeviceRGB" if pix.n == 3 else "/DeviceGray"
                doc.update_object(x, f"<</Type/XObject/Subtype/Image/Width {pix.w}/Height {pix.h}/ColorSpace {cs}/BitsPerComponent 8>>")
                doc.update_stream(x, data, compress=False)
                doc.xref_set_key(x, "Filter", "/DCTDecode")
                changed += 1
        except Exception:
            continue
    reset_caches(doc)                                    # 바뀐 그림의 화소 기억을 버린다
    after = saved_size(doc)
    return before, after


def saved_size(doc):
    """실제로 저장했을 때의 크기 (쓴 글자만 담는 글꼴 포함)."""
    tmp = fitz.open("pdf", doc.tobytes())
    _finalize_images(tmp)
    tmp.subset_fonts()
    return len(tmp.tobytes(garbage=3, deflate=True))


# ================================================================ 3차: 찾아 바꾸기 · 같은 자리 일괄 수정 · 회전 정리
def unrotate(page):
    """회전 정보가 있는 페이지를 보이는 모습 그대로 회전 0으로 바꾼다. 편집 좌표가 화면 좌표와 같아진다."""
    if page.rotation:
        page.remove_rotation()
        return True
    return False


def _norm(s):
    return re.sub(r"\s+", "", s or "")


def find_text(doc, query, pages):
    """글자 층에서 query가 들어 있는 줄을 찾는다. 띄어쓰기가 달라도 찾는다."""
    q = (query or "").strip(); qn = _norm(q)
    if not qn:
        return []
    out = []
    for i in pages:
        for ln in page_lines(doc[i]):
            if ln["horizontal"] and (q in ln["text"] or qn in _norm(ln["text"])):
                out.append((i, ln))
    return out


def replace_in_text(text, query, repl):
    if query in text:
        return text.replace(query, repl)
    qn = _norm(query)
    idx = [k for k, ch in enumerate(text) if not ch.isspace()]
    tn = "".join(text[k] for k in idx)
    res, prev, pos = [], 0, tn.find(qn)
    while pos != -1 and qn:
        a = idx[pos]; b = idx[pos + len(qn) - 1] + 1
        res.append(text[prev:a]); res.append(repl); prev = b
        pos = tn.find(qn, pos + len(qn))
    res.append(text[prev:])
    return "".join(res)


def same_position_line(page, ref_line, same_text=True):
    """다른 페이지에서 ref_line과 같은 자리(와 같은 글자)의 줄."""
    ref = fitz.Rect(ref_line["bbox"]); cy = (ref.y0 + ref.y1) / 2
    best = None
    for ln in page_lines(page):
        r = fitz.Rect(ln["bbox"])
        if abs((r.y0 + r.y1) / 2 - cy) > max(4, ref.height * 0.6):
            continue
        if (r & (ref + (-30, -4, 30, 4))).is_empty:
            continue
        if same_text and _norm(ln["text"]) != _norm(ref_line["text"]):
            continue
        best = ln; break
    return best


def edit_same_position(doc, src_i, line, new_text, pages, same_text=True, align="auto", fit=True, font_id=None, size=None):
    """같은 자리를 고치되 기본 서식은 각 페이지의 원본을 따른다."""
    n = 0
    for i in pages:
        ln = line if i == src_i else same_position_line(doc[i], line, same_text)
        if ln is None:
            continue
        style = change_style(detect_style(doc[i], ln), new_text, font_id, size)
        edit_line(doc[i], ln, new_text, align=align, style=style, fit=fit); n += 1
    return n
