@echo off
cd /d "%~dp0"
pip install -r requirements.txt
python web_app.py
pause
