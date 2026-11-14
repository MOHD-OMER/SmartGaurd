@echo off
rem Stops the SmartGaurd camera service and admin app started by start.bat.
taskkill /FI "WINDOWTITLE eq SmartGaurd cameras*" /T /F >nul 2>nul
taskkill /FI "WINDOWTITLE eq SmartGaurd app*" /T /F >nul 2>nul
echo SmartGaurd stopped.
timeout /t 2 /nobreak >nul
