#!/usr/bin/env bash
# headless-прогон тестов зеркала PvP (значки скорости, дроны).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="$ROOT/project.godot"
TEST_SCENE='res://Tests/MobileHudMergeTests.tscn'
GODOT_BIN="${GODOT_BIN:-$(command -v godot || true)}"
if [[ -z "$GODOT_BIN" ]]; then
  echo "Godot 4 executable not found. Set GODOT_BIN=/path/to/godot." >&2
  exit 127
fi

BACKUP="$(mktemp)"
LOG_DIR="$(mktemp -d)"
cp -p "$PROJECT" "$BACKUP"
restore() {
  cp -p "$BACKUP" "$PROJECT"
  rm -f "$BACKUP"
  rm -rf "$LOG_DIR"
}
trap restore EXIT

# --import нужен на чистом клоне: без кэша .godot preload() текстур не находит импортированные ресурсы.
if ! "$GODOT_BIN" --headless --path "$ROOT" --import >"$LOG_DIR/import.log" 2>&1; then
  cat "$LOG_DIR/import.log"
  echo "Godot import failed." >&2
  exit 1
fi
if grep -E 'SCRIPT ERROR|Parse Error' "$LOG_DIR/import.log"; then
  echo "Godot import/compile check failed; see $LOG_DIR/import.log" >&2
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
"$GODOT_BIN" --headless --path "$ROOT" --quit-after 9000 >"$LOG_DIR/tests.log" 2>&1
STATUS=$?
set -e
cat "$LOG_DIR/tests.log"
if [[ $STATUS -ne 0 ]] || ! grep -q 'HUD_MERGE_TESTS PASS' "$LOG_DIR/tests.log" || grep -qE 'SCRIPT ERROR|Parse Error|HUD_MERGE_TESTS FAIL' "$LOG_DIR/tests.log"; then
  echo "Mobile HUD merge test suite failed (exit $STATUS)." >&2
  exit 1
fi
