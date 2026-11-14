@echo off
rem SmartGaurd installer: creates a private Python environment in .venv and installs the libraries.
setlocal
cd /d "%~dp0"

python -c "import sys; sys.exit(not ((3,10) <= sys.version_info[:2] <= (3,13)))" 2>nul
if errorlevel 1 (
    echo Python 3.10 to 3.13 is required and was not found.
    echo Install Python 3.12 from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
    pause
    exit /b 1
)

if not exist .venv\Scripts\python.exe (
    echo Creating Python environment...
    python -m venv .venv
    if errorlevel 1 goto failed
)

echo Installing libraries, this needs internet and takes a few minutes...
.venv\Scripts\python -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed

echo Checking the installation...
.venv\Scripts\python smartgaurd.py selftest
if errorlevel 1 goto failed

echo.
echo SmartGaurd is installed. Double-click start.bat to run it.
pause
exit /b 0

:failed
echo.
echo Installation failed. Check the messages above, then run install.bat again.
pause
exit /b 1
