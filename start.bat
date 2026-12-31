@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion

cd /d "%~dp0"

echo ==================================================
echo     SYSTEM -- OBS Broadcast Templates Launcher
echo ==================================================

set "SHOW_SETTINGS=0"
set "RESET_SCENES=0"
set "LAUNCH_OBS=0"
set "OPEN_BROWSER=0"
set "UPDATE_DEPS=0"
set "CUSTOM_CONFIG="

:parse_args
if "%~1"=="" goto done_args
if /i "%~1"=="--settings" (
    set "SHOW_SETTINGS=1"
    shift
    goto parse_args
)
if /i "%~1"=="--reset-scenes" (
    set "RESET_SCENES=1"
    shift
    goto parse_args
)
if /i "%~1"=="--obs" (
    set "LAUNCH_OBS=1"
    shift
    goto parse_args
)
if /i "%~1"=="--open-browser" (
    set "OPEN_BROWSER=1"
    shift
    goto parse_args
)
if /i "%~1"=="--update-deps" (
    set "UPDATE_DEPS=1"
    shift
    goto parse_args
)
if /i "%~1"=="--config" (
    if "%~2"=="" (
        echo [!] Missing path after --config
        exit /b 2
    )
    set "CUSTOM_CONFIG=%~2"
    shift
    shift
    goto parse_args
)
if /i "%~1"=="-h" goto show_help
if /i "%~1"=="--help" goto show_help
echo [!] Unknown option: %~1
echo     Use --help to see available options.
exit /b 2

:show_help
echo Usage: start.bat [--obs] [--settings] [--open-browser] [--update-deps] [--reset-scenes] [--config ^<path^>]
exit /b 0

:done_args

:: 1. Detect Python 3.11+ (Embedded Portable or py -3 / python)
if exist "python\python.exe" (
    set "PYTHON_EXE=python\python.exe"
    echo [*] Standalone portable mode: using bundled embedded Python.
    if "%UPDATE_DEPS%"=="1" (
        echo [!] Note: --update-deps is ignored in portable embedded Python mode.
    )
    goto python_ready
)

set "PY_CMD="
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
    if not errorlevel 1 set "PY_CMD=py -3"
)
if "%PY_CMD%"=="" (
    where python >nul 2>nul
    if not errorlevel 1 (
        python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
        if not errorlevel 1 set "PY_CMD=python"
    )
)
if "%PY_CMD%"=="" (
    echo [!] Python 3.11+ not found. Please install Python 3.11+ from python.org
    echo     ^(Make sure to check "Add python.exe to PATH" during installation^)
    echo.
    pause
    exit /b 1
)

:: 2. Check virtualenv and auto-sync dependencies
set "VENV_NEW=0"
if not exist "bridge\.venv\Scripts\python.exe" (
    echo [*] Initializing virtual environment in bridge\.venv...
    %PY_CMD% -m venv bridge\.venv
    if errorlevel 1 (
        echo [!] Failed to create virtualenv in bridge\.venv.
        pause
        exit /b 1
    )
    "bridge\.venv\Scripts\python.exe" -m pip install --upgrade pip
    set "VENV_NEW=1"
)
set "PYTHON_EXE=bridge\.venv\Scripts\python.exe"

"%PYTHON_EXE%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
    echo [!] Existing bridge\.venv uses Python ^< 3.11. Please remove bridge\.venv and re-run start.bat.
    pause
    exit /b 1
)

set "STAMP_FILE=bridge\.venv\.requirements.sha256"
set "REQ_HASH="
for /f "usebackq delims=" %%H in (`call "%PYTHON_EXE%" -c "import hashlib, pathlib; print(hashlib.sha256(pathlib.Path('bridge/requirements.txt').read_bytes()).hexdigest())"`) do set "REQ_HASH=%%H"
set "INSTALLED_HASH="
if exist "%STAMP_FILE%" (
    set /p INSTALLED_HASH=<"%STAMP_FILE%"
)
set "NEED_SYNC=0"
if "%VENV_NEW%"=="1" set "NEED_SYNC=1"
if "%UPDATE_DEPS%"=="1" set "NEED_SYNC=1"
if not "%REQ_HASH%"=="%INSTALLED_HASH%" set "NEED_SYNC=1"
if "%NEED_SYNC%"=="1" (
    echo [*] Syncing Python dependencies from bridge\requirements.txt...
    if "%UPDATE_DEPS%"=="1" (
        "%PYTHON_EXE%" -m pip install --upgrade -r bridge\requirements.txt
    ) else (
        "%PYTHON_EXE%" -m pip install -r bridge\requirements.txt
    )
    if errorlevel 1 (
        echo [!] Failed to install dependencies from requirements.txt.
        pause
        exit /b 1
    )
    >"%STAMP_FILE%" echo %REQ_HASH%
    echo     [+] Dependencies are up to date.
)

:python_ready

