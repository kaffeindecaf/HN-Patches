@echo off
cd /d "%~dp0"
python app.py --local --player Host
if errorlevel 1 pause
