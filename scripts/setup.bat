@echo off
rem ===========================================================================
rem  Mutsumi QQ Bot - install dependencies (one time only)
rem
rem  ASCII-only on purpose: cmd.exe reads .bat files with the OEM codepage,
rem  so Chinese text in a UTF-8 batch file gets mangled. The Chinese messages
rem  are printed by scripts\setup.ps1 instead.
rem ===========================================================================
chcp 65001 >nul 2>&1
setlocal

cd /d "%~dp0.."

echo.
echo ============================================================
echo   Installing Mutsumi QQ Bot
echo   First run downloads dependencies - this takes a few minutes.
echo ============================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
set "EXITCODE=%ERRORLEVEL%"

echo.
if "%EXITCODE%"=="0" goto :ok
echo ============================================================
echo   Install failed with code %EXITCODE%.
echo   Please send the error above to the developer.
echo ============================================================
goto :end

:ok
echo ============================================================
echo   Done!
echo.
echo   Next: double-click  scripts\start.bat
echo   Your browser will open the admin panel automatically.
echo ============================================================

:end
echo.
pause
endlocal
