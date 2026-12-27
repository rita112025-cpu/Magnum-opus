@echo off
setlocal
cd /d "%~dp0"
rem Magnum Opus - Engineering Change Impact Radar : start local server (127.0.0.1 only)
rem Usage: start.bat [port]
set "PORT=%~1"
if "%PORT%"=="" set "PORT=8765"

if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] .venv not found. Run setup.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m impact_radar serve --port %PORT%
if errorlevel 1 (
  echo.
  echo [ERROR] The server stopped with an error. Read the message above.
  echo         If the port is in use, try: start.bat 8766
  pause
  exit /b 1
)
exit /b 0
