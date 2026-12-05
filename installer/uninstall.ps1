# 사내 PDF 편집기 제거. 원본 백업 폴더(backup)는 남긴다.
Add-Type -AssemblyName System.Windows.Forms
$name = '사내 PDF 편집기'
$root = Join-Path $env:LOCALAPPDATA 'InhousePDFEditor'
if ([System.Windows.Forms.MessageBox]::Show("$name 를 제거할까요?`n원본 백업 폴더는 남겨 둡니다.", $name, 'YesNo') -ne 'Yes') { exit 0 }
Get-Process InhousePDF -ErrorAction SilentlyContinue | Stop-Process
$progDir = Join-Path ([Environment]::GetFolderPath('Programs')) $name
foreach ($l in @((Join-Path ([Environment]::GetFolderPath('Desktop')) "$name.lnk"),
                 (Join-Path ([Environment]::GetFolderPath('SendTo')) "$name.lnk"))) {
  if (Test-Path -LiteralPath $l) { Remove-Item -LiteralPath $l }
}
if (Test-Path -LiteralPath $progDir) { Remove-Item -LiteralPath $progDir -Recurse }
foreach ($d in @('app', 'window')) {
  $p = Join-Path $root $d
  if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force }
}
[System.Windows.Forms.MessageBox]::Show('제거했습니다. 백업 폴더: ' + (Join-Path $root 'backup'), $name) | Out-Null

