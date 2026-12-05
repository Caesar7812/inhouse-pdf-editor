"""Windows 기본 OCR(한국어) 연결. 추가 설치 없이 PowerShell로 호출한다."""
import atexit, difflib, json, os, queue, struct, subprocess, sys, tempfile, threading
import numpy as np
import fitz

HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
PS1 = os.path.join(HERE, "ocr.ps1")
MAX_DIM = 2500


def _save_bmp(pix, path):
    """압축하지 않은 BMP로 저장한다 (PNG 압축보다 훨씬 빠르다)."""
    w, h = pix.w, pix.h
    a = np.frombuffer(pix.samples, np.uint8).reshape(h, w, pix.n)[::-1, :, 2::-1]      # 아래 줄부터, BGR
    row = (w * 3 + 3) & ~3
    buf = np.zeros((h, row), np.uint8); buf[:, :w * 3] = a.reshape(h, w * 3)
    hdr = struct.pack("<2sIHHI", b"BM", 54 + buf.size, 0, 0, 54) + \
        struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, buf.size, 2835, 2835, 0, 0)
    with open(path, "wb") as f:
        f.write(hdr); f.write(buf.tobytes())


def _run(paths):
    lst = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
    lst.write("\n".join(paths)); lst.close()
    try:
        data = WORKER.run(lst.name)
        if data is not None:
            if data.get("error") == "no-ocr-language":
                raise RuntimeError("이 PC에 Windows 한국어 글자 인식(OCR) 언어가 설치되어 있지 않습니다.")
            return data["pages"]
        flags = 0x08000000 if os.name == "nt" else 0            # 창을 띄우지 않는다
        # 창 없는 설치본에서는 입력을 비워 두지 않으면 PowerShell이 입력을 기다리며 멈춘다
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", PS1,
                            "-ListFile", lst.name],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=180, creationflags=flags)
        out = r.stdout.decode("utf-8", "replace").strip()
        if not out:
            raise RuntimeError("글자 인식을 실행하지 못했습니다. " + r.stderr.decode("utf-8", "replace")[:200])
        data = json.loads(out[out.find("{"):])
        if data.get("error") == "no-ocr-language":
            raise RuntimeError("이 PC에 Windows 한국어 글자 인식(OCR) 언어가 설치되어 있지 않습니다.")
        return data["pages"]
    finally:
        os.unlink(lst.name)


def ocr_pages(pages):
    """pages: fitz.Page 목록 -> 페이지마다 [{text, bbox, words:[(text, rect)]}] (PDF 좌표, 화면 기준)."""
    tmp = tempfile.mkdtemp(prefix="pdfocr_")
    paths, scales = [], []
    try:
        for k, pg in enumerate(pages):
            r = pg.rect
            zoom = min(MAX_DIM / max(r.width, r.height), 300 / 72)
            pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            p = os.path.join(tmp, f"p{k}.bmp"); _save_bmp(pix, p)
            paths.append(p); scales.append(zoom)
        res = _run(paths)
        out = []
        for page_res, z, pg in zip(res, scales, pages):
            dm = pg.derotation_matrix if pg.rotation else None
            lines = []
            for ln in page_res.get("lines") or []:
                words = [(w[0], fitz.Rect(w[1] / z, w[2] / z, (w[1] + w[3]) / z, (w[2] + w[4]) / z)) for w in ln["w"]]
                if dm is not None:                                # 회전된 페이지: 화면 좌표를 PDF 내부 좌표로
                    words = [(t, fitz.Rect(r * dm).normalize()) for t, r in words]
                if not words:
                    continue
                bbox = fitz.Rect(words[0][1])
                for _, wr in words[1:]:
                    bbox |= wr
                lines.append(dict(text=ln["t"], bbox=bbox, words=words))
            out.append(lines)
        return out
    finally:
        for f in os.listdir(tmp):
            os.unlink(os.path.join(tmp, f))
        os.rmdir(tmp)


# ------------------------------------------------------------------ 상주 인식기
# PowerShell을 띄우는 데만 약 1초가 걸리므로 한 번 띄워 두고 계속 쓴다. 문제가 생기면 한 번씩 실행하는 방식으로 돌아간다.
class _Worker:
    def __init__(self):
        self.lock = threading.Lock(); self.p = None; self.q = None; self.fails = 0

    def _read(self, timeout):
        line = self.q.get(timeout=timeout)
        if line is None:
            raise RuntimeError("인식기가 끝났습니다.")
        s = line.decode("utf-8", "replace")
        return json.loads(s[s.find("{"):])

    def _start(self):
        flags = 0x08000000 if os.name == "nt" else 0
        self.p = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", PS1, "-Serve"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags)
        self.q = q = queue.Queue(); out = self.p.stdout

        def pump():
            for line in iter(out.readline, b""):
                q.put(line)
            q.put(None)
        threading.Thread(target=pump, daemon=True).start()
        first = self._read(90)
        if not (first.get("ready") or first.get("error") == "no-ocr-language"):
            raise RuntimeError("인식기 시작 실패")

    def stop(self):
        p, self.p = self.p, None
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass

    def ensure(self):
        with self.lock:
            if self.fails < 2 and (self.p is None or self.p.poll() is not None):
                try:
                    self._start()
                except Exception:
                    self.fails += 1; self.stop()

    def run(self, list_path):
        """결과(dict) 또는 쓸 수 없으면 None."""
        with self.lock:
            if self.fails >= 2:
                return None
            try:
                if self.p is None or self.p.poll() is not None:
                    self._start()
                self.p.stdin.write((list_path + "\n").encode("utf-8")); self.p.stdin.flush()
                data = self._read(180)
                if "pages" not in data and data.get("error") != "no-ocr-language":
                    raise RuntimeError(str(data.get("error")))
                return data
            except Exception:
                self.fails += 1; self.stop()
                return None


