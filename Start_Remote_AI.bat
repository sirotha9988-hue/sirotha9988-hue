@echo off
chcp 65001 >nul
title Ratha and Bopha AI - Remote Server
cd /d "%~dp0"

echo.
echo  ==========================================================
echo     រដ្ឋា និង បុប្ផា AI - បើក Server សម្រាប់ទូរស័ព្ទ
echo  ==========================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo  [X] រកមិនឃើញ Python លើកុំព្យូទ័រនេះទេ
  echo      សូមទាញយកពី https://www.python.org/downloads/
  echo      ពេលដំឡើង ត្រូវធីក "Add python.exe to PATH"
  start "" https://www.python.org/downloads/
  pause
  exit /b 1
)

if not exist "index.html" (
  echo  [X] រកមិនឃើញ index.html - សូមដាក់វានៅក្នុង Folder ជាមួយ File នេះ
  pause
  exit /b 1
)

python -c "import qrcode, edge_tts" >nul 2>nul
if errorlevel 1 (
  echo  កំពុងដំឡើង qrcode និង edge-tts ... ធ្វើតែម្តងប៉ុណ្ណោះ
  python -m pip install --upgrade qrcode edge-tts
  echo.
)

python ratha_server.py --tunnel
echo.
echo  Server បានបិទ
pause
