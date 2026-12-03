#!/usr/bin/env bash
# Сквозная проверка сетевого PvP: клиент против локального тестового релея.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="$ROOT/project.godot"
TEST_SCENE='res://Tests/OnlineFlowTests.tscn'
GODOT_BIN="${GODOT_BIN:-$(command -v godot || true)}"
RELAY="$ROOT/Tests/support/pvp_relay.py"
RELAY_PORT="${PVP_RELAY_PORT:-8765}"
RELAY_LOG="$(mktemp)"
RELAY_OUT="$(mktemp)"
if [[ -z "$GODOT_BIN" ]]; then
  echo "Godot 4 executable not found. Set GODOT_BIN=/path/to/godot." >&2
  exit 127
fi
# Клиент не должен сам стучаться на localhost: такого кода в нём нет.
if grep -q "127.0.0.1" "$ROOT/Systems/NetworkManager.gd"; then
  echo "NetworkManager.gd всё ещё содержит локальный адрес (127.0.0.1)." >&2
  exit 1
fi
if [[ ! -f "$RELAY" ]]; then
  echo "Test relay not found at $RELAY" >&2
  exit 1
fi

BACKUP="$(mktemp)"
LOG_DIR="$(mktemp -d)"
cp -p "$PROJECT" "$BACKUP"
RELAY_PID=""
cleanup() {
  if [[ -n "$RELAY_PID" ]] && kill -0 "$RELAY_PID" 2>/dev/null; then
    kill "$RELAY_PID" 2>/dev/null || true
  fi
  cp -p "$BACKUP" "$PROJECT"
  rm -f "$BACKUP" "$RELAY_LOG" "$RELAY_OUT"
  rm -rf "$LOG_DIR"
}
trap cleanup EXIT

# Клиент не имеет локального фолбэка: адрес тестового сервера задаётся явно.
export PVP_SERVER="ws://${PVP_RELAY_HOST:-127.0.0.1}:${RELAY_PORT}"
python3 "$RELAY" "$RELAY_LOG" >"$RELAY_OUT" 2>&1 &
RELAY_PID=$!
for _ in $(seq 1 40); do
  if grep -q "слушаю" "$RELAY_OUT" 2>/dev/null; then break; fi
  sleep 0.2
done
if ! grep -q "слушаю" "$RELAY_OUT" 2>/dev/null; then
  cat "$RELAY_OUT"
  echo "Test relay failed to start." >&2
  exit 1
fi

if ! "$GODOT_BIN" --headless --path "$ROOT" --import >"$LOG_DIR/import.log" 2>&1; then
  cat "$LOG_DIR/import.log"
  echo "Godot import failed." >&2
  exit 1
fi

python3 - "$PROJECT" "$TEST_SCENE" <<'PY'
import re, sys
from pathlib import Path
path, scene = Path(sys.argv[1]), sys.argv[2]
text = path.read_text(encoding="utf-8")
updated, count = re.subn(r'(?m)^run/main_scene="[^"]+"$', f'run/main_scene="{scene}"', text, count=1)
if count != 1:
    raise SystemExit("Could not find run/main_scene in project.godot")
path.write_text(updated, encoding="utf-8")
PY

set +e
"$GODOT_BIN" --headless --path "$ROOT" --quit-after 6000 >"$LOG_DIR/tests.log" 2>&1
STATUS=$?
set -e
cat "$LOG_DIR/tests.log"
python3 - "$RELAY_LOG" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    data = []
kinds = [item.get("kind") for item in data]
required = ["hello", "find_match", "ready", "update_state", "spell_cast", "game_over"]
missing = [kind for kind in required if kind not in kinds]
modes = [item.get("payload", {}).get("mode") for item in data if item.get("kind") == "find_match"]
print(f"relay received: {sorted(set(kinds))}")
print(f"find_match modes: {modes}")
if missing:
    raise SystemExit(f"relay did not receive: {missing}")
if "classic" not in modes or "mirror" not in modes or "modifiers" not in modes:
    raise SystemExit(f"unexpected modes sent: {modes}")
duels = [m for m in modes if str(m).startswith("duel:")]
if not duels:
    raise SystemExit(f"no private lobby search sent: {modes}")
host_flags = [
    item.get("payload", {}).get("host")
    for item in data
    if item.get("kind") == "find_match" and str(item.get("payload", {}).get("mode", "")).startswith("duel:")
]
if True not in host_flags:
    raise SystemExit(f"duel search did not send host flag: {host_flags}")
PY
if [[ $STATUS -ne 0 ]] || ! grep -q 'ONLINE_TESTS PASS' "$LOG_DIR/tests.log" || grep -qE 'SCRIPT ERROR|ONLINE_TESTS FAIL' "$LOG_DIR/tests.log"; then
  echo "Online flow test suite failed (exit $STATUS)." >&2
  exit 1
fi
echo "ONLINE_FLOW OK"
