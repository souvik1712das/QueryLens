@echo off
setlocal
cd /d "%~dp0"

echo.
echo === QueryLens - local launcher ===
echo.

rem Resolve the project virtual environment (it sits next to this repo folder).
for %%I in ("%~dp0..") do set "PARENT=%%~fI"
set "PY=%PARENT%\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

rem Load KEY : VALUE or KEY=VALUE entries from querylens\env, if present.
set "ENVFILE=%~dp0querylens\env"
if exist "%ENVFILE%" (
    echo Loading settings from querylens\env
    for /f "usebackq delims=" %%L in ("%ENVFILE%") do call :loadenv "%%L"
) else (
    echo No querylens\env found; using the current process environment.
)

rem Local defaults. Values already in the environment or env file win.
if not defined QUERYLENS_ES_HOST set "QUERYLENS_ES_HOST=https://your-elasticsearch-cluster.com/elasticsearch"
if not defined QUERYLENS_MODEL set "QUERYLENS_MODEL=qwen2.5-coder:7b"
if not defined QUERYLENS_DIALECT set "QUERYLENS_DIALECT=auto"
if not defined QUERYLENS_API_HOST set "QUERYLENS_API_HOST=127.0.0.1"
if not defined QUERYLENS_API_PORT set "QUERYLENS_API_PORT=8000"

"%PY%" -c "import fastapi, uvicorn, requests" >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python dependencies are missing. Activate the project venv or install requirements.
    exit /b 1
)

rem The API serves web\dist when it exists; build it once if needed.
if exist "web\dist\index.html" goto :webready
echo Building the web client ...
where npm >nul 2>&1
if errorlevel 1 (
    echo ERROR: npm was not found, so web\dist cannot be built.
    exit /b 1
)
pushd web
call npm run build
set "BUILD_RC=%ERRORLEVEL%"
popd
if not "%BUILD_RC%"=="0" (
    echo ERROR: npm run build failed.
    exit /b 1
)
:webready

echo.
echo API URL : http://%QUERYLENS_API_HOST%:%QUERYLENS_API_PORT%
echo ES host : %QUERYLENS_ES_HOST%
echo Model   : %QUERYLENS_MODEL%
echo Index   : xp2p_logging_unique_txn  ^(time field: transaction_datetime^)
echo Press Ctrl+C to stop the API.
echo.

rem Open the browser shortly after the server starts, unless suppressed.
if defined QUERYLENS_NO_BROWSER goto :nobrowser
start "" /b cmd /c "ping -n 5 127.0.0.1 >nul 2>&1 & start "" http://%QUERYLENS_API_HOST%:%QUERYLENS_API_PORT%"
:nobrowser

"%PY%" -m querylens.api
exit /b %ERRORLEVEL%

:loadenv
set "RAW=%~1"
if not defined RAW goto :eof
if "%RAW:~0,1%"=="#" goto :eof
set "KEY="
set "VALUE="
rem Split on whichever comes first, ':' or '='. The '*' token keeps the rest,
rem including colons inside a URL or equals signs inside a value.
for /f "tokens=1,* delims=:=" %%A in ("%RAW%") do (
    set "KEY=%%A"
    set "VALUE=%%B"
)
if not defined KEY goto :eof
set "KEY=%KEY: =%"
if not defined VALUE goto :eof
for /f "tokens=*" %%V in ("%VALUE%") do set "VALUE=%%V"
if not defined VALUE goto :eof
set "%KEY%=%VALUE%"
echo   loaded %KEY%
goto :eof
