@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv
  if errorlevel 1 goto failed
)
if not exist ".venv\installed-v1" (
  .venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt
  if errorlevel 1 goto failed
  echo ok > ".venv\installed-v1"
)
.venv\Scripts\python.exe app.py
if errorlevel 1 goto failed
exit /b 0
:failed
echo Please check 64-bit Python 3.12, Tk, and the install output above.
pause
exit /b 1
