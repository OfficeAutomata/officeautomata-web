param([string]$Url, [string]$Out, [int]$Height = 4200, [int]$Width = 1280, [int]$Budget = 10000)
# Headless Edge screenshot; waits until the file has been written.
$edge = "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
$prof = Join-Path $env:TEMP ("edgeshot-" + [guid]::NewGuid())
$outFull = [IO.Path]::GetFullPath($Out)
New-Item -ItemType Directory -Force (Split-Path $outFull) | Out-Null
if (Test-Path $outFull) { Remove-Item $outFull }
$p = Start-Process -FilePath $edge -PassThru -WindowStyle Hidden -RedirectStandardError (Join-Path $env:TEMP 'edgeshot.err') -ArgumentList @(
  '--headless=new', '--disable-gpu', '--hide-scrollbars', "--user-data-dir=$prof",
  "--virtual-time-budget=$Budget", "--window-size=$Width,$Height", "--screenshot=$outFull", $Url)
$deadline = (Get-Date).AddSeconds(90)
while (-not (Test-Path $outFull) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
Start-Sleep 1
try { Stop-Process -Id $p.Id -ErrorAction SilentlyContinue } catch {}
if (Test-Path $outFull) { "ok $Out" } else { "FAILED $Url" }
