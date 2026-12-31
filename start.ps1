# SYSTEM -- OBS Broadcast Templates Launcher (PowerShell, pure ASCII for PS 5.1)
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

$ShowSettings = $false
$ResetScenes = $false
$LaunchObs = $false
$OpenBrowser = $false
$UpdateDeps = $false
$CustomConfig = ""

for ($i = 0; $i -lt $args.Count; $i++) {
    $a = [string]$args[$i]
    switch -Regex ($a) {
        '^--?settings$'     { $ShowSettings = $true }
        '^--?reset-scenes$' { $ResetScenes = $true }
        '^--?obs$'          { $LaunchObs = $true }
        '^--?open-browser$' { $OpenBrowser = $true }
        '^--?update-deps$'  { $UpdateDeps = $true }
        '^--?config$' {
            if (($i + 1) -ge $args.Count -or [string]::IsNullOrWhiteSpace($args[$i + 1])) {
                Write-Host "[!] Missing path after --config" -ForegroundColor Red
                exit 2
            }
            $i++
            $CustomConfig = [string]$args[$i]
        }
        '^(-h|--help)$' {
            Write-Host "Usage: .\start.ps1 [--obs] [--settings] [--open-browser] [--update-deps] [--reset-scenes] [--config <path>]"
            exit 0
        }
        default {
            Write-Host "[!] Unknown option: $a" -ForegroundColor Red
            Write-Host "    Use --help to see available options." -ForegroundColor Yellow
            exit 2
        }
    }
}

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "    SYSTEM -- OBS Broadcast Templates Launcher    " -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan

# 1. Detect Python 3.11+ (Embedded Portable or System / Virtualenv)
$PortablePython = Join-Path $ScriptDir "python\python.exe"
if (Test-Path $PortablePython) {
    $VenvPython = $PortablePython
    Write-Host "[*] Standalone portable mode: using bundled embedded Python." -ForegroundColor Yellow
    if ($UpdateDeps) {
        Write-Host "[!] Note: --update-deps is ignored in portable embedded Python mode." -ForegroundColor Yellow
    }
} else {
    $PythonCmd = $null
    $PythonPrefixArgs = @()
    if (Get-Command "py" -ErrorAction SilentlyContinue) {
        & py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $PythonCmd = "py"
            $PythonPrefixArgs = @("-3")
        }
    }
    if (-not $PythonCmd -and (Get-Command "python" -ErrorAction SilentlyContinue)) {
        & python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $PythonCmd = "python"
        }
    }
    if (-not $PythonCmd) {
        Write-Host "[!] Python 3.11+ not found. Please install Python 3.11+ from python.org" -ForegroundColor Red
        Write-Host "    (Make sure to check 'Add python.exe to PATH' during installation)" -ForegroundColor Yellow
        Read-Host "Press Enter to exit..."
        exit 1
    }

    # 2. Check virtualenv and auto-sync dependencies
    $VenvPython = Join-Path $ScriptDir "bridge\.venv\Scripts\python.exe"
    $VenvNew = $false
    if (-not (Test-Path $VenvPython)) {
        Write-Host "[*] Initializing virtual environment in bridge\.venv..." -ForegroundColor Yellow
        & $PythonCmd @PythonPrefixArgs -m venv "bridge\.venv"
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[!] Failed to create virtualenv in bridge\.venv." -ForegroundColor Red
            exit 1
        }
        & $VenvPython -m pip install --upgrade pip
        $VenvNew = $true
    } else {
        & $VenvPython -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[!] Existing bridge\.venv uses Python < 3.11. Remove bridge\.venv and re-run." -ForegroundColor Red
            exit 1
        }
    }
    $ReqFile = Join-Path $ScriptDir "bridge\requirements.txt"
    $StampFile = Join-Path $ScriptDir "bridge\.venv\.requirements.sha256"
    $ReqHash = (Get-FileHash $ReqFile -Algorithm SHA256).Hash.ToLower()
    $InstalledHash = if (Test-Path $StampFile) { (Get-Content $StampFile -Raw).Trim().ToLower() } else { "" }
    if ($VenvNew -or $UpdateDeps -or ($ReqHash -ne $InstalledHash)) {
        Write-Host "[*] Syncing Python dependencies from bridge\requirements.txt..." -ForegroundColor Yellow
        if ($UpdateDeps) {
            & $VenvPython -m pip install --upgrade -r $ReqFile
        } else {
            & $VenvPython -m pip install -r $ReqFile
        }
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[!] Failed to install dependencies from bridge\requirements.txt." -ForegroundColor Red
            exit 1
        }
        Set-Content -Path $StampFile -Value $ReqHash -NoNewline
        Write-Host "    [+] Dependencies are up to date." -ForegroundColor Green
    }
}

# 3. Check config.toml (only when not using a custom --config path)
$ConfigFile = Join-Path $ScriptDir "bridge\config.toml"
$ActiveConfig = if ($CustomConfig) { $CustomConfig } else { $ConfigFile }
if (-not $CustomConfig -and -not (Test-Path $ConfigFile)) {
    Write-Host "[*] Creating bridge\config.toml from template..." -ForegroundColor Yellow
    Copy-Item "bridge\config.example.toml" $ConfigFile
}

