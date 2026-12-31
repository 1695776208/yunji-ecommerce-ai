@echo off
REM ============================================================
REM  AI E-commerce Platform - One Click Start
REM  Double click this file. No command line needed.
REM
REM  NOTE: keep this file ASCII-only. Chinese characters in .bat
REM  files get garbled by cmd.exe. Paths are resolved at runtime
REM  via %~dp0, so the Chinese folder name is safe.
REM ============================================================
setlocal enabledelayedexpansion
title ai-ecommerce one-click start

set "ROOT=%~dp0"
set "PY="
for /f "delims=" %%i in ('where python 2^>nul') do if not defined PY set "PY=%%i"
set "BACKEND_PORT=3000"
set "WEB_PORT=8081"

echo ============================================================
echo   AI E-commerce Platform  -  One Click Start
echo ============================================================
echo.

REM ---------- 1. interpreter ----------
if not defined PY (
    echo [ERROR] python not found in PATH.
    echo         Install Python 3.11+ or set PY manually at the top of this file.
    echo.
    pause
    exit /b 1
)
if not exist "%PY%" (
    echo [ERROR] Python not found:
    echo         %PY%
    echo         Fix the PY variable at the top of this file.
    echo.
    pause
    exit /b 1
)

REM ---------- 2. MySQL ----------
netstat -ano | findstr "LISTENING" | findstr ":3306 " >nul
if errorlevel 1 (
    echo [WARN] MySQL is NOT listening on 3306.
    echo        Start your MySQL service first, or the backend will fail.
    echo.
) else (
    echo [OK] MySQL 3306
)

REM ---------- 3. Milvus ----------
netstat -ano | findstr "LISTENING" | findstr ":19530 " >nul
if errorlevel 1 (
    echo [WARN] Milvus is NOT listening on 19530.
    echo        Start it with:  docker compose up -d
    echo        The backend still runs, but knowledge search will fail.
    echo.
) else (
    echo [OK] Milvus 19530
)

REM ---------- 4. backend ----------
netstat -ano | findstr "LISTENING" | findstr ":%BACKEND_PORT% " >nul
if errorlevel 1 (
    echo [START] Backend  -^> port %BACKEND_PORT%
    start "ai-backend" /D "%ROOT%server" cmd /k ""%PY%" -m app.run"
) else (
    echo [SKIP]  Backend already running on %BACKEND_PORT%
)

REM ---------- 5. frontend ----------
netstat -ano | findstr "LISTENING" | findstr ":%WEB_PORT% " >nul
if errorlevel 1 (
    echo [START] Web      -^> port %WEB_PORT%
    start "ai-web" /D "%ROOT%web" cmd /k npm run dev
) else (
    echo [SKIP]  Web already running on %WEB_PORT%
)

REM ---------- 6. wait for backend ----------
echo.
echo [WAIT] Waiting for backend to answer ...
set /a tries=0
:wait_backend
set /a tries+=1
curl -s -o nul -m 3 "http://127.0.0.1:%BACKEND_PORT%/api/health"
if not errorlevel 1 goto backend_up
if !tries! geq 40 goto backend_timeout
ping -n 4 127.0.0.1 >nul 2>&1
goto wait_backend

:backend_up
echo [OK] Backend is answering.
ping -n 7 127.0.0.1 >nul 2>&1
start "" "http://localhost:%WEB_PORT%"
echo.
echo [DONE] Browser opened:  http://localhost:%WEB_PORT%
echo.
echo ------------------------------------------------------------
echo  WeChat Mini Program
echo    1. Open WeChat DevTools
echo    2. Import project folder:  %ROOT%miniprogram
echo    3. Details -^> Local Settings -^> tick
echo       "Do not verify legal domain names"
echo    4. Click Compile
echo ------------------------------------------------------------
echo.
echo  Backend log window : "ai-backend"
echo  Web log window     : "ai-web"
echo  To stop everything : double click stop.bat
echo.
pause
exit /b 0

:backend_timeout
echo.
echo [WARN] Backend did not answer within ~2 minutes.
echo        Look at the "ai-backend" window for the error.
echo        First start loads bge-m3 and can be slow - wait a bit longer.
echo.
pause
exit /b 1
