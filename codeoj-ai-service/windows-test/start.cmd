@echo off
setlocal
cd /d "%~dp0"
set "COMPOSE_FILE=compose.yaml"
set "COMPOSE_DISABLE_ENV_FILE=1"
set "COMPOSE_PROJECT_NAME=ojtest%RANDOM%%RANDOM%%RANDOM%"
set "RUN_PASSWORD=%RANDOM%%RANDOM%%RANDOM%%RANDOM%%RANDOM%t"
set "LOG=%CD%\result-%COMPOSE_PROJECT_NAME%.txt"
echo Testing CodeOJ AI. First build can take several minutes.
echo Project %COMPOSE_PROJECT_NAME% > "%LOG%"
docker compose version >> "%LOG%" 2>&1 || goto fail
docker info --format "{{.OSType}}" >> "%LOG%" 2>&1 || goto fail
findstr /x "linux" "%LOG%" >nul || goto fail
echo Building and running. Log: "%LOG%"
docker compose up --build --abort-on-container-exit --exit-code-from check --no-color --attach check check >> "%LOG%" 2>&1
set "RESULT=%ERRORLEVEL%"
docker compose down -v --timeout 10 >> "%LOG%" 2>&1
if errorlevel 1 goto fail
if not "%RESULT%"=="0" goto fail
findstr /C:"PASS: worker integration" "%LOG%" >nul || goto fail
echo PASS - worker integration only
goto end
:fail
echo NOT PASSED - check Docker Desktop, Linux containers and log.
:end
echo Log: "%LOG%"
pause
