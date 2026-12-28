@echo off
rem Apartment Hunter launcher for Windows (the Mac launcher is start.command).
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo First run: setting things up...
  py -3 -m venv .venv || python -m venv .venv || (echo Python 3.9+ is required: https://www.python.org/downloads/ & pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
)
rem Install dependencies whenever requirements.txt changes
fc /b requirements.txt ".venv\requirements.installed" >nul 2>&1 || (
  ".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt || (pause & exit /b 1)
  copy /y requirements.txt ".venv\requirements.installed" >nul
)
".venv\Scripts\python.exe" -m apthunter %*
pause
