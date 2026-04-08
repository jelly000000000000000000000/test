@echo off
setlocal

cd /d "%~dp0"

if not exist "logs" mkdir "logs"

echo [%date% %time%] Starting watcher >> "logs\watcher.log"
"venv\Scripts\python.exe" "main.py" >> "logs\watcher.log" 2>&1
