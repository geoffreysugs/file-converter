@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe (
  echo Installing, please wait...
  py -3 -m venv .venv
  .venv\Scripts\python -m pip install -r requirements.txt || (pause & exit /b 1)
)
start "" .venv\Scripts\pythonw.exe app.py %*
