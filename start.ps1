# SYSTEM — OBS Broadcast Templates Launcher (PowerShell)
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

$ShowSettings = ($args -contains "--settings") -or ($args -contains "-settings")
$ResetScenes = ($args -contains "--reset-scenes") -or ($args -contains "-reset-scenes")
$LaunchObs = ($args -contains "--obs") -or ($args -contains "-obs")
$OpenBrowser = ($args -contains "--open-browser") -or ($args -contains "-open-browser")
$UpdateDeps = ($args -contains "--update-deps") -or ($args -contains "-update-deps")
if (($args -contains "-h") -or ($args -contains "--help")) {
    Write-Host "Usage: .\start.ps1 [--obs] [--settings] [--open-browser] [--update-deps] [--reset-scenes] [--config <path>]"
    exit 0
}

$CustomConfig = ""
for ($i = 0; $i -lt $args.Count; $i++) {
    if ($args[$i] -eq "--config" -or $args[$i] -eq "-config") {
        if (($i + 1) -ge $args.Count -or [string]::IsNullOrWhiteSpace($args[$i + 1])) {
            Write-Host "[!] Missing path after --config" -ForegroundColor Red
            exit 1
        }
        $CustomConfig = $args[$i + 1]
    }
}

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "    SYSTEM — OBS Broadcast Templates Launcher     " -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan

# 1. Detect Python (Embedded Portable or System / Virtualenv)
$PortablePython = Join-Path $ScriptDir "python\python.exe"
if (Test-Path $PortablePython) {
    $VenvPython = $PortablePython
    Write-Host "[*] Standalone portable mode: using bundled embedded Python." -ForegroundColor Yellow
    if ($UpdateDeps) {
        Write-Host "[!] Note: --update-deps is ignored in portable embedded Python mode." -ForegroundColor Yellow
    }
} else {
    $PythonCmd = if (Get-Command "python" -ErrorAction SilentlyContinue) { "python" }
                 elseif (Get-Command "py" -ErrorAction SilentlyContinue) { "py" }
                 else {
                     Write-Host "[!] Python 3 not found. Please install Python 3.10+ from python.org" -ForegroundColor Red
                     Write-Host "    (Make sure to check 'Add python.exe to PATH' during installation)" -ForegroundColor Yellow
                     Read-Host "Press Enter to exit..."
                     exit 1
                 }

    # 2. Check virtualenv and auto-sync dependencies
    $VenvPython = Join-Path $ScriptDir "bridge\.venv\Scripts\python.exe"
    $VenvPip = Join-Path $ScriptDir "bridge\.venv\Scripts\pip.exe"
    $VenvNew = $false
    if (-not (Test-Path $VenvPython)) {
        Write-Host "[*] Initializing virtual environment in bridge\.venv..." -ForegroundColor Yellow
        & $PythonCmd -m venv "bridge\.venv"
        & $VenvPip install --upgrade pip
        $VenvNew = $true
    }
    $ReqFile = Join-Path $ScriptDir "bridge\requirements.txt"
    $StampFile = Join-Path $ScriptDir "bridge\.venv\.requirements.sha256"
    $ReqHash = (Get-FileHash $ReqFile -Algorithm SHA256).Hash.ToLower()
    $InstalledHash = if (Test-Path $StampFile) { (Get-Content $StampFile -Raw).Trim().ToLower() } else { "" }
    if ($VenvNew -or $UpdateDeps -or ($ReqHash -ne $InstalledHash)) {
        Write-Host "[*] Syncing Python dependencies from bridge\requirements.txt..." -ForegroundColor Yellow
        if ($UpdateDeps) {
            & $VenvPip install --upgrade -r $ReqFile
        } else {
            & $VenvPip install -r $ReqFile
        }
        Set-Content -Path $StampFile -Value $ReqHash -NoNewline
        Write-Host "    [✓] Dependencies are up to date." -ForegroundColor Green
    }
}

# 3. Check config.toml (only when not using a custom --config path)
$ConfigFile = Join-Path $ScriptDir "bridge\config.toml"
if (-not $CustomConfig -and -not (Test-Path $ConfigFile)) {
    Write-Host "[*] Creating bridge\config.toml from template..." -ForegroundColor Yellow
    Copy-Item "bridge\config.example.toml" $ConfigFile
}

