#!/usr/bin/env bash
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

LAUNCH_OBS=false
RESET_SCENES=false
ENABLE_SETTINGS=false
OPEN_BROWSER=false
UPDATE_DEPS=false
CUSTOM_CONFIG=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --obs)
      LAUNCH_OBS=true
      ;;
    --reset-scenes)
      RESET_SCENES=true
      ;;
    --settings)
      ENABLE_SETTINGS=true
      ;;
    --open-browser)
      OPEN_BROWSER=true
      ;;
    --update-deps)
      UPDATE_DEPS=true
      ;;
    --config)
      if [ -z "${2:-}" ]; then
        echo "[!] Missing path after --config"
        exit 1
      fi
      CUSTOM_CONFIG="$2"
      shift
      ;;
    -h|--help)
      echo "SYSTEM Broadcast Templates — Launcher"
      echo ""
      echo "Usage: ./start.sh [options]"
      echo ""
      echo "Options:"
      echo "  --obs            Start OBS Studio (with QT_QPA_PLATFORM=xcb) once bridge is ready"
      echo "  --settings       Launch web configuration panel at http://localhost:8787/settings"
      echo "  --open-browser   Automatically open settings or dock in the default browser"
      echo "  --config <path>  Use an alternate TOML configuration file"
      echo "  --update-deps    Force re-install/update Python dependencies from requirements.txt"
      echo "  --reset-scenes   Force restore OBS scenes from template (backs up existing SYSTEM.json)"
      echo "  -h, --help       Show this help message"
      exit 0
      ;;
  esac
  shift
done

echo "=================================================="
echo "    SYSTEM — OBS Broadcast Templates Launcher     "
echo "=================================================="

# 1. Check Python
if ! command -v python3 &>/dev/null; then
  echo "[!] Python 3 not found. Please install Python 3.10+"
  exit 1
fi

# 2. Check virtualenv and auto-sync dependencies (first run or requirements.txt changed)
VENV_NEW=false
if [ ! -x "bridge/.venv/bin/python" ]; then
  echo "[*] Initializing virtual environment in bridge/.venv..."
  python3 -m venv bridge/.venv
  ./bridge/.venv/bin/pip install --upgrade pip
  VENV_NEW=true
fi

REQ_FILE="bridge/requirements.txt"
STAMP_FILE="bridge/.venv/.requirements.sha256"
REQ_HASH="$(./bridge/.venv/bin/python -c 'import hashlib, pathlib; print(hashlib.sha256(pathlib.Path("bridge/requirements.txt").read_bytes()).hexdigest())')"
INSTALLED_HASH=""
if [ -f "$STAMP_FILE" ]; then
  INSTALLED_HASH="$(cat "$STAMP_FILE" 2>/dev/null || true)"
fi

if [ "$VENV_NEW" = true ] || [ "$UPDATE_DEPS" = true ] || [ "$REQ_HASH" != "$INSTALLED_HASH" ]; then
  echo "[*] Syncing Python dependencies from $REQ_FILE..."
  if [ "$UPDATE_DEPS" = true ]; then
    ./bridge/.venv/bin/pip install --upgrade -r "$REQ_FILE"
  else
    ./bridge/.venv/bin/pip install -r "$REQ_FILE"
  fi
  printf '%s\n' "$REQ_HASH" > "$STAMP_FILE"
  echo "    [✓] Dependencies are up to date."
fi

# 3. Check config.toml (only when not using a custom --config path)
ACTIVE_CONFIG="${CUSTOM_CONFIG:-bridge/config.toml}"
if [ -z "$CUSTOM_CONFIG" ] && [ ! -f "bridge/config.toml" ]; then
  echo "[*] Creating bridge/config.toml from template..."
  cp bridge/config.example.toml bridge/config.toml
  chmod 600 bridge/config.toml
fi
if [ -f "$ACTIVE_CONFIG" ]; then chmod 600 "$ACTIVE_CONFIG" 2>/dev/null || true; fi
if [ -f "${ACTIVE_CONFIG}.bak" ]; then chmod 600 "${ACTIVE_CONFIG}.bak" 2>/dev/null || true; fi

# Read configured server port for accurate health check & banner
SERVER_PORT="$(./bridge/.venv/bin/python -c 'import pathlib, sys, tomllib
p = pathlib.Path(sys.argv[1])
try:
    cfg = tomllib.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    print(int(cfg.get("server", {}).get("port", 8787)))
except Exception:
    print(8787)
' "$ACTIVE_CONFIG" 2>/dev/null || echo 8787)"