WORKER = _Worker()
atexit.register(WORKER.stop)


def warm():
    """인식기를 미리 띄워 둔다 (프로그램을 켠 뒤 뒤에서 한 번)."""
    WORKER.ensure()


# ------------------------------------------------------------------ 사용자 사전 (잘못 읽은 글자 -> 바른 글자)
_DICT = {"key": None, "items": []}


def clean_dict(items):
    """빈 항목·너무 긴 항목·같은 글자를 빼고, 같은 '잘못 읽은 글자'는 마지막 것만 남긴다."""
    out = {}
    for it in items or []:
        if not isinstance(it, dict):
            continue
        w = str(it.get("wrong", "")).strip(); r = str(it.get("right", "")).strip()
        if not w or len(w) > 100 or len(r) > 100 or w == r:
            continue
        out.pop(w, None); out[w] = r
    return [dict(wrong=w, right=r) for w, r in list(out.items())[-2000:]]


def load_dict(path):
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return []
    if _DICT["key"] != key:
        try:
            with open(path, encoding="utf-8") as f:
                items = clean_dict(json.load(f).get("items"))
        except (OSError, ValueError, AttributeError):
            items = []
        _DICT.update(key=key, items=items)
    return list(_DICT["items"])


def save_dict(path, items):
    items = clean_dict(items)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"items": items}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    _DICT["key"] = None
    return items


def fix_text(text, items):
    for it in sorted(items, key=lambda x: -len(x["wrong"])):          # 긴 것부터 바꾼다
        if it["wrong"] in text:
            text = text.replace(it["wrong"], it["right"])
    return text


def apply_dict(pages, items):
    """ocr_pages 결과(페이지별 줄 목록)에 사전을 적용한다. 단어 수가 그대로면 단어 글자도 맞춘다. 바뀐 줄 수를 돌려준다."""
    if not items:
        return 0
    n = 0
    for lines in pages:
        for ln in lines:
            new = fix_text(ln["text"], items)
            if new == ln["text"]:
                continue
            toks = new.split()
            if len(toks) == len(ln["words"]):
                ln["words"] = [(t, r) for t, (_, r) in zip(toks, ln["words"])]
            else:
                ln["words"] = [(fix_text(t, items), r) for t, r in ln["words"]]
            ln["text"] = new; n += 1
    return n


def learn(old, new):
    """사용자가 고친 줄에서 바뀐 단어 짝을 뽑는다 (예: 편더먼!탈 -> 펀더멘탈). 한 번에 3단어 넘게 바뀐 곳은 내용 수정으로 보고 뺀다."""
    a, b = old.split(), new.split()
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "replace" or i2 - i1 > 3 or j2 - j1 > 3:
            continue
        w, r = " ".join(a[i1:i2]), " ".join(b[j1:j2])
        if w != r and len(w) <= 60 and len(r) <= 60:
            out.append(dict(wrong=w, right=r))
    return out[:5]


def read_dict_file(path):
    """사전 파일을 읽는다. JSON({"items": [...]} 또는 목록), 또는 한 줄에 '잘못 읽은 글자<탭/쉼표/→>바른 글자'인 CSV·텍스트."""
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp949"):
        try:
            text = raw.decode(enc); break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("파일 글자 인코딩을 읽지 못했습니다 (UTF-8 또는 한글 Windows 형식만 됩니다).")
    if path.lower().endswith(".json") or text.lstrip().startswith(("{", "[")):
        try:
            data = json.loads(text)
        except ValueError:
            raise ValueError("사전 파일 형식이 올바르지 않습니다 (JSON).") from None
        items = data.get("items") if isinstance(data, dict) else data
        return clean_dict(items if isinstance(items, list) else [])
    import csv, io as _io
    out = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        for sep in ("\t", "→", "->"):
            if sep in line:
                w, r = line.split(sep, 1); break
        else:
            row = next(csv.reader(_io.StringIO(line)), [])
            if len(row) < 2:
                continue
            w, r = row[0], row[1]
        if w.strip() in ("잘못 읽은 글자", "wrong"):                 # 머리글 줄
            continue
        out.append(dict(wrong=w.strip(), right=r.strip()))
    return clean_dict(out)


def write_dict_file(path, items):
    """JSON(기본), CSV(엑셀용), TXT(탭 구분)로 내보낸다."""
    low = path.lower()
    if low.endswith(".csv"):
        import csv
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f); w.writerow(["잘못 읽은 글자", "바른 글자"])
            for it in items:
                w.writerow([it["wrong"], it["right"]])
    elif low.endswith(".txt"):
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write("# 사내 PDF 편집기 OCR 사전 - 한 줄에 '잘못 읽은 글자<탭>바른 글자'\n")
            for it in items:
                f.write(f"{it['wrong']}\t{it['right']}\n")
    else:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"items": items}, f, ensure_ascii=False, indent=1)


def merge_dict(old, new):
    """가져온 항목을 합친다. 같은 '잘못 읽은 글자'는 가져온 쪽으로 바꾼다. (결과, 새로, 바뀜, 같음)"""
    have = {it["wrong"]: it["right"] for it in old}
    added = sum(1 for it in new if it["wrong"] not in have)
    changed = sum(1 for it in new if it["wrong"] in have and have[it["wrong"]] != it["right"])
    return clean_dict(old + new), added, changed, len(new) - added - changed

