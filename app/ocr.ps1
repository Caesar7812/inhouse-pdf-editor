# Windows 기본 OCR(한국어)로 PNG 파일들의 글자와 위치를 읽어 JSON으로 출력한다.
# -Serve: 한 번 띄워 두고, 표준 입력으로 목록 파일 경로를 한 줄씩 받아 결과를 JSON 한 줄로 돌려준다.
param([string]$ListFile, [string]$Lang = 'ko', [switch]$Serve)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(-1) | Out-Null; $task.Result }
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($Lang))

function Recognize($paths) {
  $out = @()
  foreach ($p in $paths) {
    if (-not $p) { continue }
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
    $lines = @()
    foreach ($l in $res.Lines) {
      $words = @()
      foreach ($w in $l.Words) { $r = $w.BoundingRect; $words += ,@($w.Text, $r.X, $r.Y, $r.Width, $r.Height) }
      $lines += ,@{ t = $l.Text; w = $words }
    }
    $stream.Dispose()
    $out += ,@{ file = $p; lines = $lines }
  }
  ConvertTo-Json -InputObject @{ pages = $out; max = [Windows.Media.Ocr.OcrEngine]::MaxImageDimension } -Depth 6 -Compress
}

if ($Serve) {
  $utf8 = New-Object System.Text.UTF8Encoding $false
  $in = New-Object System.IO.StreamReader([Console]::OpenStandardInput(), $utf8)
  $wr = New-Object System.IO.StreamWriter([Console]::OpenStandardOutput(), $utf8)
  $wr.AutoFlush = $true
  if ($null -eq $engine) { $wr.WriteLine('{"error":"no-ocr-language"}') } else { $wr.WriteLine('{"ready":true}') }
  while ($true) {
    $line = $in.ReadLine()
    if ($null -eq $line) { break }                         # 프로그램이 끝나 입력이 닫혔다
    if (-not $line.Trim()) { continue }
    try {
      if ($null -eq $engine) { $wr.WriteLine('{"error":"no-ocr-language"}'); continue }
      $paths = @(Get-Content -LiteralPath $line.Trim() -Encoding UTF8)
      $wr.WriteLine((Recognize $paths))
    } catch {
      $wr.WriteLine((ConvertTo-Json -InputObject @{ error = $_.Exception.Message } -Compress))
    }
  }
  exit 0
}
if ($null -eq $engine) { Write-Output '{"error":"no-ocr-language"}'; exit 0 }
Write-Output (Recognize @(Get-Content -LiteralPath $ListFile -Encoding UTF8))

