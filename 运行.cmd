@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYW="
where pyw >nul 2>nul && set "PYW=pyw"
if not defined PYW where pythonw >nul 2>nul && set "PYW=pythonw"
set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY where python >nul 2>nul && set "PY=python"
if "%~1"=="" goto gui
if not defined PY goto nopython
"%PY%" -X utf8 -m minas_root %*
set RC=%ERRORLEVEL%
if not "%RC%"=="0" (
  echo.
  echo exit code %RC% -- send the lines above to the maintainer.
  pause
)
exit /b %RC%
:gui
if defined PYW (
  start "" "%PYW%" -X utf8 -m minas_root --gui
  exit /b 0
)
if not defined PY goto nopython
"%PY%" -X utf8 -m minas_root --gui
set RC=%ERRORLEVEL%
if not "%RC%"=="0" (
  echo.
  echo exit code %RC% -- send the lines above to the maintainer.
  pause
)
exit /b %RC%
:nopython
echo Python 3.9 - 3.14 not found. Install it (Add to PATH) and run this again.
pause
exit /b 3
