@echo off
setlocal
pushd "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -c "import tkinter, docx, pypandoc, pypdfium2, PIL" >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto failed
)
start "" ".venv\Scripts\pythonw.exe" "%~dp0tex2docx_gui.py"
popd
exit /b 0

:failed
echo Setup failed. Install 64-bit Python with Tkinter and run this file again.
pause
popd
exit /b 1
