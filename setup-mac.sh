#!/bin/bash
# Instala tudo dentro desta pasta (runtime/venv). Precisa do python3 do Mac.
cd "$(dirname "$0")"
python3 -m venv runtime/venv
runtime/venv/bin/python -m pip install -r requirements.txt
runtime/venv/bin/python -m playwright install chromium
echo; echo "Pronto. Depois: runtime/venv/bin/python painel.py"