# 4. Safe scene collection handling (never overwrite user sources without confirmation)
OBS_SCENES_DIR="$HOME/.config/obs-studio/basic/scenes"
if [ -d "$OBS_SCENES_DIR" ]; then
  DEST_FILE="$OBS_SCENES_DIR/SYSTEM.json"
  if [ ! -f "$DEST_FILE" ]; then
    echo "[*] First run: importing SYSTEM scene collection to OBS..."
    ./bridge/.venv/bin/python obs/generate_collection.py >/dev/null 2>&1 || true
    cp obs/SYSTEM_Scene_Collection.json "$DEST_FILE" 2>/dev/null || true
    echo "    [✓] Created: $DEST_FILE"
  elif [ "$RESET_SCENES" = true ]; then
    BACKUP="$DEST_FILE.bak.$(date +%Y%m%d_%H%M%S)"
    cp "$DEST_FILE" "$BACKUP"
    echo "[!] Existing scenes backed up to: $(basename "$BACKUP")"
    ./bridge/.venv/bin/python obs/generate_collection.py >/dev/null 2>&1 || true
    cp obs/SYSTEM_Scene_Collection.json "$DEST_FILE"
    echo "    [✓] Reset $DEST_FILE to template defaults."
  else
    # Smart sync: merge missing SYSTEM sources into existing collection without touching user sources
    if ./bridge/.venv/bin/python obs/sync_scenes.py --target "$DEST_FILE" >/dev/null 2>&1; then
      echo "[✓] OBS scene collection synchronized (custom sources preserved)."
    else
      echo "[!] OBS scene collection sync reported a warning (continuing)."
    fi
    echo "    (To force reset all scenes to default: ./start.sh --reset-scenes)"
  fi
fi

echo ""
echo "  [✓] Unified Server:   http://localhost:${SERVER_PORT}/"
echo "  [✓] Control Dock:     http://localhost:${SERVER_PORT}/dock"
echo "  [✓] Event WebSocket:  ws://localhost:${SERVER_PORT}/events"
if [ "$ENABLE_SETTINGS" = true ]; then
  echo "  [✓] Settings Panel:   http://localhost:${SERVER_PORT}/settings"
fi
echo ""
echo "  [!] In OBS Studio:"
echo "      1. Scene Collection -> select 'SYSTEM Broadcast Templates'"
echo "         (or Scene Collection -> Import -> obs/SYSTEM_Scene_Collection.json)"
echo "      2. Docks -> Custom Browser Docks:"
echo "         Name: SYSTEM Dock, URL: http://localhost:${SERVER_PORT}/dock"
echo "=================================================="

if [ "$LAUNCH_OBS" = true ]; then
  echo "[*] Starting SYSTEM server in background..."
  EXTRA_FLAGS=()
  if [ "$ENABLE_SETTINGS" = true ]; then EXTRA_FLAGS+=("--settings"); fi
  if [ "$OPEN_BROWSER" = true ]; then EXTRA_FLAGS+=("--open-browser"); fi
  if [ -n "$CUSTOM_CONFIG" ]; then EXTRA_FLAGS+=("--config" "$CUSTOM_CONFIG"); fi
  ./bridge/.venv/bin/python bridge/alerts_bridge.py "${EXTRA_FLAGS[@]}" &
  SERVER_PID=$!

  cleanup() {
    local rc=$?
    trap - SIGINT SIGTERM EXIT
    echo ""
    echo "[*] Stopping SYSTEM server (PID $SERVER_PID)..."
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
    exit "$rc"
  }
  trap cleanup SIGINT SIGTERM EXIT

  echo "[*] Waiting for server on http://127.0.0.1:${SERVER_PORT}/health..."
  READY=false
  for i in {1..30}; do
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
      echo "    [!] SYSTEM server exited unexpectedly (is port ${SERVER_PORT} already in use?)."
      exit 1
    fi
    if ./bridge/.venv/bin/python -c "import sys, urllib.request; body = urllib.request.urlopen(f'http://127.0.0.1:${SERVER_PORT}/health', timeout=0.5).read().decode(); sys.exit(0 if '\"running\"' in body else 1)" 2>/dev/null; then
      READY=true
      break
    fi
    sleep 0.2
  done

  if [ "$READY" = true ]; then
    echo "    [✓] Server is ready."
  else
    echo "    [!] Server check timed out, continuing..."
  fi

  if command -v obs &>/dev/null; then
    echo "[*] Launching OBS Studio with QT_QPA_PLATFORM=xcb..."
    QT_QPA_PLATFORM=xcb obs &
    echo "    [✓] OBS Studio launched."
  else
    echo "    [!] 'obs' executable not found in PATH. Please launch OBS Studio manually."
  fi
  echo ""
  echo "[*] SYSTEM bridge running. Press Ctrl+C to stop."

  wait "$SERVER_PID"
else
  echo "[*] Starting SYSTEM server... (Press Ctrl+C to stop, or pass --obs to launch OBS)"
  echo ""
  EXTRA_FLAGS=()
  if [ "$ENABLE_SETTINGS" = true ]; then EXTRA_FLAGS+=("--settings"); fi
  if [ "$OPEN_BROWSER" = true ]; then EXTRA_FLAGS+=("--open-browser"); fi
  if [ -n "$CUSTOM_CONFIG" ]; then EXTRA_FLAGS+=("--config" "$CUSTOM_CONFIG"); fi
  exec ./bridge/.venv/bin/python bridge/alerts_bridge.py "${EXTRA_FLAGS[@]}"
fi
