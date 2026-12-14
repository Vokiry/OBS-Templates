# SYSTEM — OBS Broadcast Templates Launcher (PowerShell)
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

$ShowSettings = ($args -contains "--settings") -or ($args -contains "-settings")
$ResetScenes = ($args -contains "--reset-scenes") -or ($args -contains "-reset-scenes")
$LaunchObs = ($args -contains "--obs") -or ($args -contains "-obs")
$OpenBrowser = ($args -contains "--open-browser") -or ($args -contains "-open-browser")
$UpdateDeps = ($args -contains "--update-deps") -or ($args -contains "-update-deps")

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "    SYSTEM — OBS Broadcast Templates Launcher     " -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan

# 1. Detect Python (Embedded Portable or System / Virtualenv)
$PortablePython = Join-Path $ScriptDir "python\python.exe"
if (Test-Path $PortablePython) {
    $VenvPython = $PortablePython
    Write-Host "[*] Standalone portable mode: using bundled embedded Python." -ForegroundColor Yellow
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

# 3. Check config.toml
$ConfigFile = Join-Path $ScriptDir "bridge\config.toml"
if (-not (Test-Path $ConfigFile)) {
    Write-Host "[*] Creating bridge\config.toml from template..." -ForegroundColor Yellow
    Copy-Item "bridge\config.example.toml" $ConfigFile
}

# 4. Safe scene collection handling
$ObsScenesDir = Join-Path $env:APPDATA "obs-studio\basic\scenes"
if (Test-Path $ObsScenesDir) {
    $DestFile = Join-Path $ObsScenesDir "SYSTEM.json"
    if (-not (Test-Path $DestFile)) {
        Write-Host "[*] First run: importing SYSTEM scene collection to OBS..." -ForegroundColor Yellow
        & $VenvPython "obs\generate_collection.py" | Out-Null
        Copy-Item "obs\SYSTEM_Scene_Collection.json" $DestFile -ErrorAction SilentlyContinue
        Write-Host "    [✓] Created $DestFile" -ForegroundColor Green
    } elseif ($ResetScenes) {
        $Ts = Get-Date -Format "yyyyMMdd_HHmmss"
        Write-Host "[!] Backing up existing scenes and restoring template defaults..." -ForegroundColor Yellow
        Copy-Item $DestFile "$DestFile.bak.$Ts" -Force
        & $VenvPython "obs\generate_collection.py" | Out-Null
        Copy-Item "obs\SYSTEM_Scene_Collection.json" $DestFile -Force
        Write-Host "    [✓] Reset $DestFile to template defaults." -ForegroundColor Green
    } else {
        & $VenvPython "obs\sync_scenes.py" --target $DestFile | Out-Null
        Write-Host "    [✓] OBS scene collection synchronized: custom sources preserved." -ForegroundColor Green
    }
}

Write-Host ""
Write-Host "  [✓] Unified Server:   http://localhost:8787/" -ForegroundColor Green
Write-Host "  [✓] Control Dock:     http://localhost:8787/dock" -ForegroundColor Green
Write-Host "  [✓] Event WebSocket:  ws://localhost:8787/events" -ForegroundColor Green
if ($ShowSettings) {
    Write-Host "  [✓] Settings Panel:   http://localhost:8787/settings" -ForegroundColor Green
}
if ($LaunchObs) {
    Write-Host "[*] Launching OBS Studio..." -ForegroundColor Cyan
    $ObsExe = "$env:ProgramFiles\obs-studio\bin\64bit\obs64.exe"
    if (Test-Path $ObsExe) {
        Start-Process -FilePath $ObsExe -WorkingDirectory (Split-Path $ObsExe)
        Write-Host "    [✓] OBS Studio launched." -ForegroundColor Green
    } else {
        Write-Host "    [!] OBS Studio not found in $ObsExe. Please launch OBS manually." -ForegroundColor Yellow
    }
}

$PyArgs = @()
if ($ShowSettings) { $PyArgs += "--settings" }
if ($OpenBrowser) { $PyArgs += "--open-browser" }
for ($i = 0; $i -lt $args.Count; $i++) {
    if (($args[$i] -eq "--config" -or $args[$i] -eq "-config") -and ($i + 1) -lt $args.Count) {
        $PyArgs += "--config"
        $PyArgs += $args[$i + 1]
    }
}

Write-Host ""
Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "[*] Starting SYSTEM server... (Press Ctrl+C to stop)"
Write-Host ""

& $VenvPython "bridge\alerts_bridge.py" $PyArgs
