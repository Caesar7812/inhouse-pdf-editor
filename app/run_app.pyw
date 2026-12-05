"""사내 PDF 편집기 실행 파일. 창(Edge 앱 모드)을 닫으면 프로그램도 끝난다.
사용: pythonw run_app.pyw [열 PDF 경로]"""
import os, subprocess, sys, threading, time, webbrowser

APP_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, APP_DIR)
import server  # noqa: E402


def find_edge():
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")
            if os.path.exists(p):
                return p
    return None


def selftest():
    """설치본 점검: 글자 인식·지우기·저장이 이 PC에서 되는지 확인하고 log.txt에 남긴다."""
    import tempfile, fitz, engine as E, ocr
    try:
        doc = fitz.open(); pg = doc.new_page(width=400, height=200)
        pg.draw_rect(pg.rect, color=None, fill=(0.1, 0.15, 0.3))
        ff = E._font("malgun.ttf"); pg.insert_font(fontname="k", fontfile=ff)
        pg.insert_text((30, 100), "사내 PDF 편집기 점검", fontname="k", fontsize=24, color=(1, 1, 1))
        png = pg.get_pixmap(dpi=150).tobytes("png")
        d2 = fitz.open(); p2 = d2.new_page(width=400, height=200); p2.insert_image(p2.rect, stream=png)
        lines = ocr.ocr_pages([p2])[0]
        rep = E.erase(p2, fitz.Rect(20, 70, 380, 110))
        out = os.path.join(tempfile.gettempdir(), "inhousepdf_selftest.pdf"); E.save_pdf(d2, out)
        server.log(f"selftest ok ocr={[l['text'] for l in lines]} erase={[r[0] for r in rep]} saved={os.path.getsize(out)}")
    except Exception as e:  # noqa
        import traceback
        server.log("selftest FAILED " + traceback.format_exc())


def main():
    if "--selftest" in sys.argv:
        return selftest()
    httpd, url = server.start()
    if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
        try:
            server.api("open", {}, {"path": os.path.abspath(sys.argv[1])})
        except Exception as e:  # noqa
            server.log(f"start open failed {e}")
    edge = find_edge()
    if edge:
        profile = os.path.join(server.DATA_DIR, "window")
        # 창 하나만 쓰는 가벼운 설정: 확장·업데이트 확인·백그라운드 통신을 끄고, 최소화해도 신호가 멈추지 않게 한다
        proc = subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1440,920",
                                 "--no-first-run", "--no-default-browser-check", "--disable-sync",
                                 "--disable-extensions", "--disable-component-update", "--disable-background-networking",
                                 "--disable-default-apps", "--no-pings", "--disable-breakpad",
                                 "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                                 "--disable-features=Translate,SpareRendererForSitePerProcess"], close_fds=True)
    else:
        proc = None
        webbrowser.open(url)
    server.log(f"started v{server.VERSION} {url.split('?')[0]}")
    threading.Thread(target=_warm, daemon=True).start()
    server.wait_until_closed(httpd, proc)


def _warm():
    """글자 고치기에 쓰는 글꼴을 뒤에서 미리 준비한다 (첫 글자 수정이 빨라진다)."""
    time.sleep(3)
    import engine as E, ocr
    E.warm_fonts()
    ocr.warm()


if __name__ == "__main__":
    main()
