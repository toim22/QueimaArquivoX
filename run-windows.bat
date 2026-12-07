@echo off
cd /d "%~dp0"
title Queima de Arquivo X - rodar
set "PY=runtime\python\python.exe"
if not exist "%PY%" (
  echo Primeiro de dois cliques em instalar.bat: ele instala tudo dentro desta pasta.
  pause
  exit /b 1
)
"%PY%" x_cleaner.py run
pause
