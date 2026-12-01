@echo off
REM ---------------------------------------------------------------------------
REM  Cinema - double-click launcher.
REM
REM  Runs main.py from this folder, whatever directory Explorer happens to
REM  start it in.  On a clean exit the window closes by itself; on a crash it
REM  stays open so you can read the traceback.
REM ---------------------------------------------------------------------------

title Cinema
cd /d "%~dp0"

if not exist "main.py" (
    echo.
    echo  ERROR: main.py not found in:
    echo    %~dp0
    echo.
    echo  Keep this launcher in the project folder next to main.py.
    echo.
    pause
    exit /b 1
)

REM Prefer the Windows Python launcher; fall back to whatever "python" resolves to.
where py >nul 2>&1
if %errorlevel%==0 (set "PY=py -3") else (set "PY=python")

%PY% main.py
set "RC=%errorlevel%"

if not "%RC%"=="0" (
    echo.
    echo  ============================================================
    echo   Cinema exited with error code %RC%.
    echo   The traceback should be just above this message.
    echo.
    echo   If it says "No module named PySide6", run:
    echo       %PY% -m pip install -r requirements.txt
    echo  ============================================================
    echo.
    pause
)

exit /b %RC%