# 4. Safe scene collection handling (guard stderr on Windows PowerShell 5.1)
$ObsScenesDir = Join-Path $env:APPDATA "obs-studio\basic\scenes"
if (Test-Path $ObsScenesDir) {
    $DestFile = Join-Path $ObsScenesDir "SYSTEM.json"
    $PrevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if (-not (Test-Path $DestFile)) {
            Write-Host "[*] First run: importing SYSTEM scene collection to OBS..." -ForegroundColor Yellow
            & $VenvPython "obs\generate_collection.py" 2>&1 | Out-Null
            Copy-Item "obs\SYSTEM_Scene_Collection.json" $DestFile -ErrorAction SilentlyContinue
            Write-Host "    [✓] Created $DestFile" -ForegroundColor Green
        } elseif ($ResetScenes) {
            $Ts = Get-Date -Format "yyyyMMdd_HHmmss"
            Write-Host "[!] Backing up existing scenes and restoring template defaults..." -ForegroundColor Yellow
            Copy-Item $DestFile "$DestFile.bak.$Ts" -Force
            & $VenvPython "obs\generate_collection.py" 2>&1 | Out-Null
            Copy-Item "obs\SYSTEM_Scene_Collection.json" $DestFile -Force
            Write-Host "    [✓] Reset $DestFile to template defaults." -ForegroundColor Green
        } else {
            & $VenvPython "obs\sync_scenes.py" --target $DestFile 2>&1 | Out-Null
            if ($LASTEXITCODE -eq 0) {
                Write-Host "    [✓] OBS scene collection synchronized: custom sources preserved." -ForegroundColor Green
            } else {
                Write-Host "    [!] OBS scene collection sync reported a warning." -ForegroundColor Yellow
            }
        }
    } finally {
        $ErrorActionPreference = $PrevEap
    }
}

Write-Host ""
Write-Host "  [✓] Unified Server:   http://localhost:8787/" -ForegroundColor Green
Write-Host "  [✓] Control Dock:     http://localhost:8787/dock" -ForegroundColor Green
Write-Host "  [✓] Event WebSocket:  ws://localhost:8787/events" -ForegroundColor Green
if ($ShowSettings) {
    Write-Host "  [✓] Settings Panel:   http://localhost:8787/settings" -ForegroundColor Green
}

$PyArgs = @("bridge\alerts_bridge.py")
if ($ShowSettings) { $PyArgs += "--settings" }
if ($OpenBrowser) { $PyArgs += "--open-browser" }
if ($CustomConfig) {
    $PyArgs += "--config"
    $PyArgs += $CustomConfig
}

Write-Host ""
Write-Host "==================================================" -ForegroundColor Cyan

if ($LaunchObs) {
    Write-Host "[*] Starting SYSTEM server in background..." -ForegroundColor Cyan
    $BridgeProc = Start-Process -FilePath $VenvPython -ArgumentList $PyArgs -NoNewWindow -PassThru
    try {
        Write-Host "[*] Waiting for server on http://127.0.0.1:8787/health..." -ForegroundColor Yellow
        $Ready = $false
        for ($i = 0; $i -lt 50; $i++) {
            if ($BridgeProc.HasExited) {
                Write-Host "    [!] SYSTEM server exited unexpectedly." -ForegroundColor Red
                exit 1
            }
            try {
                $Resp = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8787/health" -TimeoutSec 1
                if ($Resp.StatusCode -eq 200) {
                    $Ready = $true
                    break
                }
            } catch {}
            Start-Sleep -Milliseconds 200
        }
        if ($Ready) {
            Write-Host "    [✓] Server is ready." -ForegroundColor Green
        }
        Write-Host "[*] Launching OBS Studio..." -ForegroundColor Cyan
        $ObsExe = "$env:ProgramFiles\obs-studio\bin\64bit\obs64.exe"
        if (Test-Path $ObsExe) {
            Start-Process -FilePath $ObsExe -WorkingDirectory (Split-Path $ObsExe)
            Write-Host "    [✓] OBS Studio launched." -ForegroundColor Green
        } elseif (Get-Command "obs64" -ErrorAction SilentlyContinue) {
            Start-Process -FilePath "obs64.exe"
            Write-Host "    [✓] OBS Studio launched." -ForegroundColor Green
        } else {
            Write-Host "    [!] OBS Studio not found in $ObsExe or PATH. Please launch OBS manually." -ForegroundColor Yellow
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
