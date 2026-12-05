# In-house PDF Editor

**A local-first Windows PDF editor that removes and rewrites content without leaving traces.** Built for the day-to-day document work of a Korean education and publishing company, where client PDFs must never leave the PC.

- **Trace-free erase:** select an area and delete it. Background colours and patterns are rebuilt from the surroundings, not covered with a white box.
- **Edit text, even inside scans:** click a line to rewrite or delete it. Text inside images is read with Windows OCR and becomes editable, with a user OCR dictionary for words it often gets wrong.
- **Find the same mark everywhere:** box a logo or watermark once, review the matches across all pages, and remove them while nearby text and lines stay intact.
- **Batch jobs:** run erase, find and replace, page deletion, watermarking, OCR (searchable PDF), compression and AES-256 encryption across many files, and save named presets.
- **Page tools and safe saving:** reorder, rotate, insert and split pages. Saves a `_편집` (edited) copy by default, backs up before overwriting, and keeps 30 undo steps.
- **Speed work:** from v2.1 to v2.3, erasing a paragraph went from 4.4 s to 0.6 s and finding a repeated mark across 52 pages from 8.4 s to 1.9 s.

**Stack:** Python (PyMuPDF, numpy, Pillow), a local HTTP server, a single-page UI in an Edge app window, and the built-in Windows OCR. Nothing is uploaded.

**License:** AGPL-3.0, because PDF processing uses PyMuPDF (AGPL-3.0). The UI text and the detailed guide below are in Korean.

---

# 사내 PDF 편집기 (2.9)

PDF에서 글자·표시를 흔적 없이 지우고, 글자를 고치고, 이미지·주석·워터마크를 넣고, 페이지를 편집하는 사내용으로 만든 프로그램입니다.
파일은 PC 밖으로 나가지 않습니다.

## 실행

Windows 10/11에서 Python 3.12와 PyMuPDF, Pillow, numpy를 설치한 뒤 app/run_app.pyw를 실행합니다. 화면은 Microsoft Edge 앱 창으로 열리고, 그림 속 글자 인식은 Windows 기본 OCR(한국어 언어 팩)을 씁니다. installer/는 회사에서 직원 PC에 배포할 때 쓰던 설치 스크립트입니다.

PDF 처리에는 PyMuPDF(AGPL-3.0)를 사용합니다.

## 도구

| 도구 | 사용법 |
|---|---|
| 지우기 (E) | 지울 부분을 끌어 고른 뒤 Delete. 배경색·무늬는 주변에 맞춰 살립니다. |
| 같은 위치 모두 지우기 | 머리말·바닥글처럼 여러 페이지 같은 자리를 한 번에 지웁니다. |
| 같은 표시 찾기 | 로고·워터마크를 상자로 고른 뒤 찾기. 후보를 확인하고 지웁니다. 옆 글자·선은 남습니다. |
| 글자 (T) | 줄을 눌러 고치거나 지웁니다. 그림 속 글자(점선 줄)도 자동으로 읽어 고칠 수 있습니다. 빈 곳을 누르면 새 글자를 넣습니다. |
| 찾아 바꾸기 (Ctrl+F) | 문서 전체에서 글자를 찾아 한 번에 바꿉니다. 띄어쓰기가 조금 달라도 찾고, 결과 목록에서 바꿀 곳만 고릅니다. |
| 같은 자리 일괄 수정 | 글자 도구로 바닥글·머리말 줄을 누른 뒤 "다른 페이지도 함께 바꾸기"를 켜고 적용합니다. |
| 쪽번호 다시 매기기 | 글자 도구로 쪽번호를 누르면 오른쪽에 나옵니다. |
| 이미지 (I) | 이미지를 고른 뒤 넣을 자리를 끕니다. 투명 PNG 도장·서명이 자연스럽습니다. |
| 주석 (A) | 형광펜·밑줄·취소선·사각형·메모. PDF 표준 주석이라 다른 프로그램에서도 보입니다. |
| 문서 도구 (선택 V) | 용량 줄이기(보통·강하게), 워터마크, 검색 가능하게 만들기(글자 인식) |
| 여러 파일 | 상단 “여러 파일”에서 PDF를 여러 개 고르고 같은 표시 지우기·같은 위치 지우기·찾아 바꾸기·페이지 삭제·워터마크·검색 가능하게 만들기·용량 줄이기를 한 번에 합니다. 원본은 그대로 두고 “_편집” 사본이나 합본 한 파일로 저장하며, 암호도 걸 수 있습니다. 같은 표시·같은 위치 지우기는 지금 연 문서에서 지우기 도구로 상자를 먼저 고릅니다. 자주 쓰는 작업은 “지금 설정 저장”으로 이름 붙여 두면 지울 상자·표시 모양까지 저장되어, 다음에는 문서를 열지 않고 설정만 골라 처리합니다. 설정 내보내기·가져오기로 다른 PC에 옮깁니다. |
| OCR 사전 | 그림 속 글자 인식이 자주 틀리는 글자를 바른 글자로 등록합니다. 그림 속 글자 줄, 검색 가능하게 만들기, 일괄 처리에 자동으로 적용됩니다. 그림 속 글자를 고칠 때 “고친 단어를 OCR 사전에 기억”을 켜면 바로 등록됩니다. 사전 창의 내보내기·가져오기로 다른 사람과 나눕니다(JSON, 엑셀용 CSV, 탭 구분 텍스트). |
| 페이지 | 끌어서 순서 변경, 삭제·회전·교환·복제·빈 페이지·PDF 끼워 넣기·따로 저장 |

