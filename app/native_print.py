"""Windows 인쇄 대화상자와 GDI 출력. PDF 뷰어/외부 실행 파일 불필요.

프린터 드라이버가 속성·용지·양면·컬러·매수·부 단위 출력을 처리한다.
문서는 한 쪽씩 300dpi로 렌더링하며, 큰 용지는 16M 화소로 제한한다.
"""
import ctypes as C
from ctypes import wintypes as W
import math

import fitz
from PIL import Image

PD_PAGENUMS = 0x2
PD_NOSELECTION = 0x4
PD_RETURNDC = 0x100
PD_ENABLEPRINTHOOK = 0x1000
PD_USEDEVMODECOPIESANDCOLLATE = 0x40000
PD_HIDEPRINTTOFILE = 0x100000


class PRINTDLG(C.Structure):
    # commdlg.h uses the normal ABI on Win64, packed ABI on Win32.
    if C.sizeof(C.c_void_p) == 4:
        _pack_ = 1
    _fields_ = [('lStructSize', W.DWORD), ('hwndOwner', W.HWND),
                ('hDevMode', W.HGLOBAL), ('hDevNames', W.HGLOBAL), ('hDC', W.HDC),
                ('Flags', W.DWORD), ('nFromPage', W.WORD), ('nToPage', W.WORD),
                ('nMinPage', W.WORD), ('nMaxPage', W.WORD), ('nCopies', W.WORD),
                ('hInstance', W.HINSTANCE), ('lCustData', C.c_ssize_t),
                ('lpfnPrintHook', C.c_void_p), ('lpfnSetupHook', C.c_void_p),
                ('lpPrintTemplateName', W.LPCWSTR), ('lpSetupTemplateName', W.LPCWSTR),
                ('hPrintTemplate', W.HGLOBAL), ('hSetupTemplate', W.HGLOBAL)]


class DOCINFO(C.Structure):
    _fields_ = [('cbSize', C.c_int), ('lpszDocName', W.LPCWSTR),
                ('lpszOutput', W.LPCWSTR), ('lpszDatatype', W.LPCWSTR), ('fwType', W.DWORD)]


class BITMAPINFOHEADER(C.Structure):
    _fields_ = [('biSize', W.DWORD), ('biWidth', W.LONG), ('biHeight', W.LONG),
                ('biPlanes', W.WORD), ('biBitCount', W.WORD), ('biCompression', W.DWORD),
                ('biSizeImage', W.DWORD), ('biXPelsPerMeter', W.LONG),
                ('biYPelsPerMeter', W.LONG), ('biClrUsed', W.DWORD), ('biClrImportant', W.DWORD)]


def page_indices(flags, start, end, count):
    if not 1 <= count <= 65535:
        raise ValueError('인쇄는 1~65,535쪽 문서에서 사용할 수 있습니다.')
    if flags & PD_PAGENUMS:
        if not 1 <= start <= end <= count:
            raise ValueError('인쇄 페이지 범위를 확인해 주세요.')
        return range(start - 1, end)
    return range(count)


def fit_page(pw, ph, width, height, dpi_x, dpi_y):
    """인쇄 가능 영역에 맞춤·가운데 배치·자동 회전. 비정방 DPI도 고려한다."""
    if min(pw, ph, width, height, dpi_x, dpi_y) <= 0:
        raise ValueError('프린터 용지 크기 또는 해상도를 읽지 못했습니다.')
    aw, ah = width / dpi_x * 72, height / dpi_y * 72
    scale = min(aw / pw, ah / ph)
    rotated = min(aw / ph, ah / pw)
    angle = 90 if rotated > scale * 1.001 else 0
    if angle:
        pw, ph, scale = ph, pw, rotated
    w = max(1, min(width, round(pw * scale * dpi_x / 72)))
    h = max(1, min(height, round(ph * scale * dpi_y / 72)))
    return (width - w) // 2, (height - h) // 2, w, h, angle


