@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

where py >nul 2>&1
if not errorlevel 1 (
    start "" py -3 "%~dp0app.py"
    exit /b 0
)

where pythonw >nul 2>&1
if not errorlevel 1 (
    start "" pythonw "%~dp0app.py"
    exit /b 0
)

where python >nul 2>&1
if not errorlevel 1 (
    python "%~dp0app.py"
    exit /b %ERRORLEVEL%
)

echo Python 3.9+ не найден. Установите Python и добавьте его в PATH.
pause
exit /b 1