## 저장

- 저장(Ctrl+S): 같은 폴더에 "_편집" 사본. 원본은 그대로입니다.
- 원본에 덮어쓰기: 원본을 %LOCALAPPDATA%\InhousePDFEditor\backup 에 먼저 보관합니다.
- 암호 걸어 저장: 열 때 암호를 묻는 "_암호" 사본을 만듭니다 (AES-256).
- 실행 취소는 최근 30단계입니다. 최근 기록은 메모리에 두어 바로 되돌리고, 오래된 기록은 임시 폴더에 둡니다. 작업 중 오류가 나면 문서는 작업 직전 상태로 돌아갑니다.
- 편집한 그림은 원본과 비슷한 품질로 압축해 두므로 편집 중에도 문서가 가볍습니다. 편집하는 동안에는 원래 화소를 기억해 같은 그림을 여러 번 지워도 화질이 거의 떨어지지 않습니다.
- 가로로 스캔해 회전 정보가 있는 페이지도 보이는 모습 그대로 편집합니다.

## v2.2·v2.3에서 빨라진 점

| 작업 | v2.1 | v2.3 |
|---|---|---|
| 문단 지우기 | 4.4초 | 0.6초 |
| 그림 속 글자 고치기 | 4.5초 | 0.6초 |
| 같은 표시 찾기 (52쪽) | 8.4초 | 1.9초 |
| 같은 표시 42곳 지우기 | 26.4초 | 5.0초 |
| 그림 속 글자 첫 인식 (새 페이지) | 1.3초 | 0.5초 |
| 실행 취소 / 다시 실행 | 1.1초 | 0.1초 |
| 사본 저장 | 2.4초 | 0.2초 |
| 창을 닫은 뒤 프로그램 종료 | 약 25초 | 약 2초 |

- 편집한 페이지의 썸네일만 다시 그리고, 앞뒤 페이지는 미리 불러와 페이지를 넘기면 바로 보입니다.
- 창(Edge)은 확장 기능·업데이트 확인·백그라운드 통신을 끈 가벼운 설정으로 엽니다.
- 그림 속 글자 인식기는 프로그램을 켤 때 미리 띄워 두고 계속 씁니다.
- 같은 표시 찾기는 절반 해상도로 후보를 고른 뒤 후보 둘레만 원래 해상도로 확인합니다. 전체 페이지에서 찾기는 쪽당 약 2초에서 0.3초로 줄었습니다.

## v2.6에서 더한 점

- 일괄 처리 설정 내보내기·가져오기: 저장한 설정 전체를 지울 상자·표시 모양까지 파일 하나로 내보내고, 다른 PC에서 가져와 합칩니다. 이름이 같은 설정은 가져온 내용으로 바뀌고, 암호는 담지 않습니다.

## v2.5에서 더한 점

- OCR 사전 가져오기·내보내기: 가져오면 지금 사전에 합치고, 같은 항목은 가져온 내용으로 바뀝니다.
- 일괄 처리 설정 저장: 작업 선택과 지울 상자·표시 모양을 이름 붙여 저장하고 불러옵니다. 암호와 파일 목록은 저장하지 않습니다.

## v2.4에서 더한 점

- 여러 파일 일괄 처리와 OCR 사용자 사전을 더했습니다(위 도구 표 참고).
- 페이지 순서 바꾸기·교환 중 드물게 프로그램이 꺼지던 문제를 고쳤습니다. PDF 라이브러리의 결함을 피하도록 한 쪽씩 옮기는 방식으로 바꿨습니다.

## 알려진 한계

