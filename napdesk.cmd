@echo off
rem Starts Nap Desk without a console window. Errors go to %USERPROFILE%\ClaudeQueue\napdesk.log
if exist "C:\Python315\pythonw.exe" (
  start "" "C:\Python315\pythonw.exe" "%~dp0napdesk.py"
) else (
  start "" pyw "%~dp0napdesk.py"
)
