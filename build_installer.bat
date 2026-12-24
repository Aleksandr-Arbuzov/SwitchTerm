@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================
echo   Сборка установщика SwitchTerm_Setup
echo ============================================

if not exist "dist\SwitchTerm.exe" (
    echo Сначала выполните build.bat для сборки dist\SwitchTerm.exe
    pause
    exit /b 1
)

set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"

if "%ISCC%"=="" (
    echo Inno Setup 6 не найден. Скачайте и установите его с https://jrsoftware.org/isdl.php
    pause
    exit /b 1
)

"%ISCC%" "%~dp0installer.iss"
if errorlevel 1 (
    echo Ошибка сборки установщика.
    pause
    exit /b 1
)

echo.
echo Готово: %cd%\installer_output\SwitchTerm_Setup_1.0.0.exe
pause