:: 3. Check config.toml (only when not using a custom --config path)
set "ACTIVE_CONFIG=bridge\config.toml"
if not "%CUSTOM_CONFIG%"=="" set "ACTIVE_CONFIG=%CUSTOM_CONFIG%"
if "%CUSTOM_CONFIG%"=="" (
    if not exist "bridge\config.toml" (
        echo [*] Creating bridge\config.toml from template...
        copy bridge\config.example.toml bridge\config.toml >nul
    )
)

:: Read configured host and port
set "SERVER_HOST=127.0.0.1"
set "SERVER_PORT=8787"
for /f "usebackq tokens=1,2 delims=|" %%A in (`call "%PYTHON_EXE%" -c "import pathlib, sys, tomllib; p=pathlib.Path(sys.argv[1]); c=tomllib.loads(p.read_text(encoding='utf-8')) if p.exists() else {}; s=c.get('server',{}); h=str(s.get('host','127.0.0.1')).strip() or '127.0.0.1'; h='127.0.0.1' if h in ('0.0.0.0','::','[::]') else h; print(h+'|'+str(int(s.get('port',8787))))" "%ACTIVE_CONFIG%"`) do (
    set "SERVER_HOST=%%A"
    set "SERVER_PORT=%%B"
)

:: 4. Safe scene collection handling for Windows OBS
set "OBS_SCENES_DIR=%APPDATA%\obs-studio\basic\scenes"
if exist "%OBS_SCENES_DIR%" (
    if not exist "%OBS_SCENES_DIR%\SYSTEM.json" (
        echo [*] First run: importing SYSTEM scene collection to OBS...
        "%PYTHON_EXE%" obs\generate_collection.py --port %SERVER_PORT% --out "%OBS_SCENES_DIR%\SYSTEM.json" >nul 2>nul
        echo     [+] Created %OBS_SCENES_DIR%\SYSTEM.json
    ) else if "%RESET_SCENES%"=="1" (
        echo [!] Backing up existing scenes and restoring template defaults...
        set "TS=backup"
        for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"`) do set "TS=%%I"
        copy "%OBS_SCENES_DIR%\SYSTEM.json" "%OBS_SCENES_DIR%\SYSTEM.json.bak.%TS%" >nul 2>nul
        "%PYTHON_EXE%" obs\generate_collection.py --port %SERVER_PORT% --out "%OBS_SCENES_DIR%\SYSTEM.json" >nul 2>nul
        echo     [+] Reset %OBS_SCENES_DIR%\SYSTEM.json to template defaults.
    ) else (
        "%PYTHON_EXE%" obs\sync_scenes.py --target "%OBS_SCENES_DIR%\SYSTEM.json" --port %SERVER_PORT% >nul 2>nul
        if not errorlevel 1 (
            echo     [+] OBS scene collection synchronized: custom sources preserved.
        ) else (
            echo     [!] OBS scene collection sync reported a warning.
        )
    )
)

echo.
echo   [+] Unified Server:   http://localhost:%SERVER_PORT%/
echo   [+] Control Dock:     http://localhost:%SERVER_PORT%/dock
echo   [+] Event WebSocket:  ws://localhost:%SERVER_PORT%/events
if "%SHOW_SETTINGS%"=="1" (
    echo   [+] Settings Panel:   http://localhost:%SERVER_PORT%/settings
)
echo.
echo   [!] In OBS Studio:
echo       1. Scene Collection -^> select 'SYSTEM Broadcast Templates'
echo       2. Docks -^> Custom Browser Docks:
echo          Name: SYSTEM Dock, URL: http://localhost:%SERVER_PORT%/dock
echo ==================================================
echo [*] Starting SYSTEM server... ^(Press Ctrl+C to stop^)
echo.

if "%LAUNCH_OBS%"=="1" (
    echo [*] Scheduling OBS Studio launch once bridge /health is ready...
    start "" /b powershell -NoProfile -Command "$ready = $false; for ($i=0; $i -lt 50; $i++) { try { $r = Invoke-WebRequest -UseBasicParsing -Uri 'http://%SERVER_HOST%:%SERVER_PORT%/health' -TimeoutSec 1; if ($r.StatusCode -eq 200) { $ready = $true; break } } catch {}; Start-Sleep -Milliseconds 200 }; if ($ready) { $obs = Join-Path $env:ProgramFiles 'obs-studio\bin\64bit\obs64.exe'; if (Test-Path $obs) { Start-Process -FilePath $obs -WorkingDirectory (Split-Path $obs) } elseif (Get-Command obs64 -ErrorAction SilentlyContinue) { Start-Process -FilePath 'obs64.exe' } }"
)

set "PY_ARGS="
if "%SHOW_SETTINGS%"=="1" set "PY_ARGS=%PY_ARGS% --settings"
if "%OPEN_BROWSER%"=="1" set "PY_ARGS=%PY_ARGS% --open-browser"

if "%CUSTOM_CONFIG%"=="" (
    "%PYTHON_EXE%" bridge\alerts_bridge.py %PY_ARGS%
) else (
    "%PYTHON_EXE%" bridge\alerts_bridge.py %PY_ARGS% --config "%CUSTOM_CONFIG%"
)
