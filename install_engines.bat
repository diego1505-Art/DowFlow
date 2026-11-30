@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [DowFlow] Environnement Python absent. Lancez d'abord start.bat ou creez .venv.
  exit /b 1
)
".venv\Scripts\python.exe" -m dowflow_extension.installer install
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo [DowFlow] Installation incomplete. Consultez la sortie ci-dessus.
pause
exit /b %RC%
