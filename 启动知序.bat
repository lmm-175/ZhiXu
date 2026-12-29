@echo off
setlocal
cd /d "%~dp0"
set "PYTHONEXE=python"
if exist ".venv\Scripts\python.exe" set "PYTHONEXE=.venv\Scripts\python.exe"
if exist ".venv\python.exe" set "PYTHONEXE=.venv\python.exe"
set "PYTHONPATH=%cd%\.deps"
"%PYTHONEXE%" -s -X utf8 -c "import reportlab, PIL, charset_normalizer" >nul 2>&1
if errorlevel 1 (
    echo Installing PDF dependencies...
    "%PYTHONEXE%" -s -m pip install --target .deps -r requirements.txt
    if errorlevel 1 goto failed
)
"%PYTHONEXE%" -s -X utf8 app.py --open
if errorlevel 1 goto failed
exit /b
:failed
echo Could not start. Check Python 3.11+ and the port.
pause
