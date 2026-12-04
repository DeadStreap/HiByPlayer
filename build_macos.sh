#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3.12}"
command -v "$PY" >/dev/null 2>&1 || PY=python3.11
command -v "$PY" >/dev/null 2>&1 || PY=python3

if [ ! -x .venv-build/bin/python ]; then
  "$PY" -m venv .venv-build
fi
.venv-build/bin/python -m pip install --upgrade pip
.venv-build/bin/python -m pip install -r requirements-build.txt
.venv-build/bin/pyinstaller --noconfirm HiByPlayer.spec

echo "Готово: dist/HiByPlayer.app"
