@echo off
rem Builds the Windows desktop app into "dist\Voiceover Studio\".
cd /d "%~dp0"
uv run --extra local --extra desktop pyinstaller desktop.spec --noconfirm