- 그림 속 글자 인식은 가끔 틀립니다(예: 펀더멘탈 → 편더먼!탈). 고칠 때 입력칸에서 바로잡으세요. 자주 틀리는 글자는 OCR 사전에 등록하면 다음부터 자동으로 바로잡습니다.
- 그림 속 글자를 고치면 원래 글꼴과 가장 비슷한 Windows 글꼴로 다시 씁니다. 특수 글꼴은 조금 달라 보일 수 있습니다.
- 지운 자리는 보통 크기에서는 티가 나지 않지만 3배 이상 확대하면 옅은 흔적이 보일 수 있습니다.
- 격자 배경 위 표시는 같은 표시 찾기 점수가 낮게 나와 "확인 필요"로 표시됩니다.
- 일괄 처리의 같은 표시 지우기는 일치 80점 이상인 곳만 자동으로 지웁니다. 덜 닮은 표시는 파일을 열어 같은 표시 찾기로 확인하세요.
- OCR 사전과 일괄 처리 설정은 PC마다 따로 저장됩니다(%LOCALAPPDATA%\InhousePDFEditor). 사전과 설정 모두 내보내기·가져오기로 다른 PC와 나눕니다.

## v2.8 인쇄 · 프린터 속성

- 상단 인쇄 또는 Ctrl+P를 누르면 Windows 인쇄 대화상자가 바로 열립니다. 별도 PDF 뷰어는 열리지 않습니다.
- 프린터 이름을 선택하고 오른쪽 속성 버튼을 누르면 해당 프린터의 설정창이 열립니다. 용지·방향·양면·컬러 등 표시되는 항목은 프린터 드라이버에 따라 다릅니다.
- 모두 또는 시작~끝 페이지 범위와 매수를 고른 뒤 확인을 누릅니다. 한 쪽만 인쇄하려면 시작과 끝에 같은 번호를 넣으세요. 매수·부 단위 출력은 드라이버가 지원할 때 사용할 수 있습니다.
- 저장하지 않은 편집도 포함합니다. 입력 중인 글자는 먼저 적용하거나 취소해 주세요. 원본 파일과 실행 취소 기록은 바뀌지 않습니다.
- 페이지는 프린터의 인쇄 가능 영역에 맞춰 가운데 놓고, 필요한 경우 자동 회전합니다. 출력은 한 쪽씩 최대 300dpi 이미지로 처리하며 큰 용지는 메모리 제한에 따라 해상도가 낮아질 수 있습니다. 저장하는 PDF 품질은 바뀌지 않습니다.
- PDF 파일로 시험하려면 Microsoft Print to PDF를 선택하세요. 인쇄 확인 뒤 저장 위치를 고를 수 있습니다.
- 완료 안내는 Windows 인쇄 대기열에 전달됐다는 뜻입니다. 실제 출력 여부·용지 부족·오프라인 상태는 프린터에서 확인하세요. 취소하려면 Windows 인쇄 창에서 취소를 누릅니다. 이미 전달된 작업은 Windows 인쇄 대기열에서 취소합니다.
- 앱 화면을 표시하는 기존 구조는 유지되지만, 인쇄에는 Edge/Acrobat PDF 뷰어를 사용하지 않습니다.


## v2.9 글자 수정 개선

- 일반 PDF 글자는 문서에 저장된 글꼴·크기·색·기준선 위치를 기본으로 사용합니다. 글꼴과 크기를 오른쪽 편집창에서 직접 바꿀 수 있습니다. 서로 다른 서식의 글자는 나누어 선택합니다.
- 원래 글꼴을 사용할 수 없으면 대체 사실을 표시합니다. 부분 포함 글꼴에 없는 새 글자는 다른 글꼴을 선택하도록 안내하며 깨진 글자로 넣지 않습니다.
- 영역 안에 맞추기는 기본으로 켜져 있습니다. 표 테두리를 인식하면 셀 안에, 인식하지 못하면 원래 줄 폭 안에 맞춥니다. 넘칠 때만 크기를 줄입니다. 적용한 크기는 하단에 표시합니다.
- Shift+Enter로 줄을 나눌 수 있습니다. 다음 줄이나 표 경계를 넘거나 지나치게 작아지는 내용은 적용하지 않고 안내합니다. 자동 줄바꿈 기능은 아닙니다.
- 스캔·그림·윤곽선 글자의 원래 글꼴 정보는 없을 수 있어 추정값을 사용합니다. 글꼴·크기는 직접 바꿀 수 있습니다.
- 실제 종이 출력·양면·컬러 인쇄는 기존 사용자 지시에 따라 추가 시험하지 않았습니다.
