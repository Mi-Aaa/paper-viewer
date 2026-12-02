@echo off
setlocal
cd /d "%~dp0" || exit /b 1
py -3.13 -c "import platform, struct, sys; sys.exit(struct.calcsize('P') != 8 or platform.machine().lower() not in {'amd64', 'x86_64'})" || goto python_required
py -3.13 -m venv .venv || goto failed
.venv\Scripts\python.exe -m pip install -r requirements-windows.txt || goto failed
.venv\Scripts\python.exe windows_runtime.py || goto failed
echo Setup complete. Run start-windows.bat.
pause
exit /b 0

:python_required
echo Install 64-bit Python 3.13 with the Windows Python launcher, then run this file again.
goto failed

:failed
echo Setup failed. Check the message above.
pause
exit /b 1
