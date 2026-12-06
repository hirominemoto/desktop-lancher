@echo off
rem Update the launcher to the latest version (data and nippo folders are never touched).
cd /d "%~dp0"
start "" pyw "%~dp0updater.py"
