@echo off
setlocal
cd /d "%~dp0"

set "PY_EXE=C:\Users\Maheshkumar.Babu\AppData\Local\Python\pythoncore-3.14-64\python.exe"
if not exist "%PY_EXE%" (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        if exist "%%P" (
            "%%P" --version >nul 2>&1
            if not errorlevel 1 (
                set "PY_EXE=%%P"
                goto :found_python
            )
        )
    )
)

:found_python
if not exist "%PY_EXE%" (
    echo [ERROR] Python executable not found. Please install Python 3.11+ or update PY_EXE in start_app.bat.
    pause
    exit /b 1
)

REM Stop any existing server bound to port 8050 so restarts always load fresh code
for /f "tokens=5" %%A in ('netstat -ano ^| findstr ":8050 " ^| findstr "LISTENING"') do (
    echo Stopping previous server PID %%A on port 8050...
    taskkill /F /PID %%A >nul 2>&1
)

echo Using Python: %PY_EXE%
echo Starting Swing BO 61 Screener ^& Backtester on http://127.0.0.1:8050 ...

start "" cmd /c "timeout /t 2 /nobreak >nul && start http://127.0.0.1:8050"
"%PY_EXE%" -m uvicorn app.main:app --host 127.0.0.1 --port 8050

pause
