@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo  Altare daily check-in - install and first run
echo ============================================

where python >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Install Python 3.9 or newer from https://www.python.org/downloads/
  echo During setup, check "Add python.exe to PATH".
  pause
  exit /b 1
)

python -m pip install -r requirements.txt
if errorlevel 1 (
  echo Failed to install Python packages.
  pause
  exit /b 1
)

python -m playwright install chromium
if errorlevel 1 (
  echo Failed to install Chromium.
  pause
  exit /b 1
)

echo.
echo First run opens a browser window so you can finish any verification once.
echo If config.json does not exist, you will be asked for the Altare email and password.
echo.
python altare_checkin.py --headed
echo.
pause
