@echo off
rem FC_BOT first-time setup: create .venv, install packages, list emulators
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
    echo [X] Python not found. Install Python 3.11+ and tick "Add python.exe to PATH".
    pause
    exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
    echo Creating .venv ...
    python -m venv .venv
)
echo Installing packages ...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [X] pip install failed
    pause
    exit /b 1
)
echo.
echo ===== Emulators found =====
".venv\Scripts\python.exe" fcbot.py devices
echo.
echo Setup done. Start the bot with run_fcbot.bat
pause
