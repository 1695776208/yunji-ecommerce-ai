@echo off
REM ============================================================
REM  AI E-commerce Platform - Stop All
REM  Closes the backend (3000) and the web dev server (8081).
REM  ASCII-only on purpose, see start.bat for the reason.
REM ============================================================
setlocal
title ai-ecommerce stop

set "BACKEND_PORT=3000"
set "WEB_PORT=8081"

echo ============================================================
echo   Stopping services
echo ============================================================
echo.

call :kill_port %BACKEND_PORT% "Backend"
call :kill_port %WEB_PORT% "Web"

echo.
echo [DONE] Ports %BACKEND_PORT% and %WEB_PORT% released.
echo        Close the remaining console windows manually if any.
echo.
pause
exit /b 0

:kill_port
set "PORT=%~1"
set "NAME=%~2"
set "FOUND="
for /f "tokens=5" %%a in ('netstat -aon ^| findstr "LISTENING" ^| findstr ":%PORT% "') do (
    set "FOUND=1"
    echo [KILL] %NAME% port %PORT% -^> PID %%a
    taskkill /F /PID %%a >nul 2>&1
)
if not defined FOUND echo [SKIP] %NAME% port %PORT% not listening
goto :eof
