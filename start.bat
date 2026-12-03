@echo off
chcp 65001 >nul 2>&1
title DowFlow - Media Downloader
cd /d "%~dp0"
setlocal EnableExtensions

REM DowFlow Music keeps its own entry point (start.bat music).
if /i "%~1"=="music" goto :open_liner

REM The launcher creates the virtual environment, updates the project, starts
REM the server and keeps its logs in this same console window.
set "PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
"%PYTHON%" "%~dp0launcher.py" %*
REM The launcher reports 0 only for a normal stop: a failed start, a busy port
REM or a failed health check must never look like success to a caller/script.
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] DowFlow stopped with an error ^(code %EXIT_CODE%^). Review the messages above.
    echo.
    pause
)
endlocal & exit /b %EXIT_CODE%

REM -- Music: open the Liner desktop app --------------------------------------
:open_liner
setlocal EnableExtensions
set "PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
echo [DowFlow] Opening DowFlow Music (Liner)...
"%PYTHON%" "%~dp0launcher.py" --music
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] DowFlow Music could not be started ^(code %EXIT_CODE%^). Read the messages above.
    echo.
    pause
)
endlocal & exit /b %EXIT_CODE%
