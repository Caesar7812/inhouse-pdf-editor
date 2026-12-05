# 사내 PDF 편집기 설치 (관리자 권한 불필요)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Join-Path $env:LOCALAPPDATA 'InhousePDFEditor'
$dest = Join-Path $root 'app'
$name = '사내 PDF 편집기'
function Mark($m) { try { New-Item -ItemType Directory -Force -Path $root | Out-Null; Add-Content -LiteralPath (Join-Path $root 'install.log') -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $m) -Encoding UTF8 } catch {} }
Mark 'start'
$busy = $null
if ($env:INHOUSE_PDF_QUIET -ne '1') {                      # 설치 중임을 알려 멈춘 것처럼 보이지 않게 한다
  $busy = New-Object System.Windows.Forms.Form
  $busy.Text = $name; $busy.Width = 340; $busy.Height = 120; $busy.StartPosition = 'CenterScreen'
  $busy.TopMost = $true; $busy.FormBorderStyle = 'FixedDialog'; $busy.ControlBox = $false
  $lb = New-Object System.Windows.Forms.Label; $lb.Text = '설치하는 중입니다. 잠시만 기다려 주세요…'
  $lb.AutoSize = $true; $lb.Left = 24; $lb.Top = 30; $busy.Controls.Add($lb)
  $busy.Show(); [System.Windows.Forms.Application]::DoEvents()
}
try {
  if (Get-Process InhousePDF -ErrorAction SilentlyContinue) {
    if ($busy) { $busy.Close() }
    if ($env:INHOUSE_PDF_QUIET -eq '1') { Write-Output 'INSTALL SKIPPED: app running'; Mark 'skipped: app running'; exit 1 }
    [System.Windows.Forms.MessageBox]::Show('사내 PDF 편집기가 실행 중입니다. 저장한 뒤 창을 닫고 다시 설치해 주세요.', $name) | Out-Null
    exit 1
  }
  New-Item -ItemType Directory -Force -Path $root | Out-Null
  if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
  # Expand-Archive는 파일이 많으면 매우 느리다: .NET 압축 풀기를 쓴다
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  [System.IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $here 'payload.zip'), $dest)
  Mark 'extracted'
  Copy-Item -LiteralPath (Join-Path $here 'uninstall.ps1') -Destination (Join-Path $root 'uninstall.ps1') -Force
  $exe = Join-Path $dest 'InhousePDF.exe'
  $shell = New-Object -ComObject WScript.Shell
  $progDir = Join-Path ([Environment]::GetFolderPath('Programs')) $name
  New-Item -ItemType Directory -Force -Path $progDir | Out-Null
  foreach ($l in @((Join-Path ([Environment]::GetFolderPath('Desktop')) "$name.lnk"),
                   (Join-Path $progDir "$name.lnk"),
                   (Join-Path ([Environment]::GetFolderPath('SendTo')) "$name.lnk"))) {
    $s = $shell.CreateShortcut($l); $s.TargetPath = $exe; $s.WorkingDirectory = $dest
    $s.IconLocation = "$exe,0"; $s.Description = 'PDF 지우기·글자 고치기·페이지 편집'; $s.Save()
  }
  $u = $shell.CreateShortcut((Join-Path $progDir "$name 제거.lnk"))
  $u.TargetPath = 'powershell.exe'
  $u.Arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $root 'uninstall.ps1') + '"'
  $u.Save()
  $old = Join-Path ([Environment]::GetFolderPath('Programs')) "$name.lnk"
  if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old }
  Mark 'shortcuts done'
  if ($busy) { $busy.Close() }
  if ($env:INHOUSE_PDF_QUIET -ne '1') {
    [System.Windows.Forms.MessageBox]::Show("설치했습니다.`n바탕화면의 '$name' 아이콘으로 실행하세요.`nPDF를 오른쪽 클릭 > 보내기 > $name 으로도 열 수 있습니다.", $name) | Out-Null
  }
} catch {
  if ($busy) { $busy.Close() }
  if ($env:INHOUSE_PDF_QUIET -eq '1') { Write-Output ('INSTALL FAILED: ' + $_.Exception.Message + ' @ ' + $_.InvocationInfo.PositionMessage) }
  else { [System.Windows.Forms.MessageBox]::Show('설치하지 못했습니다: ' + $_.Exception.Message, $name) | Out-Null }
  exit 1
}
