@echo off
setlocal
cd /d "%~dp0"
rem Magnum Opus - Engineering Change Impact Radar : setup (no administrator rights needed)
rem Usage: setup.bat              core only (Python standard library, nothing downloaded)
rem        setup.bat --with-optional   also install optional parsers (pypdf, openpyxl) from PyPI
rem        setup.bat --dev             optional parsers + test tools (pytest, playwright)
rem        setup.bat --with-ifc        optional IFC adapter (ifcopenshell, ~50 MB, Python 3.12/3.13)
rem        setup.bat --with-ifccheck   IFC self-check (ifc_check): --with-ifc plus ifcclash and ifctester

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo [ERROR] Python 3.11+ was not found. Install it from https://www.python.org/downloads/
  echo         Choose "Install for current user" - administrator rights are not required.
  goto :fail
)

%PY% "%~dp0tools\win_check.py"
if errorlevel 1 goto :fail

if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment .venv ...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [ERROR] Could not create .venv. See the message above.
    goto :fail
  )
)

if /I "%~1"=="--with-optional" (
  ".venv\Scripts\python.exe" -m pip install -r requirements-optional.txt
  if errorlevel 1 goto :pipfail
)
if /I "%~1"=="--with-ifc" (
  ".venv\Scripts\python.exe" -m pip install -r requirements-optional.txt -r requirements-ifc.txt
  if errorlevel 1 goto :pipfail
)
if /I "%~1"=="--with-ifccheck" (
  ".venv\Scripts\python.exe" -m pip install -r requirements-optional.txt -r requirements-ifc.txt
  if errorlevel 1 goto :pipfail
  ".venv\Scripts\python.exe" -m pip install --no-deps -r requirements-ifccheck.txt
  if errorlevel 1 goto :pipfail
  ".venv\Scripts\python.exe" -m ifc_check --check-install || goto :fail
)
if /I "%~1"=="--dev" (
  ".venv\Scripts\python.exe" -m pip install -r requirements-dev.txt
  if errorlevel 1 goto :pipfail
)

".venv\Scripts\python.exe" -m impact_radar status
if errorlevel 1 goto :fail
echo.
echo [OK] Setup finished. Run start.bat to open the app (http://127.0.0.1:8765/).
pause
exit /b 0

:pipfail
echo [ERROR] pip install failed (network / proxy / package index). Core features still work without optional packages.
:fail
echo.
echo Setup did not complete. Keep this window open and read the messages above.
pause
exit /b 1
