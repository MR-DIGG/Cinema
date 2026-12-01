@echo off
REM ---------------------------------------------------------------------------
REM  Cinema - open the app's data folder in Explorer.
REM
REM  Target:  %LOCALAPPDATA%\Cinema        (see LAYOUT.md section 10.3)
REM           ...or the accented "Cinema" spelling, if that is what exists.
REM
REM  Creates the folder if it is not there yet, so this works before the app
REM  has ever been run.
REM
REM  The path is built in PowerShell rather than written literally, so this
REM  file stays pure ASCII and cannot be broken by codepage issues.
REM ---------------------------------------------------------------------------

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$plain = Join-Path $env:LOCALAPPDATA 'Cinema';" ^
  "$accent = Join-Path $env:LOCALAPPDATA ('Cin' + [char]233 + 'ma');" ^
  "if (Test-Path $accent) { $p = $accent } elseif (Test-Path $plain) { $p = $plain } else { $p = $accent };" ^
  "if (-not (Test-Path $p)) { New-Item -ItemType Directory -Path $p | Out-Null; Write-Host ('Created ' + $p) };" ^
  "Start-Process explorer.exe $p"
