@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Run setup-windows.bat first.
    pause
    exit /b 1
)
.venv\Scripts\python.exe windows_runtime.py --check
if errorlevel 1 (
    pause
    exit /b 1
)
.venv\Scripts\python.exe server.py --open-browser
if errorlevel 1 (
    pause
    exit /b 1
)
