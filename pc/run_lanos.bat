@echo off
title L.A.N.O.S. Irrigation Monitor
cd /d "%~dp0"

echo ============================================
echo   L.A.N.O.S. Irrigation Monitor
echo ============================================
echo.

REM --- find Python -----------------------------------------------------
set PY=
python --version >nul 2>&1 && set PY=python
if not defined PY py --version >nul 2>&1 && set PY=py

if not defined PY (
  echo [X] Python is not installed, or it was installed without
  echo     "Add python.exe to PATH" checked.
  echo.
  echo     Get it from python.org/downloads - and on the FIRST screen
  echo     of the installer, tick "Add python.exe to PATH".
  echo.
  pause
  exit /b
)

echo [ok] Python found
%PY% --version
echo.

REM --- make sure the script is here ------------------------------------
if not exist "lanos_windows.py" (
  echo [X] lanos_windows.py is not in this folder:
  echo     %CD%
  echo.
  echo     Put this .bat file in the SAME folder as lanos_windows.py.
  echo.
  pause
  exit /b
)

REM --- dependencies ----------------------------------------------------
echo Checking pyserial and flask...
%PY% -c "import serial, flask" >nul 2>&1
if errorlevel 1 (
  echo Installing them now, this takes a minute...
  %PY% -m pip install pyserial flask
  echo.
  %PY% -c "import serial, flask" >nul 2>&1
  if errorlevel 1 (
    echo [X] Install failed. Copy the red text above and send it over.
    echo.
    pause
    exit /b
  )
)
echo [ok] Dependencies ready
echo.

echo Starting. Open http://localhost:5000 in your browser.
echo Press Ctrl+C in this window to stop.
echo ============================================
echo.

%PY% lanos_windows.py

echo.
echo ============================================
echo  The script stopped. Any error is above.
echo ============================================
pause
