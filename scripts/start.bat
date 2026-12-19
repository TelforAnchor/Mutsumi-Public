@echo off
rem ===========================================================================
rem  Mutsumi QQ Bot - double-click launcher
rem
rem  NOTE: this file is intentionally ASCII-only.
rem  cmd.exe reads .bat files using the OEM codepage (GBK on Chinese Windows),
rem  so non-ASCII text in a UTF-8 batch file gets mangled and can even break
rem  parsing. All user-facing Chinese lives in scripts\start.py instead, where
rem  Python handles the encoding properly.
rem ===========================================================================
chcp 65001 >nul 2>&1
setlocal

cd /d "%~dp0.."

set "ROOT=%CD%"
set "PY=%ROOT%\.venv\Scripts\python.exe"
set "PYW=%ROOT%\.venv\Scripts\pythonw.exe"

rem Some restricted environments forbid writing to the system temp dir.
rem Point it inside the project (a no-op on a normal machine).
if not exist "%ROOT%\var\tmp" mkdir "%ROOT%\var\tmp" >nul 2>&1
set "TEMP=%ROOT%\var\tmp"
set "TMP=%ROOT%\var\tmp"
set "TMPDIR=%ROOT%\var\tmp"

rem Self-disabling temp-dir shim; does nothing on a normal machine.
set "PYTHONPATH=%ROOT%\scripts\devtemp"

if not exist "%PY%" goto :nodeps
if /i "%~1"=="--console" goto :console
if not exist "%PYW%" goto :nodeps
start "" "%PYW%" "%ROOT%\scripts\launch.py"
goto :done

:console
"%PY%" "%ROOT%\scripts\start.py"
set "EXITCODE=%ERRORLEVEL%"
if not "%EXITCODE%"=="0" goto :crashed
goto :done

:nodeps
echo.
echo ============================================================
echo   Dependencies are not installed yet.
echo.
echo   Please double-click:  scripts\setup.bat
echo   (One time only. It installs everything automatically.)
echo ============================================================
echo.
pause
exit /b 1

:crashed
echo.
echo The bot exited with code %EXITCODE%. Logs are in data\logs\
pause
exit /b %EXITCODE%

:done
endlocal
