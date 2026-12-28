@echo off
cd /d "%~dp0"
title Instalar Pliego
powershell -NoProfile -ExecutionPolicy Bypass -File instalar.ps1
pause
