@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 server.py make-codes
) else (
  python server.py make-codes
)
pause
