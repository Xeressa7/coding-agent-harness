@echo off
cd /d "%~dp0"
uv run openhood desktop %*
if errorlevel 1 pause
