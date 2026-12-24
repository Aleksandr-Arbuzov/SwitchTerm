@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================
echo   Сборка SwitchTerm.exe
echo ============================================

python -m pip install pywebview "paramiko==3.4.1" pyinstaller openpyxl
if errorlevel 1 (
    echo Ошибка установки зависимостей pip.
    pause
    exit /b 1
)

python -m PyInstaller --noconfirm --clean --onefile --windowed --name SwitchTerm ^
  --icon app/icon.ico ^
  --add-data "app/web;web" ^
  --add-data "app/icon.ico;." ^
  --collect-all webview ^
  --exclude-module numpy ^
  --exclude-module pandas ^
  --exclude-module scipy ^
  --exclude-module matplotlib ^
  --exclude-module PIL ^
  --exclude-module pygments ^
  --exclude-module pytest ^
  app/main.py

if errorlevel 1 (
    echo Ошибка сборки.
    pause
    exit /b 1
)

echo.
echo Готово: %cd%\dist\SwitchTerm.exe
pause
