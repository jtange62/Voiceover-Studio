@echo off
rem Starts Voiceover Studio and opens it in your browser.
cd /d "%~dp0"
start "" http://localhost:8321
uv run --extra local uvicorn app.main:app --port 8321
