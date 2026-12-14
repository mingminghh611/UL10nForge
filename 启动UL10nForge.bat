@echo off
chcp 65001 >nul 2>nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
rem ============================================================
rem  UL10nForge - Portable Launcher (ASCII + CRLF)
rem ============================================================
title UL10nForge
setlocal
cd /d "%~dp0"

set "PY=runtime\python\python.exe"
if exist "%PY%" (
    set "PYTHONNOUSERSITE=1"
    set "PYTHONHOME="
    set "PYTHONPATH="
    set "TCL_LIBRARY=%~dp0runtime\python\tcl\tcl8.6"
    set "TK_LIBRARY=%~dp0runtime\python\tcl\tk8.6"
) else (
    where python >nul 2>nul
    if errorlevel 1 (
        echo [ERROR] Portable Python is missing and no system Python was found.
        pause
        exit /b 1
    )
    set "PY=python"
)

"%PY%" -c "import fastapi, uvicorn, httpx, pydantic, UnityPy, tkinter"
if errorlevel 1 (
    echo [ERROR] Incomplete runtime. Re-extract the Core or Full package or install requirements.
    pause
    exit /b 1
)

echo [INFO] Starting UL10nForge...
"%PY%" main.py %*
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" pause
exit /b %RESULT%
