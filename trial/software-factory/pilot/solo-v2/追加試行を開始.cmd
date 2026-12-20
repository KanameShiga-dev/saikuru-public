@echo off
cd /d "%~dp0"
python -B -X utf8 record.py --new
if errorlevel 1 pause
