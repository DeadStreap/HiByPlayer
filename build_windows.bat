@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv-build\Scripts\python.exe" (
  py -3.12 -m venv .venv-build 2>nul
  if errorlevel 1 py -3.11 -m venv .venv-build
  if errorlevel 1 py -3 -m venv .venv-build
)
if not exist ".venv-build\Scripts\python.exe" (
  echo Не найден Python 3.11-3.13. Установите Python с python.org.
  exit /b 1
)

call ".venv-build\Scripts\activate.bat"
python -m pip install --upgrade pip
pip install -r requirements-build.txt
pyinstaller --noconfirm HiByPlayer.spec

echo Готово: dist\HiByPlayer.exe
