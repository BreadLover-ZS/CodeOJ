@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1"
set "rc=%ERRORLEVEL%"
if /I not "%~1"=="--ci" pause
exit /b %rc%
