@echo off
cd /d "%~dp0"
schtasks /create /tn "QuizServer" /tr "\"%~dp0start.bat\"" /sc onlogon /f
if %errorlevel%==0 (
  echo.
  echo OK: The quiz server will start automatically when you log in to Windows.
  echo To remove: schtasks /delete /tn "QuizServer" /f
) else (
  echo.
  echo FAILED. Right-click this file and choose "Run as administrator".
)
pause
