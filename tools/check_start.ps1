# Checks that the built Cinema.exe starts: the background worker runs and
# answers, and the app's window comes up.
$ErrorActionPreference = "Stop"
$exe = (Resolve-Path (Join-Path $PSScriptRoot "..\dist\Cinema\Cinema.exe")).Path
$tmp = Join-Path $env:RUNNER_TEMP "cinema-check"
New-Item -ItemType Directory -Force -Path $tmp | Out-Null

function Show-Windows($label) {
    Get-Process -Name Cinema -ErrorAction SilentlyContinue |
        ForEach-Object { Write-Host "$label pid $($_.Id) window: '$($_.MainWindowTitle)'" }
}

# 1. The background worker (the built app running itself as a helper).
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $exe
$psi.Arguments = "--worker app.local_data.worker --list-roots --data-dir `"$tmp`""
$psi.UseShellExecute = $false
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.RedirectStandardInput = $true
$w = [System.Diagnostics.Process]::Start($psi)
$outTask = $w.StandardOutput.ReadToEndAsync()
$errTask = $w.StandardError.ReadToEndAsync()
if (-not $w.WaitForExit(60000)) {
    Show-Windows "stuck worker"
    $w.Kill()
    $log = Join-Path $env:TEMP "cinema-worker-error.log"
    if (Test-Path $log) { Get-Content $log }
    throw "The worker did not finish within 60 seconds."
}
Write-Host "worker exit code: $($w.ExitCode)"
Write-Host "worker said: $($outTask.Result)"
if ($errTask.Result) { Write-Host "worker stderr: $($errTask.Result)" }
if ($w.ExitCode -ne 0) { throw "The worker did not run." }
if (-not $outTask.Result) { throw "The worker printed nothing." }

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
Show-Windows "after $i s,"
# Then make sure it stays up (the splash hands over to the main window).
for ($j = 0; $ok -and $j -lt 20; $j++) {
    Start-Sleep -Seconds 1
    $p.Refresh()
    if ($p.HasExited) { throw "Cinema.exe quit by itself after starting (exit code $($p.ExitCode))." }
    if ($p.MainWindowTitle -match "exception|error|failed") { throw "Cinema.exe showed an error: $($p.MainWindowTitle)" }
}
Show-Windows "20 s later,"
Get-Process -Name Cinema -ErrorAction SilentlyContinue | Stop-Process -Force
if (-not $ok) { throw "Cinema.exe did not open its window within 90 seconds." }
Write-Host "Cinema.exe starts fine."
