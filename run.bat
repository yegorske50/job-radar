@echo off
REM Start Job Radar on http://localhost:8000
cd /d "%~dp0"
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat
python -m uvicorn app.server:app --host 127.0.0.1 --port 8000
