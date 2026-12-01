# Checks that the built Cinema.exe starts: the window comes up, and the
# background worker runs and answers.
$ErrorActionPreference = "Stop"
$exe = Join-Path $PSScriptRoot "..\dist\Cinema\Cinema.exe" | Resolve-Path

# 1. The background worker (the built app running itself as a helper).
$tmp = Join-Path $env:RUNNER_TEMP "cinema-check"
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$out = Join-Path $tmp "worker.out"; $err = Join-Path $tmp "worker.err"
$w = Start-Process -FilePath $exe -ArgumentList "--worker","app.local_data.worker","--list-roots","--data-dir",$tmp `
     -NoNewWindow -Wait -PassThru -RedirectStandardOutput $out -RedirectStandardError $err
Write-Host "worker exit code: $($w.ExitCode)"
Write-Host "worker said: $(Get-Content $out -Raw)"
if ($w.ExitCode -ne 0) { Get-Content $err; throw "The worker did not run." }
if (-not (Get-Content $out -Raw)) { throw "The worker printed nothing." }

# 2. The app itself: start it, wait for its window, then close it.
$p = Start-Process -FilePath $exe -PassThru
$ok = $false
for ($i = 0; $i -lt 90; $i++) {
    Start-Sleep -Seconds 1
    $p.Refresh()
    if ($p.HasExited) { throw "Cinema.exe quit by itself (exit code $($p.ExitCode))." }
    $title = $p.MainWindowTitle
    if ($title -match "exception|error|failed") { throw "Cinema.exe showed an error: $title" }
    if ($title -match "^Cin") { $ok = $true; break }
}
Write-Host "window title after $i s: '$($p.MainWindowTitle)'"
Get-Process -Name Cinema -ErrorAction SilentlyContinue | Stop-Process -Force
if (-not $ok) { throw "Cinema.exe did not open its window within 90 seconds." }
Write-Host "Cinema.exe starts fine."
