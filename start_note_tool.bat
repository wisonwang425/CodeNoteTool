@echo off
title CodeNoteTool
cd /d "%~dp0"
python -c "import flask" 2>nul
if errorlevel 1 (
    echo Flask not found, installing...
    python -m pip install flask
)
echo Starting CodeNoteTool at http://127.0.0.1:8642/
python app.py
pause
