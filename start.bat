@echo off
rem Starts the SmartGaurd camera service and admin app, then opens the app in the browser.
setlocal
cd /d "%~dp0"

if not exist .venv\Scripts\python.exe (
    echo SmartGaurd is not installed yet. Run install.bat first.
    pause
    exit /b 1
)

start "SmartGaurd cameras" /min .venv\Scripts\python smartgaurd.py serve
start "SmartGaurd app" /min .venv\Scripts\python admin.py
echo Starting SmartGaurd...
timeout /t 8 /nobreak >nul
start "" http://127.0.0.1:8000
