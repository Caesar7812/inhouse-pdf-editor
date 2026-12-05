"""사내 PDF 편집기 - 로컬 서버 (표준 라이브러리 http.server).
127.0.0.1에만 열고, 실행할 때마다 새로 만든 토큰이 있어야 API를 쓸 수 있다."""
import base64, datetime, io, json, os, queue, re, secrets, shutil, sys, threading, time, traceback
from collections import OrderedDict
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

import fitz
import engine as E
import ocr as OCR
import batch as BATCH
import native_print as PRINT

APP_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(APP_DIR, "static")
DATA_DIR = os.environ.get("INHOUSE_PDF_DATA") or \
    os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "InhousePDFEditor")
BACKUP_DIR = os.path.join(DATA_DIR, "backup")
os.makedirs(BACKUP_DIR, exist_ok=True)
DICT_PATH = os.path.join(DATA_DIR, "ocr_dict.json")        # OCR 사용자 사전
PRESET_PATH = os.path.join(DATA_DIR, "batch_presets.json") # 일괄 처리 저장한 설정
DICT_TYPES = [("OCR 사전 (JSON)", "*.json"), ("엑셀용 CSV", "*.csv"), ("텍스트 (탭 구분)", "*.txt")]
TOKEN = secrets.token_urlsafe(24)
MAX_UNDO = 30
UNDO_MEM = 96 * 1024 * 1024          # 최근 실행 취소 기록은 메모리에 둔다 (파일은 처음 읽을 때 백신 검사로 느리다)
VERSION = "2.9"
PRINT_LOCK = threading.Lock()


