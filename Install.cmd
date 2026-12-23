@echo off
setlocal
set "PYTHONUTF8=1"
where py.exe >nul 2>nul
if errorlevel 1 goto python
py -3 -I -X utf8 "%~dp0deploy\docker\manage.py" --open %*
goto done
:python
where python.exe >nul 2>nul
if errorlevel 1 (
  echo Python 3.10+ required. See docs\guide\install.md for Docker Compose.
  pause
  exit /b 1
)
python -I -X utf8 "%~dp0deploy\docker\manage.py" --open %*
:done
set "result=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %result%