class WindowsPrinter:
    def __init__(self):
        self.dialogs = C.WinDLL('comdlg32', use_last_error=True)
        self.gdi = C.WinDLL('gdi32', use_last_error=True)
        self.kernel = C.WinDLL('kernel32', use_last_error=True)
        self.user = C.WinDLL('user32', use_last_error=True)
        self._bind(self.dialogs, 'PrintDlgW', W.BOOL, C.POINTER(PRINTDLG))
        self._bind(self.dialogs, 'CommDlgExtendedError', W.DWORD)
        self._bind(self.kernel, 'GlobalFree', W.HGLOBAL, W.HGLOBAL)
        self._bind(self.user, 'GetAncestor', W.HWND, W.HWND, W.UINT)
        self._bind(self.user, 'SetWindowTextW', W.BOOL, W.HWND, W.LPCWSTR)
        self._bind(self.gdi, 'GetDeviceCaps', C.c_int, W.HDC, C.c_int)
        self._bind(self.gdi, 'StartDocW', C.c_int, W.HDC, C.POINTER(DOCINFO))
        for fn in ('StartPage', 'EndPage', 'EndDoc', 'AbortDoc', 'DeleteDC'):
            self._bind(self.gdi, fn, C.c_int, W.HDC)
        self._bind(self.gdi, 'SetStretchBltMode', C.c_int, W.HDC, C.c_int)
        self._bind(self.gdi, 'StretchDIBits', C.c_int, W.HDC, *([C.c_int] * 8),
                   C.c_void_p, C.POINTER(BITMAPINFOHEADER), W.UINT, W.DWORD)

    @staticmethod
    def _bind(lib, name, result, *args):
        f = getattr(lib, name); f.restype = result; f.argtypes = args

    def release(self, pd):
        if pd.hDC:
            self.gdi.DeleteDC(pd.hDC)
        for handle in (pd.hDevMode, pd.hDevNames):
            if handle:
                self.kernel.GlobalFree(handle)

    def choose(self, count, current, owner):
        page_indices(0, 1, count, count)
        pd = PRINTDLG()
        pd.lStructSize = C.sizeof(pd)
        pd.hwndOwner = self.user.GetAncestor(owner, 2) if owner else None
        pd.Flags = PD_RETURNDC | PD_NOSELECTION | PD_USEDEVMODECOPIESANDCOLLATE | PD_HIDEPRINTTOFILE | PD_ENABLEPRINTHOOK
        # 공식 PrintDlg 훅으로 앱 제목을 표시한다. 시스템 설정은 변경하지 않는다.
        hook_type = C.WINFUNCTYPE(C.c_size_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
        def init_dialog(hwnd, msg, wp, lp):
            if msg == 0x110:  # WM_INITDIALOG
                self.user.SetWindowTextW(hwnd, '사내 PDF 편집기 - 인쇄')
            return 0
        hook = hook_type(init_dialog)  # PrintDlgW가 끝날 때까지 콜백 수명 유지
        pd.lpfnPrintHook = C.cast(hook, C.c_void_p)
        pd.nMinPage, pd.nMaxPage = 1, count
        pd.nFromPage = pd.nToPage = max(1, min(count, current + 1))
        pd.nCopies = 1
        if not self.dialogs.PrintDlgW(C.byref(pd)):
            error = self.dialogs.CommDlgExtendedError()
            self.release(pd)
            if error:
                raise RuntimeError(f'인쇄 창을 열지 못했습니다 (Windows {error:#x}). 설치된 프린터를 확인해 주세요.')
            return None
        return pd

    def draw(self, hdc, page):
        width, height, dx, dy = [self.gdi.GetDeviceCaps(hdc, n) for n in (8, 10, 88, 90)]
        x, y, w, h, angle = fit_page(page.rect.width, page.rect.height, width, height, dx, dy)
        pw, ph = (page.rect.height, page.rect.width) if angle else (page.rect.width, page.rect.height)
        # 최종 출력 크기 기준 300dpi, 프린터 해상도/큰 용지 메모리 상한 적용.
        zoom = min(w / dx * 300 / pw, h / dy * 300 / ph, w / pw, h / ph,
                   math.sqrt(16_000_000 / (pw * ph)))
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom).prerotate(angle), colorspace=fitz.csRGB, alpha=False)
        im = Image.frombytes('RGB', (pix.width, pix.height), pix.samples)
        bits = im.tobytes('raw', 'BGRX')
        bmi = BITMAPINFOHEADER(C.sizeof(BITMAPINFOHEADER), pix.width, -pix.height, 1, 32, 0,
                               len(bits), 0, 0, 0, 0)
        self.gdi.SetStretchBltMode(hdc, 4)  # HALFTONE
        result = self.gdi.StretchDIBits(hdc, x, y, w, h, 0, 0, pix.width, pix.height,
                                      bits, C.byref(bmi), 0, 0x00CC0020)
        if result in (0, -1):
            raise RuntimeError('프린터에 페이지 그림을 전달하지 못했습니다.')

    def submit(self, hdc, doc, pages, name, output=None):
        info = DOCINFO(C.sizeof(DOCINFO), name, output, None, 0)
        C.set_last_error(0)
        job_id = self.gdi.StartDocW(hdc, C.byref(info))
        if job_id <= 0:
            # ERROR_CANCELLED: PDF 프린터 저장창에서 취소한 경우.
            if C.get_last_error() == 1223:
                return {'cancel': True}
            raise RuntimeError('인쇄 작업을 시작하지 못했습니다. 프린터 연결과 저장 위치를 확인해 주세요.')
        try:
            for i in pages:
                if self.gdi.StartPage(hdc) <= 0:
                    raise RuntimeError('인쇄 페이지를 시작하지 못했습니다.')
                self.draw(hdc, doc[i])
                if self.gdi.EndPage(hdc) <= 0:
                    raise RuntimeError('인쇄 페이지를 전달하지 못했습니다.')
            if self.gdi.EndDoc(hdc) <= 0:
                raise RuntimeError('인쇄 작업을 마무리하지 못했습니다.')
        except Exception:
            self.gdi.AbortDoc(hdc)
            raise
        return {'submitted': True, 'pages': len(pages), 'job_id': job_id}


def print_document(data, name, current=0, owner=0):
    printer = WindowsPrinter()
    with fitz.open('pdf', data) as doc:
        pd = printer.choose(len(doc), current, owner)
        if pd is None:
            return {'cancel': True}
        try:
            pages = page_indices(pd.Flags, pd.nFromPage, pd.nToPage, len(doc))
            # PD_USEDEVMODECOPIESANDCOLLATE: 매수/정렬은 반환된 DC의 드라이버가 처리.
            # 여기서 다시 복제하면 이중으로 출력된다.
            return printer.submit(pd.hDC, doc, pages, name)
        finally:
            printer.release(pd)