# Read configured host and port
$PortInfo = (& $VenvPython -c "import pathlib, sys, tomllib; p=pathlib.Path(sys.argv[1]); c=tomllib.loads(p.read_text(encoding='utf-8')) if p.exists() else {}; s=c.get('server',{}); h=str(s.get('host','127.0.0.1')).strip() or '127.0.0.1'; h='127.0.0.1' if h in ('0.0.0.0','::','[::]') else h; print(f'{h}|{int(s.get(\"port\",8787))}')" $ActiveConfig 2>$null)
$ServerHost = "127.0.0.1"
$ServerPort = 8787
if ($PortInfo -and $PortInfo.Contains("|")) {
    $Parts = $PortInfo.Split("|")
    $ServerHost = $Parts[0]
    [void][int]::TryParse($Parts[1], [ref]$ServerPort)
}
$HealthHost = if ($ServerHost.Contains(":") -and -not $ServerHost.StartsWith("[")) { "[$ServerHost]" } else { $ServerHost }

# 4. Safe scene collection handling
$ObsScenesDir = Join-Path $env:APPDATA "obs-studio\basic\scenes"
if (Test-Path $ObsScenesDir) {
    $DestFile = Join-Path $ObsScenesDir "SYSTEM.json"
    $PrevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if (-not (Test-Path $DestFile)) {
            Write-Host "[*] First run: importing SYSTEM scene collection to OBS..." -ForegroundColor Yellow
            & $VenvPython "obs\generate_collection.py" --port $ServerPort --out $DestFile 2>&1 | Out-Null
            Write-Host "    [+] Created $DestFile" -ForegroundColor Green
        } elseif ($ResetScenes) {
            $Ts = Get-Date -Format "yyyyMMdd_HHmmss"
            Write-Host "[!] Backing up existing scenes and restoring template defaults..." -ForegroundColor Yellow
            Copy-Item $DestFile "$DestFile.bak.$Ts" -Force
            & $VenvPython "obs\generate_collection.py" --port $ServerPort --out $DestFile 2>&1 | Out-Null
            Write-Host "    [+] Reset $DestFile to template defaults." -ForegroundColor Green
        } else {
            & $VenvPython "obs\sync_scenes.py" --target $DestFile --port $ServerPort 2>&1 | Out-Null
            if ($LASTEXITCODE -eq 0) {
                Write-Host "    [+] OBS scene collection synchronized: custom sources preserved." -ForegroundColor Green
            } else {
                Write-Host "    [!] OBS scene collection sync reported a warning." -ForegroundColor Yellow
            }
        }
    } finally {
        $ErrorActionPreference = $PrevEap
    }
}

Write-Host ""
Write-Host "  [+] Unified Server:   http://localhost:$ServerPort/" -ForegroundColor Green
Write-Host "  [+] Control Dock:     http://localhost:$ServerPort/dock" -ForegroundColor Green
Write-Host "  [+] Event WebSocket:  ws://localhost:$ServerPort/events" -ForegroundColor Green
if ($ShowSettings) {
    Write-Host "  [+] Settings Panel:   http://localhost:$ServerPort/settings" -ForegroundColor Green
}

$PyArgs = @("bridge\alerts_bridge.py")
if ($ShowSettings) { $PyArgs += "--settings" }
if ($OpenBrowser) { $PyArgs += "--open-browser" }
if ($CustomConfig) {
    $PyArgs += "--config"
    $PyArgs += ('"' + ($CustomConfig -replace '"', '\"') + '"')
}

Write-Host ""
Write-Host "==================================================" -ForegroundColor Cyan

if ($LaunchObs) {
    Write-Host "[*] Starting SYSTEM server in background..." -ForegroundColor Cyan
    $BridgeProc = Start-Process -FilePath $VenvPython -ArgumentList $PyArgs -NoNewWindow -PassThru
    try {
        $HealthUrl = "http://${HealthHost}:${ServerPort}/health"
        Write-Host "[*] Waiting for server on $HealthUrl..." -ForegroundColor Yellow
        $Ready = $false
        for ($i = 0; $i -lt 50; $i++) {
            if ($BridgeProc.HasExited) {
                Write-Host "    [!] SYSTEM server exited unexpectedly." -ForegroundColor Red
                exit 1
            }
            try {
                $Resp = Invoke-WebRequest -UseBasicParsing -Uri $HealthUrl -TimeoutSec 1
                if ($Resp.StatusCode -eq 200) {
                    $Ready = $true
                    break
                }
            } catch {}
            Start-Sleep -Milliseconds 200
        }
        if ($Ready -and -not $BridgeProc.HasExited) {
            Write-Host "    [+] Server is ready." -ForegroundColor Green
            Write-Host "[*] Launching OBS Studio..." -ForegroundColor Cyan
            $ObsExe = "$env:ProgramFiles\obs-studio\bin\64bit\obs64.exe"
            if (Test-Path $ObsExe) {
                Start-Process -FilePath $ObsExe -WorkingDirectory (Split-Path $ObsExe)
                Write-Host "    [+] OBS Studio launched." -ForegroundColor Green
            } elseif (Get-Command "obs64" -ErrorAction SilentlyContinue) {
                Start-Process -FilePath "obs64.exe"
                Write-Host "    [+] OBS Studio launched." -ForegroundColor Green
            } else {
                Write-Host "    [!] OBS Studio not found in $ObsExe or PATH. Please launch OBS manually." -ForegroundColor Yellow
            }
        } else {
            Write-Host "    [!] Bridge did not become ready; skipping OBS auto-launch." -ForegroundColor Red
        }
        Write-Host "[*] SYSTEM bridge running. Press Ctrl+C to stop."
        Wait-Process -Id $BridgeProc.Id
    } finally {
        if ($BridgeProc -and -not $BridgeProc.HasExited) {
            Stop-Process -Id $BridgeProc.Id -Force -ErrorAction SilentlyContinue
        }
    }
} else {
    Write-Host "[*] Starting SYSTEM server... (Press Ctrl+C to stop)"
    Write-Host ""
    & $VenvPython @PyArgs
}
