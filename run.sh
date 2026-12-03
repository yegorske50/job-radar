#!/usr/bin/env sh
# Start Job Radar on http://localhost:8000
cd "$(dirname "$0")"
[ -d .venv ] && . .venv/bin/activate
python -m uvicorn app.server:app --host 127.0.0.1 --port 8000
