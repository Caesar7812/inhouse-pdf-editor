"""여러 파일 일괄 처리. 파일마다 고른 작업을 차례로 하고 사본으로 저장한다. 원본 파일은 바꾸지 않는다."""
import base64, datetime, json, os, threading, traceback, uuid
import fitz
import numpy as np
import engine as E
import ocr as OCR

JOBS = {}


def _pages(spec, n, parse):
    s = str(spec or "").replace("마지막", str(n)).replace("끝", str(n))
    return parse(s, n) if s.strip() else list(range(n))


def _unique(path):
    base, ext = os.path.splitext(path); k = 1; p = path
    while os.path.exists(p):
        k += 1; p = f"{base} ({k}){ext}"
    return p


class Job:
    def __init__(self, files, spec):
        self.id = uuid.uuid4().hex[:12]; self.files = list(files); self.spec = spec
        self.done = 0; self.current = ""; self.step = ""; self.results = []
        self.finished = False; self.cancel = False; self.merged = None; self.error = None

    def status(self):
        return dict(id=self.id, total=len(self.files), done=self.done, current=self.current, step=self.step,
                    results=self.results, finished=self.finished, cancelled=self.cancel, merged=self.merged, error=self.error)

    def outputs(self):
        return {r["out"] for r in self.results if r.get("out")} | ({self.merged} if self.merged else set())


def running():
    return any(not j.finished for j in JOBS.values())


def start(files, spec, ctx):
    """ctx: lock(편집 잠금), parse(페이지 범위 해석), log, dict(OCR 사전), rect, tmpl(같은 표시 모양)."""
    job = Job(files, spec)
    for k in [k for k, j in JOBS.items() if j.finished]:
        JOBS.pop(k)
    JOBS[job.id] = job
    threading.Thread(target=_run, args=(job, ctx), daemon=True).start()
    return job


def _run(job, ctx):
    sp = job.spec
    merged = fitz.open() if sp.get("merge") else None
    try:
        for path in job.files:
            name = os.path.basename(path)
            if job.cancel:
                job.results.append(dict(name=name, ok=False, msg="취소했습니다.")); job.done += 1
                continue
            job.current = name; job.step = "여는 중"
            try:
                with ctx["lock"]:
                    try:
                        doc = fitz.open(path)
                    except Exception:
                        raise ValueError("PDF로 열 수 없습니다. 손상되었거나 PDF 파일이 아닙니다.") from None
                    try:
                        msg = _process(doc, sp, ctx, job)
                        if job.cancel:
                            raise RuntimeError("취소했습니다.")
                        out = None
                        if merged is not None:
                            merged.insert_pdf(doc)
                        else:
                            job.step = "저장하는 중"; out = _save(path, doc, sp)
                    finally:
                        doc.close()
                job.results.append(dict(name=name, ok=True, msg=msg, out=out))
            except Exception as e:
                if not job.cancel:
                    ctx["log"](f"batch {path}\n" + traceback.format_exc())
                job.results.append(dict(name=name, ok=False, msg=str(e) or e.__class__.__name__))
            finally:
                job.done += 1
        if merged is not None and len(merged) and not job.cancel:
            job.current = "합본"; job.step = "합쳐 저장하는 중"
            folder = sp.get("out_dir") or os.path.dirname(job.files[0])
            pw = sp.get("password") or None
            out = _unique(os.path.join(folder, "합본_" + datetime.datetime.now().strftime("%Y%m%d_%H%M") + ("_암호" if pw else "") + ".pdf"))
            with ctx["lock"]:
                E.save_pdf(merged, out, pw)
            job.merged = out
    except Exception as e:
        job.error = str(e); ctx["log"]("batch error\n" + traceback.format_exc())
    finally:
        with ctx["lock"]:
            E.reset_caches()
        job.finished = True; job.current = ""; job.step = ""
        ctx["log"](f"batch done {job.done}/{len(job.files)} ok={sum(1 for r in job.results if r['ok'])}")


