@echo off
cd /d "%~dp0"
title Instalar Queima de Arquivo X
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar.ps1"
pause
