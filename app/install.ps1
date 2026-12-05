# 사내 PDF 편집기 설치: 프로그램을 %LOCALAPPDATA%\InhousePDFEditor\app 에 복사하고
# 바탕화면·시작 메뉴 바로가기와 '보내기' 메뉴 항목을 만든다. 필요: Python 3.10 이상 + PyMuPDF, numpy.
param([switch]$Uninstall)
$ErrorActionPreference = 'Stop'
$src = Split-Path -Parent $MyInvocation.MyCommand.Path
$dest = Join-Path $env:LOCALAPPDATA 'InhousePDFEditor\app'
$name = '사내 PDF 편집기'
$shell = New-Object -ComObject WScript.Shell
$links = @(
  (Join-Path ([Environment]::GetFolderPath('Desktop')) "$name.lnk"),
  (Join-Path ([Environment]::GetFolderPath('Programs')) "$name.lnk"),
  (Join-Path ([Environment]::GetFolderPath('SendTo')) "$name.lnk")
)
if ($Uninstall) {
  foreach ($l in $links) { if (Test-Path -LiteralPath $l) { Remove-Item -LiteralPath $l } }
  if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse }
  Write-Host '삭제했습니다. 백업 폴더(%LOCALAPPDATA%\InhousePDFEditor\backup)는 남겨 두었습니다.'
  exit 0
}
$pyw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pyw) { throw 'pythonw.exe를 찾지 못했습니다. Python을 먼저 설치하세요.' }
& ($pyw -replace 'pythonw.exe$','python.exe') -c "import fitz, numpy" 2>$null
if ($LASTEXITCODE -ne 0) { throw 'PyMuPDF 또는 numpy가 없습니다: python -m pip install pymupdf numpy' }
New-Item -ItemType Directory -Force -Path $dest | Out-Null
Copy-Item -Path (Join-Path $src '*') -Destination $dest -Recurse -Force -Exclude '__pycache__'
foreach ($l in $links) {
  $s = $shell.CreateShortcut($l)
  $s.TargetPath = $pyw
  $s.Arguments = '"' + (Join-Path $dest 'run_app.pyw') + '"'
  $s.WorkingDirectory = $dest
  $s.Description = 'PDF 지우기·글자 고치기·페이지 편집'
  $s.Save()
}
Write-Host "설치했습니다: $dest"
Write-Host '바탕화면·시작 메뉴 바로가기와 [보내기] 메뉴에 추가했습니다. PDF를 오른쪽 클릭 > 보내기 > 사내 PDF 편집기로 열 수 있습니다.'