def _save(path, doc, sp):
    pw = sp.get("password") or None
    folder = sp.get("out_dir") or os.path.dirname(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    out = _unique(os.path.join(folder, stem + ("_암호" if pw else "_편집") + ".pdf"))
    E.save_pdf(doc, out, pw)
    return out


def _process(doc, sp, ctx, job):
    if doc.needs_pass:
        raise ValueError("암호가 걸린 파일이라 건너뜁니다.")
    if not doc.is_pdf or not len(doc):
        raise ValueError("PDF 파일이 아니거나 페이지가 없습니다.")
    n = len(doc); done = []
    rect = fitz.Rect(ctx["rect"]) if ctx.get("rect") else None
    if sp.get("marks") or sp.get("erase") or sp.get("replace"):
        for pg in doc:                                    # 보이는 모습 그대로 회전 정보를 정리한다 (화면 좌표 = PDF 좌표)
            E.unrotate(pg)
    if sp.get("marks") and rect is not None and ctx.get("tmpl") is not None:
        job.step = "같은 표시 지우기"; k = 0
        for i in range(n):
            if job.cancel:
                return "취소"
            pg = doc[i]
            for r, _ in E.find_marks(pg, ctx["tmpl"], region=rect + (-150, -150, 150, 150), min_score=0.8,
                                     scales=(1.0, 0.85, 0.7), top=1):
                E.erase_mark(pg, r, ctx["tmpl"]); k += 1
        done.append(f"표시 {k}곳 지움")
    if sp.get("erase") and rect is not None:
        job.step = "같은 위치 지우기"
        idx = _pages(sp.get("erase_pages"), n, ctx["parse"])
        for i in idx:
            if job.cancel:
                return "취소"
            E.erase(doc[i], rect)
        done.append(f"{len(idx)}쪽 같은 위치 지움")
    if sp.get("replace") and str(sp.get("query", "")).strip():
        job.step = "찾아 바꾸기"; q, rp = sp["query"], sp.get("repl", ""); styles = {}; k = 0
        for i, ln in E.find_text(doc, q, list(range(n))):
            page = doc[i]; ln2 = E.find_line(page, fitz.Rect(ln["bbox"]))
            if not ln2:
                continue
            key = (i, ln2["font"], ln2["size"], ln2["color"], ln2.get("glyph_fill"), ln2["vector"])
            st = styles.get(key) or styles.setdefault(key, E.detect_style(page, ln2))
            E.edit_line(page, ln2, E.replace_in_text(ln2["text"], q, rp), style=st, fit=bool(sp.get("fit")))
            k += 1
        done.append(f"글자 {k}곳 바꿈")
    if sp.get("delete") and str(sp.get("del_pages", "")).strip():
        idx = _pages(sp["del_pages"], len(doc), ctx["parse"])
        if len(idx) >= len(doc):
            done.append("모든 페이지를 지우게 되어 페이지 삭제는 건너뜀")
        elif idx:
            doc.delete_pages(idx); E.reset_caches(doc); done.append(f"{len(idx)}쪽 삭제")
    if sp.get("watermark") and str(sp.get("wm_text", "")).strip():
        job.step = "워터마크"
        for pg in doc:
            E.add_watermark(pg, sp["wm_text"].strip())
        done.append("워터마크")
    if sp.get("ocr"):
        job.step = "글자 인식"
        idx = [i for i in range(len(doc)) if not E.page_has_text(doc[i])]
        for k in range(0, len(idx), 8):
            if job.cancel:
                return "취소"
            chunk = idx[k:k + 8]
            res = OCR.ocr_pages([doc[i] for i in chunk]); OCR.apply_dict(res, ctx.get("dict") or [])
            for i, lines in zip(chunk, res):
                E.add_text_layer(doc[i], lines)
        done.append(f"{len(idx)}쪽 글자 인식" if idx else "글자 인식할 쪽 없음")
    if sp.get("compress"):
        job.step = "용량 줄이기"
        b, a = E.compress(doc, "strong" if sp.get("level") == "strong" else "normal")
        done.append(f"용량 {b / 1048576:.1f}→{a / 1048576:.1f}MB")
    return " · ".join(done) or "바꾼 내용 없음 (사본만 저장)"


# ------------------------------------------------------------------ 저장한 설정 (작업 선택 + 지울 상자·표시 모양)
def _enc(a):
    return base64.b64encode(np.ascontiguousarray(a, dtype=np.uint8).tobytes()).decode()


def tmpl_pack(t):
    h, w = t["img"].shape
    return dict(shape=[h, w], dpi=t["dpi"], w=t["w"], h=t["h"], img=_enc(np.clip(np.rint(t["img"]), 0, 255)),
                mask=_enc(t["mask"] > 0.5), ink=_enc(t["ink"]))


def tmpl_unpack(d):
    h, w = d["shape"]
    dec = lambda s: np.frombuffer(base64.b64decode(s), np.uint8).reshape(h, w)
    return dict(img=dec(d["img"]).astype(np.float64), mask=dec(d["mask"]).astype(np.float64), ink=dec(d["ink"]).astype(bool),
                dpi=d["dpi"], w=d["w"], h=d["h"])


def load_presets(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return [p for p in data.get("presets", []) if isinstance(p, dict) and p.get("name")]
    except (OSError, ValueError, AttributeError):
        return []


def save_presets(path, presets):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"presets": presets}, f, ensure_ascii=False)
    os.replace(tmp, path)


def public(p):
    """화면에 보낼 모양 (표시 모양 자료는 빼고 상자 위치만)."""
    r = p.get("region")
    return dict(name=p["name"], f=p.get("f") or {}, saved=p.get("saved", ""),
                region=dict(rect=r["rect"], mark=bool(r.get("tmpl"))) if r else None)


PRESET_KIND = "inhouse-pdf-batch-presets"


def export_presets(path, presets):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"kind": PRESET_KIND, "version": 1, "presets": presets}, f, ensure_ascii=False)


def read_preset_file(path):
    """설정 파일을 읽어 올바른 설정만 돌려준다. (설정 목록, 건너뛴 수)"""
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        raise ValueError("일괄 처리 설정 파일을 읽지 못했습니다. 이 프로그램에서 내보낸 .json 파일인지 확인하세요.") from None
    items = data.get("presets") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("일괄 처리 설정 파일이 아닙니다.")
    out, skipped = [], 0
    for p in items:
        try:
            name = str(p["name"]).strip()[:40]
            f = {k: v for k, v in dict(p.get("f") or {}).items() if k not in ("pw", "password")}   # 암호는 받지 않는다
            region = p.get("region")
            if region:
                rect = [float(v) for v in region["rect"]]
                if len(rect) != 4 or rect[2] <= rect[0] or rect[3] <= rect[1]:
                    raise ValueError
                tm = region.get("tmpl")
                if tm:
                    tmpl_unpack(tm)                                   # 표시 모양이 온전한지 확인
                region = dict(rect=rect, tmpl=tm)
            if not name:
                raise ValueError
            out.append(dict(name=name, f=f, region=region, saved=str(p.get("saved", ""))[:20]))
        except Exception:
            skipped += 1
    return out, skipped


def merge_presets(old, new):
    """같은 이름은 가져온 쪽으로 바꾼다. (결과, 새로, 바뀜)"""
    names = {p["name"] for p in old}
    added = sum(1 for p in new if p["name"] not in names)
    keep = [p for p in old if p["name"] not in {q["name"] for q in new}]
    return keep + new, added, len(new) - added