def log(msg):
    try:
        lp = os.path.join(DATA_DIR, "log.txt")
        if os.path.exists(lp) and os.path.getsize(lp) > 1_000_000:       # 1MB를 넘으면 예전 기록으로 돌린다
            os.replace(lp, os.path.join(DATA_DIR, "log.old.txt"))
        with open(lp, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except OSError:
        pass


# ------------------------------------------------------------------ 파일 대화상자 (전용 스레드)
class Dialogs:
    def __init__(self):
        self.q = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk(); root.withdraw()
        while True:
            kind, kw, box = self.q.get()
            try:
                root.attributes("-topmost", True); root.update()
                if kind == "print":
                    # 드라이버가 띄우는 PDF 저장창도 보이는 소유 창을 갖게 한다.
                    root.title('사내 PDF 편집기 - 인쇄 작업')
                    root.attributes('-topmost', False)
                    root.protocol('WM_DELETE_WINDOW', lambda: None)
                    if not root.winfo_children():
                        tk.Label(root, text='인쇄 창에서 설정을 확인해 주세요.\n전송된 작업은 Windows 인쇄 대기열에서 확인합니다.', padx=18, pady=18).pack()
                    root.geometry('420x90')
                    root.deiconify(); root.update()
                    try:
                        box.put(PRINT.print_document(**kw))
                    finally:
                        root.withdraw()
                    continue
                fn = {"open": filedialog.askopenfilename, "open_many": filedialog.askopenfilenames,
                      "dir": filedialog.askdirectory}.get(kind, filedialog.asksaveasfilename)
                r = fn(parent=root, **kw)
                if kind == "open_many":
                    r = list(root.tk.splitlist(r)) if r else []
                box.put(r or "")
            except Exception as e:  # noqa
                box.put(e if kind == "print" else "")
                log(f"dialog error {e}")

    def ask(self, kind, **kw):
        box = queue.Queue(); self.q.put((kind, kw, box)); result = box.get()
        if isinstance(result, Exception):
            raise result
        return result


DIALOGS = None
PDF_TYPES = [("PDF 파일", "*.pdf"), ("모든 파일", "*.*")]


# ------------------------------------------------------------------ 문서 세션
class Session:
    def __init__(self):
        self.lock = threading.RLock()
        self.doc = None; self.path = None; self.name = None
        self.undo = []; self.redo = []; self.version = 0; self.dirty = False
        self.pv = []; self.ctr = 0                 # 페이지별 판 번호: 바뀐 페이지만 다시 그린다
        self.cache = OrderedDict(); self.cache_bytes = 0
        self.ocr = {}
        self.styles = {}                           # (페이지, 줄) -> 글꼴·크기·색 판정 결과
        self._pending = False
        self.last_ping = time.time(); self.seen_ping = False; self.bye_at = None
        # 실행 취소 기록은 메모리가 아니라 임시 폴더에 파일로 둔다 (큰 PDF도 가볍게)
        import atexit, tempfile
        self.undo_dir = tempfile.mkdtemp(prefix="inhousepdf_undo_")
        self._n = 0
        atexit.register(lambda: shutil.rmtree(self.undo_dir, ignore_errors=True))

    def _put(self, data):
        return data                       # 메모리에 둔다. 너무 많아지면 _trim이 오래된 것부터 파일로 옮긴다

    def _spill(self, data):
        self._n += 1
        p = os.path.join(self.undo_dir, f"{self._n}.pdf")
        with open(p, "wb") as f:
            f.write(data)
        return p

    def _trim(self):
        mem = [(st, k) for st in (self.undo, self.redo) for k, e in enumerate(st) if isinstance(e[1], bytes)]
        total = sum(len(st[k][1]) for st, k in mem)
        for st, k in mem:                 # 실행 취소 쪽 오래된 기록부터 파일로
            if total <= UNDO_MEM:
                break
            label, data, pages = st[k]; st[k] = (label, self._spill(data), pages); total -= len(data)

    @staticmethod
    def _take(p):
        if isinstance(p, bytes):
            return p
        with open(p, "rb") as f:
            data = f.read()
        try:
            os.remove(p)
        except OSError:
            pass
        return data

    @staticmethod
    def _drop(entries):
        for e in entries:
            p = e[1]
            if not isinstance(p, str):
                continue
            try:
                os.remove(p)
            except OSError:
                pass
        entries.clear()

    def load(self, data, path, name, password=None):
        doc = fitz.open("pdf", data)
        if doc.needs_pass:
            if not password or not doc.authenticate(password):
                raise NeedPassword()
            # 암호를 푼 상태로 편집한다 (저장할 때 암호는 다시 걸지 않는다)
            doc = fitz.open("pdf", doc.tobytes())
        self.path, self.name = path, name
        self._drop(self.undo); self._drop(self.redo)
        self.set_doc(doc); self.dirty = False

    def checkpoint(self, label):
        self.undo.append((label, self._put(self.doc.tobytes()), None))
        if len(self.undo) > MAX_UNDO:
            self._drop([self.undo.pop(0)])
        self._drop(self.redo); self._pending = True; self._trim()

    def _bump_all(self):
        self.ctr += 1; self.pv = [self.ctr] * (len(self.doc) if self.doc is not None else 0)
        self.cache.clear(); self.cache_bytes = 0; self.ocr.clear(); self.styles.clear()

    def _bump(self, pages):
        pages = {int(i) for i in pages}
        for i in pages:
            if 0 <= i < len(self.pv):
                self.ctr += 1; self.pv[i] = self.ctr
            self.ocr.pop(i, None)
        for k in [k for k in self.cache if k[0] in pages]:
            self.cache_bytes -= len(self.cache.pop(k))
        self.styles = {k: v for k, v in self.styles.items() if k[0] not in pages}

    def set_doc(self, doc, pages=None):
        """문서를 바꿔 끼운다 (열기·실행 취소·오류 복구). pages를 알면 그 페이지만 바뀐 것으로 본다."""
        if self.doc is not None and self.doc is not doc:
            E.reset_caches(self.doc)
        same = self.doc is not None and len(doc) == len(self.pv)
        self.doc = doc; self.version += 1
        if pages is None or not same:
            self._bump_all()
        else:
            self._bump(pages)

    def changed(self, pages=None):
        """편집 뒤 호출. pages(바뀐 페이지 번호)를 알면 그 페이지의 화면·인식 기억만 버린다."""
        self.version += 1; self.dirty = True
        if pages is None or len(self.pv) != len(self.doc):
            self._bump_all(); pages = None
        else:
            pages = sorted({int(i) for i in pages}); self._bump(pages)
        if self._pending and self.undo:
            label, p, _ = self.undo[-1]; self.undo[-1] = (label, p, pages)
        self._pending = False

    def cache_put(self, key, png):
        self.cache[key] = png; self.cache_bytes += len(png)
        while self.cache_bytes > 96 * 1024 * 1024 and len(self.cache) > 1:
            self.cache_bytes -= len(self.cache.popitem(last=False)[1])

    def state(self):
        d = self.doc
        return dict(version_label=VERSION, open=d is not None, name=self.name, path=self.path, version=self.version, dirty=self.dirty,
                    undo=self.undo[-1][0] if self.undo else None, redo=self.redo[-1][0] if self.redo else None,
                    pages=[dict(w=p.rect.width, h=p.rect.height, rot=p.rotation) for p in d] if d else [],
                    pv=list(self.pv) if d else [])


class NeedPassword(Exception):
    pass


S = Session()


def _rect(r):
    return fitz.Rect(*[float(v) for v in r])


FONT_NAMES = {"malgunsl": "맑은 고딕 Semilight", "malgun": "맑은 고딕", "malgunbd": "맑은 고딕 Bold",
              "H2GTRE": "HY견고딕", "H2GTRM": "HY중고딕", "H2GPRM": "HY그래픽", "H2GSRB": "HY신명조",
              "gulim": "굴림", "batang": "바탕", "NanumGothic": "나눔고딕", "NanumGothicBold": "나눔고딕 Bold",
              "NanumGothicLight": "나눔고딕 Light", "NanumGothicExtraBold": "나눔고딕 ExtraBold",
              "NanumMyeongjo": "나눔명조", "NanumMyeongjoBold": "나눔명조 Bold", "arial": "Arial",
              "arialbd": "Arial Bold", "times": "Times New Roman", "timesbd": "Times New Roman Bold"}


def _to_unrotated(page, r):
    """화면(회전 적용) 좌표 -> PDF 내부 좌표."""
    return _rect(r) * page.derotation_matrix if page.rotation else _rect(r)


def _to_screen(page, r):
    return fitz.Rect(r) * page.rotation_matrix if page.rotation else fitz.Rect(r)


def _png(page, dpi, clip=None):
    return page.get_pixmap(dpi=int(dpi), clip=clip, alpha=False).tobytes("png")


def _data_url(png):
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _pages(spec, n):
    """'1-3,7' 또는 [0,2] -> 0부터 시작하는 번호 목록."""
    if isinstance(spec, list):
        return sorted({int(i) for i in spec if 0 <= int(i) < n})
    out = set()
    for part in str(spec or "").replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a = int(a) if a else 1; b = int(b) if b else n
            out.update(range(max(a, 1) - 1, min(b, n)))
        else:
            if 1 <= int(part) <= n:
                out.add(int(part) - 1)
    return sorted(out)


def _unique_path(path):
    base, ext = os.path.splitext(path); k = 1; p = path
    while os.path.exists(p):
        k += 1; p = f"{base} ({k}){ext}"
    return p


def _ocr_lines(s, i, existing=None):
    """페이지 i의 그림 속 글자 줄 (문서가 바뀌기 전까지 기억)."""
    if i not in s.ocr:
        page = s.doc[i]
        raw = OCR.ocr_pages([page]); OCR.apply_dict(raw, OCR.load_dict(DICT_PATH))   # 사용자 사전으로 바로잡는다
        s.ocr[i] = E.ocr_to_lines(page, raw[0], existing)
    return s.ocr[i]


def _find_any_line(s, i, bbox, want_ocr):
    page = s.doc[i]
    if want_ocr:
        target = _to_unrotated(page, bbox); best, score = None, 0
        for ln in s.ocr.get(i) or _ocr_lines(s, i):
            r = fitz.Rect(ln["bbox"]); inter = r & target
            v = inter.get_area() / max((r | target).get_area(), 1e-6) if not inter.is_empty else 0
            if v > score:
                best, score = ln, v
        return best
    return E.find_line(page, _to_unrotated(page, bbox))


def _prep(s, i):
    """회전 정보가 있는 페이지는 보이는 모습 그대로 회전 0으로 바꾼 뒤 편집한다 (화면 좌표 = PDF 좌표)."""
    if E.unrotate(s.doc[i]):
        s._bump([i])
    return s.doc[i]


def _style_key(i, ln):
    return (i, bool(ln.get("ocr")), ln["text"], tuple(round(float(v), 1) for v in ln["bbox"]))


def _reorder(doc, order):
    """페이지를 order 순서로 바꾼다. doc.select()는 이 PyMuPDF 판(1.27.2)에서 가끔 메모리를 깨뜨려
    프로그램이 꺼지므로, 한 쪽씩 옮겨 같은 순서를 만든다."""
    assert sorted(order) == list(range(len(doc)))
    cur = list(range(len(doc)))
    for pos, want in enumerate(order):
        j = cur.index(want)
        if j != pos:
            doc.move_page(j, pos)
            cur.insert(pos, cur.pop(j))


def _color_tuple(hexstr):
    c = (hexstr or "#000000").lstrip("#")
    return tuple(int(c[k:k + 2], 16) / 255 for k in (0, 2, 4))


# ------------------------------------------------------------------ API
def api(name, q, body):
    """작업 중 오류가 나면 문서를 작업 직전 상태로 되돌린다 (반쯤 바뀐 상태가 남지 않게)."""
    if name == "print":
        # 프린터 오류를 다른 편집 작업의 실행 취소로 처리하지 않는다.
        return _api(name, q, body)
    before = len(S.undo)
    try:
        return _api(name, q, body)
    except Exception:
        if len(S.undo) > before and S.doc is not None:
            with S.lock:
                ent = S.undo.pop(); data = S._take(ent[1])
                S.set_doc(fitz.open("pdf", data)); S._pending = False
        raise


def _api(name, q, body):
    s = S
    if name == "print":
        if not PRINT_LOCK.acquire(blocking=False):
            raise ValueError('인쇄 창 또는 인쇄 작업이 이미 열려 있습니다.')
        try:
            with s.lock:
                if s.doc is None:
                    raise ValueError('먼저 PDF를 열어 주세요.')
                current = int(body.get("current", 0))
                if not 0 <= current < len(s.doc):
                    raise ValueError('현재 페이지가 유효하지 않습니다.')
                data = s.doc.tobytes()
                name = s.name or '사내 PDF 편집기'
            # 대화상자를 기다리는 동안 문서 잠금을 잡지 않는다.
            return DIALOGS.ask("print", data=data, name=name, current=current)
        finally:
            PRINT_LOCK.release()
    if name == "ping":
        s.last_ping = time.time(); s.seen_ping = True
        if body.get("hi"):
            s.bye_at = None                       # 창을 새로 고친 경우: 닫힘 신호를 취소한다
        return {"ok": True}
    if name == "bye":                             # 창을 닫을 때 화면이 보내는 신호
        s.bye_at = time.time()
        return {"ok": True}
    if name == "state":
        return s.state()
    if name == "open":
        path = body.get("path") or DIALOGS.ask("open", title="PDF 열기", filetypes=PDF_TYPES)
        if not path:
            return {"cancel": True}
        with open(path, "rb") as f:
            data = f.read()
        try:
            with s.lock:
                s.load(data, path, os.path.basename(path), body.get("password"))
        except NeedPassword:
            return {"need_password": True, "path": path}
        log(f"open {path}")
        return s.state()
    if name == "open_bytes":
        data = base64.b64decode(body["data"].split(",", 1)[-1])
        try:
            with s.lock:
                s.load(data, None, body.get("name") or "문서.pdf", body.get("password"))
        except NeedPassword:
            return {"need_password": True}
        return s.state()
    if name == "ocr_dict":
        return {"items": OCR.load_dict(DICT_PATH)}
    if name == "ocr_dict_save":
        items = OCR.save_dict(DICT_PATH, body.get("items") or [])
        with s.lock:                              # 바뀐 사전으로 다시 읽게 한다
            s.ocr.clear(); s.styles = {k: v for k, v in s.styles.items() if not k[1]}
        return {"items": items}
    if name == "ocr_dict_export":
        items = OCR.load_dict(DICT_PATH)
        if not items:
            raise ValueError("내보낼 사전 항목이 없습니다.")
        path = body.get("path") or DIALOGS.ask("save", title="OCR 사전 내보내기", defaultextension=".json", filetypes=DICT_TYPES,
                                               initialfile="OCR사전_" + datetime.datetime.now().strftime("%Y%m%d") + ".json")
        if not path:
            return {"cancel": True}
        OCR.write_dict_file(path, items); log(f"dict export {len(items)} {path}")
        return {"path": path, "count": len(items)}
    if name == "ocr_dict_import":
        path = body.get("path") or DIALOGS.ask("open", title="OCR 사전 가져오기", filetypes=DICT_TYPES + [("모든 파일", "*.*")])
        if not path:
            return {"cancel": True}
        new = OCR.read_dict_file(path)
        if not new:
            raise ValueError("가져올 항목을 찾지 못했습니다. 한 줄에 '잘못 읽은 글자, 바른 글자' 형식인지 확인하세요.")
        merged, added, changed, same = OCR.merge_dict(OCR.load_dict(DICT_PATH), new)
        items = OCR.save_dict(DICT_PATH, merged)
        with s.lock:
            s.ocr.clear(); s.styles = {k: v for k, v in s.styles.items() if not k[1]}
        log(f"dict import +{added} ~{changed} ={same} {path}")
        return {"items": items, "added": added, "changed": changed, "same": same, "path": path}
    if name == "batch_presets":
        return {"presets": [BATCH.public(p) for p in BATCH.load_presets(PRESET_PATH)]}
    if name == "batch_preset_export":
        presets = BATCH.load_presets(PRESET_PATH)
        if not presets:
            raise ValueError("내보낼 설정이 없습니다.")
        path = body.get("path") or DIALOGS.ask("save", title="일괄 처리 설정 내보내기", defaultextension=".json",
                                               filetypes=[("일괄 처리 설정", "*.json")],
                                               initialfile="일괄처리설정_" + datetime.datetime.now().strftime("%Y%m%d") + ".json")
        if not path:
            return {"cancel": True}
        BATCH.export_presets(path, presets); log(f"preset export {len(presets)} {path}")
        return {"path": path, "count": len(presets)}
    if name == "batch_preset_import":
        path = body.get("path") or DIALOGS.ask("open", title="일괄 처리 설정 가져오기", filetypes=[("일괄 처리 설정", "*.json"), ("모든 파일", "*.*")])
        if not path:
            return {"cancel": True}
        new, skipped = BATCH.read_preset_file(path)
        if not new:
            raise ValueError("가져올 설정이 없습니다." + (f" 형식이 맞지 않는 {skipped}개는 건너뛰었습니다." if skipped else ""))
        merged, added, replaced = BATCH.merge_presets(BATCH.load_presets(PRESET_PATH), new)
        if len(merged) > 50:
            raise ValueError(f"설정은 50개까지 저장할 수 있습니다. 합치면 {len(merged)}개가 됩니다. 쓰지 않는 설정을 먼저 지워 주세요.")
        BATCH.save_presets(PRESET_PATH, merged); log(f"preset import +{added} ~{replaced} skip={skipped} {path}")
        return {"presets": [BATCH.public(p) for p in merged], "added": added, "replaced": replaced, "skipped": skipped}
    if name in ("batch_preset_save", "batch_preset_delete"):
        nm = str(body.get("name") or "").strip()[:40]
        if not nm:
            raise ValueError("설정 이름을 쓰세요.")
        presets = BATCH.load_presets(PRESET_PATH)
        old = next((p for p in presets if p["name"] == nm), None)
        presets = [p for p in presets if p["name"] != nm]
        if name == "batch_preset_save":
            f = {k: v for k, v in dict(body.get("f") or {}).items() if k not in ("pw", "password")}   # 암호는 저장하지 않는다
            region = None
            if f.get("marks") or f.get("erase"):
                if s.doc is not None and body.get("rect"):
                    with s.lock:
                        src = _prep(s, int(body.get("i", 0))); rect = _to_unrotated(src, body["rect"])
                        region = dict(rect=[round(v, 2) for v in rect], tmpl=BATCH.tmpl_pack(E.make_template(src, rect)))
                else:
                    keep = next((p for p in BATCH.load_presets(PRESET_PATH) if p["name"] == body.get("keep_region_from")), old)
                    region = (keep or {}).get("region")
            if len(presets) >= 50:
                raise ValueError("설정은 50개까지 저장할 수 있습니다. 쓰지 않는 설정을 지워 주세요.")
            presets.append(dict(name=nm, f=f, region=region, saved=datetime.datetime.now().strftime("%Y-%m-%d %H:%M")))
        BATCH.save_presets(PRESET_PATH, presets)
        return {"presets": [BATCH.public(p) for p in presets]}
    if name == "batch_pick":
        return {"paths": DIALOGS.ask("open_many", title="일괄 처리할 PDF 고르기 (여러 개 선택)", filetypes=PDF_TYPES) or []}
    if name == "batch_dir":
        return {"path": DIALOGS.ask("dir", title="결과를 저장할 폴더 고르기") or ""}
    if name == "batch_start":
        if BATCH.running():
            raise ValueError("이미 일괄 처리가 진행 중입니다.")
        files = [p for p in body.get("files") or [] if isinstance(p, str) and p.lower().endswith(".pdf") and os.path.isfile(p)]
        if not files:
            raise ValueError("처리할 PDF 파일을 고르세요.")
        sp = dict(body.get("ops") or {})
        if sp.get("out_dir") and not os.path.isdir(sp["out_dir"]):
            raise ValueError("저장할 폴더를 찾지 못했습니다.")
        rect = tmpl = None
        if sp.get("marks") or sp.get("erase"):
            pre = next((p for p in BATCH.load_presets(PRESET_PATH) if p["name"] == body.get("preset")), None) if body.get("preset") else None
            if pre and pre.get("region"):                 # 저장한 설정의 상자·표시 모양을 쓴다
                rect = fitz.Rect(pre["region"]["rect"])
                if sp.get("marks"):
                    if not pre["region"].get("tmpl"):
                        raise ValueError("저장한 설정에 표시 모양이 없습니다. 상자를 다시 고른 뒤 설정을 저장해 주세요.")
                    tmpl = BATCH.tmpl_unpack(pre["region"]["tmpl"])
            elif s.doc is None or not body.get("rect"):
                raise ValueError("지우기 도구로 지금 문서에서 지울 상자를 먼저 고르세요.")
            else:
                with s.lock:
                    src = _prep(s, int(body.get("i", 0)))
                    rect = _to_unrotated(src, body["rect"])
                    if sp.get("marks"):
                        tmpl = E.make_template(src, rect)
        job = BATCH.start(files, sp, dict(lock=s.lock, parse=_pages, log=log, dict=OCR.load_dict(DICT_PATH),
                                          rect=tuple(rect) if rect is not None else None, tmpl=tmpl))
        log(f"batch start {len(files)} files ops={sorted(k for k, v in sp.items() if v is True)}")
        return {"job": job.id, **job.status()}
    if name in ("batch_status", "batch_cancel"):
        job = BATCH.JOBS.get(str(body.get("id") or q.get("id", [""])[0]))
        if not job:
            raise ValueError("일괄 처리 작업을 찾지 못했습니다.")
        if name == "batch_cancel":
            job.cancel = True
        return job.status()
    if name == "reveal":                          # 일괄 처리 결과 파일을 탐색기에서 보여 준다
        path = str(body.get("path") or "")
        if not any(path in j.outputs() for j in BATCH.JOBS.values()) or not os.path.isfile(path):
            raise ValueError("파일을 찾지 못했습니다.")
        import subprocess
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        return {"ok": True}
    if s.doc is None:
        raise ValueError("먼저 PDF를 열어 주세요.")
    doc = s.doc
    if name == "lines":
        i = int(q["i"][0]); page = doc[i]
        out = []
        base = E.page_lines(page)
        want = q.get("ocr", ["auto"])[0]
        use_ocr = want == "1" or (want == "auto" and E.image_coverage(page) > 0.35)
        extra = []
        if use_ocr:
            try:
                with s.lock:
                    extra = _ocr_lines(s, i, base)
            except Exception as e:  # noqa
                log(f"ocr failed {e}")
        for ln in base + extra:
            if not ln["horizontal"]:
                continue
            out.append(dict(text=ln["text"], bbox=list(_to_screen(page, ln["bbox"])), size=ln["size"],
                            vector=ln["vector"], ocr=bool(ln.get("ocr")),
                            digits=bool(re.fullmatch(r"\D{0,4}\d+\D{0,4}", ln["text"])) and not ln.get("ocr")))
        return {"lines": out, "ocr": use_ocr}
    if name == "line_style":
        i = int(body["i"]); page = doc[i]
        ln = _find_any_line(s, i, body["bbox"], body.get("ocr"))
        if not ln:
            raise ValueError("줄을 찾지 못했습니다.")
        key = _style_key(i, ln); st = s.styles.get(key)
        if st is None:
            pv0 = s.pv[i]
            st = E.detect_style_ocr(page, ln) if ln.get("ocr") else E.detect_style(page, ln)
            if s.pv[i] == pv0:
                s.styles[key] = st
        c = st["color"]
        stem = os.path.splitext(os.path.basename(st["fontfile"] or ""))[0]
        return dict(font=st.get("font_name") or FONT_NAMES.get(stem, stem), size=st["size"],
                    original_font=ln.get("font", ""), fallback=bool(st.get("fallback")),
                    estimated=bool(ln.get("ocr") or ln.get("vector") or ln.get("invisible")),
                    fonts=[dict(id=f["id"], name=FONT_NAMES.get(os.path.splitext(f["id"])[0], f["name"])) for f in E.available_fonts()],
                    color="#%02x%02x%02x" % tuple(int(round(v * 255)) for v in c[:3]),
                    align="left", text=ln["text"],
                    width=fitz.Rect(ln["bbox"]).width)

    with s.lock:
        if name == "erase":
            page = _prep(s, int(body["i"]))
            s.checkpoint("영역 지우기")
            rep = E.erase(page, _to_unrotated(page, body["rect"]))
            s.changed([int(body["i"])]); return {"report": [list(map(str, r)) for r in rep], **s.state()}
        if name == "erase_pages":
            idx = _pages(body.get("pages"), len(doc))
            s.checkpoint(f"{len(idx)}쪽 같은 위치 지우기")
            for i in idx:
                E.erase(_prep(s, i), _to_unrotated(doc[i], body["rect"]))
            s.changed(idx); return {"count": len(idx), **s.state()}
        if name == "find_marks":
            idx = _pages(body.get("pages") or f"1-{len(doc)}", len(doc))
            for i in set(idx) | {int(body["i"])}:
                _prep(s, i)
            src = doc[int(body["i"])]
            r = _to_unrotated(src, body["rect"])
            tm = E.make_template(src, r)
            s.tmpl = tm
            idx = _pages(body.get("pages") or f"1-{len(doc)}", len(doc))
            near = body.get("scope", "near") == "near"
            cands = []
            for i in idx:
                pg = doc[i]
                region = (r + (-150, -150, 150, 150)) if near else None
                for rr, score in E.find_marks(pg, tm, region=region, min_score=0.55,
                                              scales=(1.0, 0.85, 0.7), top=1 if near else 3):
                    view = rr + (-8, -6, 8, 6)
                    cands.append(dict(i=i, rect=list(_to_screen(pg, rr)), score=round(score, 3),
                                      img=_data_url(_png(pg, 144, view & pg.rect))))
            return {"candidates": cands}
        if name == "erase_many":
            items = body["items"]
            s.checkpoint(f"표시 {len(items)}곳 지우기")
            for it in items:
                pg = _prep(s, int(it["i"]))
                rr = _to_unrotated(pg, it["rect"])
                if body.get("mode") == "mark" and getattr(s, "tmpl", None) and not pg.rotation:
                    E.erase_mark(pg, rr, s.tmpl)          # 표시 모양만 지운다
                else:
                    E.erase(pg, rr + (-1, -1, 1, 1))
            s.changed([int(it["i"]) for it in items]); return {"count": len(items), **s.state()}
        if name == "edit_line":
            i = int(body["i"]); page = _prep(s, i)
            ln = _find_any_line(s, i, body["bbox"], body.get("ocr"))
            if not ln:
                raise ValueError("고칠 줄을 찾지 못했습니다.")
            st = s.styles.get(_style_key(i, ln))          # 줄을 고를 때 판정한 글꼴·크기·색을 다시 쓴다
            st = E.change_style(st or (E.detect_style_ocr(page, ln) if ln.get("ocr") else E.detect_style(page, ln)),
                                body.get("text", ""), body.get("font_id"), body.get("size"))
            s.checkpoint("글자 수정" if body.get("text") else "줄 삭제")
            if ln.get("ocr"):
                result_style = E.edit_ocr_line(page, ln, body.get("text", ""), align=body.get("align", "left"), style=st,
                                fit=bool(body.get("fit", True)))
                rest = [l for l in s.ocr.get(i, []) if l is not ln]
                learned = OCR.learn(ln["text"], body.get("text", "")) if body.get("learn") and body.get("text") else []
                if learned:                               # 고친 단어를 사용자 사전에 기억한다
                    items = OCR.save_dict(DICT_PATH, OCR.load_dict(DICT_PATH) + learned)
                    for l in rest:
                        l["text"] = OCR.fix_text(l["text"], items)
                    s.ocr.clear()
                s.changed([i]); s.ocr[i] = rest           # 고친 줄은 이제 PDF 글자다. 나머지 인식 결과는 그대로 쓴다
                if learned:
                    return {"learned": learned, "applied_size": result_style.get("applied_size"), **s.state()}
            else:
                result_style = E.edit_line(page, ln, body.get("text", ""), align=body.get("align", "auto"), style=st,
                            fit=bool(body.get("fit", True)))
                s.changed([i])
            return {"applied_size": result_style.get("applied_size"), **s.state()}
        if name == "ocr_layer":
            idx = [i for i in _pages(body.get("pages"), len(doc)) if not E.page_has_text(doc[i]) or body.get("force")]
            if not idx:
                return {"count": 0, "words": 0, **s.state()}
            s.checkpoint("검색 가능하게 만들기")
            words = 0
            items = OCR.load_dict(DICT_PATH)
            for k in range(0, len(idx), 8):                        # 8쪽씩 나눠 인식
                chunk = idx[k:k + 8]
                res = OCR.ocr_pages([doc[i] for i in chunk]); OCR.apply_dict(res, items)
                for i, lines in zip(chunk, res):
                    words += E.add_text_layer(doc[i], lines)
            s.changed(idx); return {"count": len(idx), "words": words, **s.state()}
        if name == "watermark":
            idx = _pages(body.get("pages"), len(doc))
            s.checkpoint("워터마크 넣기")
            for i in idx:
                E.add_watermark(doc[i], body.get("text", "대외비"), size=float(body.get("size", 72)),
                                opacity=float(body.get("opacity", 0.22)), angle=float(body.get("angle", 35)),
                                color=_color_tuple(body.get("color", "#595959")))
            s.changed(idx); return {"count": len(idx), **s.state()}
        if name == "annotate":
            page = _prep(s, int(body["i"]))
            s.checkpoint({"highlight": "형광펜", "underline": "밑줄", "strike": "취소선", "box": "사각형", "note": "메모"}.get(body["kind"], "주석"))
            E.annotate(page, body["kind"], rect=_to_unrotated(page, body["rect"]) if body.get("rect") else None,
                       point=(fitz.Point(body["point"]) * page.derotation_matrix) if body.get("point") else None,
                       text=body.get("text", ""), color=_color_tuple(body["color"]) if body.get("color") else None)
            s.changed([int(body["i"])]); return s.state()
        if name == "clear_annots":
            page = doc[int(body["i"])]
            s.checkpoint("주석 지우기"); n = E.clear_annots(page)
            s.changed([int(body["i"])]); return {"count": n, **s.state()}
        if name == "compress":
            s.checkpoint("용량 줄이기")
            before, after = E.compress(doc, body.get("level", "normal"))
            s.changed(); return {"before": before, "after": after, **s.state()}
        if name == "add_text":
            page = _prep(s, int(body["i"]))
            s.checkpoint("글자 넣기")
            r = _to_unrotated(page, body["rect"])
            ff = E._font("malgun.ttf")
            page.insert_font(fontname="Kmalgun", fontfile=ff)
            size = float(body.get("size", 11)); col = body.get("color", "#000000").lstrip("#")
            color = tuple(int(col[k:k + 2], 16) / 255 for k in (0, 2, 4))
            page.insert_text((r.x0, r.y0 + size), body["text"], fontname="Kmalgun", fontsize=size, color=color,
                             rotate=0)
            s.changed([int(body["i"])]); return s.state()
        if name == "renumber":
            page_i = int(body["i"])
            for i in _pages(body["range"], len(doc)):
                _prep(s, i)
            first, last = _pages(body["range"], len(doc))[0], _pages(body["range"], len(doc))[-1]
            s.checkpoint("쪽번호 다시 매기기")
            n = E.renumber(doc, page_i, _to_unrotated(doc[page_i], body["bbox"]), int(body["start"]), first, last)
            s.changed(range(first, last + 1)); return {"count": n, **s.state()}
        if name == "insert_image":
            page = _prep(s, int(body["i"]))
            data = base64.b64decode(body["data"].split(",", 1)[-1])
            s.checkpoint("이미지 넣기")
            page.insert_image(_to_unrotated(page, body["rect"]), stream=data, keep_proportion=True)
            E.images_changed(doc)
            s.changed([int(body["i"])]); return s.state()
        if name == "pages":
            op = body["op"]; idx = _pages(body.get("pages", []), len(doc))
            if op == "delete":
                if len(idx) >= len(doc):
                    raise ValueError("모든 페이지를 지울 수는 없습니다.")
                s.checkpoint(f"{len(idx)}쪽 삭제"); doc.delete_pages(idx)
            elif op == "rotate":
                s.checkpoint("페이지 회전")
                for i in idx:
                    doc[i].set_rotation((doc[i].rotation + int(body.get("angle", 90))) % 360)
            elif op == "move":
                to = int(body["to"])            # 옮긴 뒤 첫 페이지가 놓일 자리(원래 순서 기준, 0~n)
                s.checkpoint("페이지 순서 바꾸기")
                order = [i for i in range(len(doc)) if i not in idx]
                ins = to - sum(1 for i in idx if i < to)
                order[ins:ins] = idx
                _reorder(doc, order)
            elif op == "swap":
                if len(idx) != 2:
                    raise ValueError("바꿀 페이지를 두 개 선택해 주세요.")
                s.checkpoint("페이지 교환")
                order = list(range(len(doc))); a, b = idx; order[a], order[b] = order[b], order[a]
                _reorder(doc, order)
            elif op == "blank":
                at = (idx[-1] + 1) if idx else len(doc)
                ref = doc[at - 1] if at > 0 else doc[0]
                s.checkpoint("빈 페이지 넣기"); doc.new_page(at, width=ref.rect.width, height=ref.rect.height)
            elif op == "duplicate":
                s.checkpoint("페이지 복제")
                for k, i in enumerate(idx):
                    doc.fullcopy_page(i + k, i + k + 1)
            elif op == "insert_pdf":
                src = fitz.open("pdf", base64.b64decode(body["data"].split(",", 1)[-1]))
                at = (idx[-1] + 1) if idx else len(doc)
                s.checkpoint("PDF 끼워 넣기"); doc.insert_pdf(src, start_at=at)
            elif op == "extract":
                default = (os.path.splitext(s.name or "문서")[0]) + "_추출.pdf"
                path = DIALOGS.ask("save", title="선택한 페이지 저장", initialfile=default,
                                   defaultextension=".pdf", filetypes=PDF_TYPES)
                if not path:
                    return {"cancel": True}
                out = fitz.open(); 
                for i in idx:
                    out.insert_pdf(doc, from_page=i, to_page=i)
                E.save_pdf(out, path)
                return {"saved": path, **s.state()}
            else:
                raise ValueError("알 수 없는 페이지 작업")
            E.reset_caches(doc); s.changed(); return s.state()
        if name == "find_text":
            idx = _pages(body.get("pages") or f"1-{len(doc)}", len(doc))
            found = E.find_text(doc, body.get("query", ""), idx)
            return {"results": [dict(i=i, bbox=list(_to_screen(doc[i], ln["bbox"])), text=ln["text"]) for i, ln in found[:500]],
                    "more": len(found) > 500}
        if name == "replace_text":
            items = body.get("items", []); q_, r_ = body.get("query", ""), body.get("repl", "")
            if not items or not q_.strip():
                raise ValueError("바꿀 곳이 없습니다.")
            for it in items:
                _prep(s, int(it["i"]))
            s.checkpoint(f"찾아 바꾸기 {len(items)}곳")
            styles, n = {}, 0
            for it in items:
                page = doc[int(it["i"])]
                ln = E.find_line(page, _to_unrotated(page, it["bbox"]))
                if not ln:
                    continue
                key = (page.number, ln["font"], ln["size"], ln["color"], ln.get("glyph_fill"), ln["vector"])
                st = styles.get(key) or styles.setdefault(key, E.detect_style(page, ln))
                E.edit_line(page, ln, E.replace_in_text(ln["text"], q_, r_), style=st, fit=bool(body.get("fit")))
                n += 1
            s.changed([int(it["i"]) for it in items]); return {"count": n, **s.state()}
        if name == "edit_same":
            i = int(body["i"]); idx = _pages(body.get("pages"), len(doc))
            for k in set(idx) | {i}:
                _prep(s, k)
            ln = E.find_line(doc[i], _to_unrotated(doc[i], body["bbox"]))
            if not ln:
                raise ValueError("고칠 줄을 찾지 못했습니다.")
            s.checkpoint("같은 자리 글자 일괄 수정")
            n = E.edit_same_position(doc, i, ln, body.get("text", ""), idx, same_text=body.get("same_text", True),
                                     align=body.get("align", "auto"), fit=bool(body.get("fit", True)),
                                     font_id=body.get("font_id"), size=body.get("size"))
            s.changed(set(idx) | {i}); return {"count": n, **s.state()}
        if name in ("undo", "redo"):
            src, dst = (s.undo, s.redo) if name == "undo" else (s.redo, s.undo)
            if not src:
                return s.state()
            label, p, pages = src.pop(); data = s._take(p); dst.append((label, s._put(doc.tobytes()), pages))
            s.set_doc(fitz.open("pdf", data), pages); s.dirty = True; s._trim()
            return {"label": label, **s.state()}
        if name == "save":
            mode = body.get("mode", "copy")
            pw = body.get("password") or None
            if mode == "overwrite" and s.path:
                stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                shutil.copy2(s.path, os.path.join(BACKUP_DIR, f"{stamp}_{os.path.basename(s.path)}"))
                tmp = s.path + ".tmp_save"
                try:
                    E.save_pdf(doc, tmp, pw); os.replace(tmp, s.path); path = s.path
                except PermissionError:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                    raise ValueError("원본 파일이 다른 프로그램(PDF 뷰어 등)에서 열려 있어 덮어쓰지 못했습니다. "
                                     "그 프로그램을 닫고 다시 저장하거나 사본으로 저장하세요.")
                except Exception:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                    raise
            elif mode == "copy" and s.path:
                base, _ = os.path.splitext(s.path)
                path = _unique_path(base + ("_암호.pdf" if pw else "_편집.pdf")); E.save_pdf(doc, path, pw)
            else:
                default = os.path.splitext(s.name or "문서")[0] + ("_암호.pdf" if pw else "_편집.pdf")
                path = DIALOGS.ask("save", title="다른 이름으로 저장", initialfile=default,
                                   initialdir=os.path.dirname(s.path) if s.path else None,
                                   defaultextension=".pdf", filetypes=PDF_TYPES)
                if not path:
                    return {"cancel": True}
                E.save_pdf(doc, path, pw)
            if not pw:
                s.dirty = False
            log(f"save {mode} {path}")
            return {"saved": path, **s.state()}
    raise ValueError(f"알 수 없는 요청: {name}")


class Handler(BaseHTTPRequestHandler):
    server_version = "InhousePDF/1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", cache=False):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authed(self, q):
        return self.headers.get("X-Token") == TOKEN or q.get("t", [""])[0] == TOKEN

    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path.startswith("/api/"):
            if not self._authed(q):
                return self._send(403, {"error": "forbidden"})
            try:
                if u.path == "/api/print.pdf":
                    # 화면 이미지를 확대하지 않고 편집한 PDF 자체를 보낸다.
                    # 저장/실행 취소 상태와 원본 파일은 건드리지 않는다.
                    with S.lock:
                        if S.doc is None:
                            return self._send(404, {"error": "먼저 PDF를 열어 주세요."})
                        data = S.doc.tobytes(garbage=3, deflate=True)
                    return self._send(200, data, "application/pdf")
                if u.path in ("/api/page.png", "/api/thumb.png"):
                    if S.doc is None:
                        return self._send(404, {"error": "no document"})
                    i = int(q["i"][0])
                    dpi = 30 if u.path.endswith("thumb.png") else min(float(q.get("dpi", ["110"])[0]), 400)
                    with S.lock:
                        key = (i, S.pv[i] if i < len(S.pv) else -1, dpi)
                        png = S.cache.get(key)
                        if png is None:
                            png = _png(S.doc[i], dpi); S.cache_put(key, png)
                        else:
                            S.cache.move_to_end(key)
                    return self._send(200, png, "image/png", cache=True)
                return self._send(200, api(u.path[5:], q, {}))
            except Exception as e:
                log(traceback.format_exc()); return self._send(400, {"error": str(e)})
        path = "index.html" if u.path in ("/", "") else u.path.lstrip("/")
        full = os.path.normpath(os.path.join(STATIC, path))
        if not full.startswith(STATIC) or not os.path.isfile(full):
            return self._send(404, b"not found", "text/plain")
        ctype = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                 ".ico": "image/x-icon"}.get(os.path.splitext(full)[1], "application/octet-stream")
        with open(full, "rb") as f:
            data = f.read()
        if path == "index.html":                  # 업데이트 뒤 예전 화면 파일을 쓰지 않도록 버전 표시
            ver = str(int(max(os.path.getmtime(os.path.join(STATIC, n)) for n in ("app.js", "app.css"))))
            data = data.replace(b'app.js"', f'app.js?v={ver}"'.encode()).replace(b'app.css"', f'app.css?v={ver}"'.encode())
        self._send(200, data, ctype)

    def do_POST(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if not u.path.startswith("/api/") or not self._authed(q):
            return self._send(403, {"error": "forbidden"})
        n = int(self.headers.get("Content-Length", 0) or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            return self._send(200, api(u.path[5:], q, body))
        except NeedPassword:
            return self._send(401, {"error": "암호가 필요한 PDF입니다.", "need_password": True})
        except Exception as e:
            log(traceback.format_exc())
            return self._send(400, {"error": str(e)})


def start(port=0):
    global DIALOGS
    DIALOGS = Dialogs()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/?t={TOKEN}"


def wait_until_closed(httpd, proc=None, idle=75):
    """창을 닫으면 끝낸다. 창이 닫힐 때 화면이 보내는 신호(bye), 창을 띄운 Edge의 종료,
    신호(ping)가 오래 끊김 가운데 먼저 오는 것을 따른다."""
    started = time.time()
    while True:
        time.sleep(0.5)
        now = time.time()
        if PRINT_LOCK.locked():
            continue
        if S.bye_at and now - S.bye_at > 1.5:
            break
        if proc is not None and proc.poll() is not None:
            if now - started > 8:                 # 창을 띄운 Edge가 끝났다 = 창이 닫혔다
                break
            proc = None                           # 곧바로 끝났으면 이미 열린 Edge에 창을 넘긴 것이다
        if S.seen_ping and now - S.last_ping > (idle if proc is None else 600):
            break
        if not S.seen_ping and now - started > 120:
            break
    httpd.shutdown()
