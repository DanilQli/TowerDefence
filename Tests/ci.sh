#!/usr/bin/env bash
# CI-гейт проекта — запускать ПЕРЕД КАЖДОЙ СБОРКОЙ. Exit != 0 — не собирать.
# Использование:  bash Tests/ci.sh
# Переменные:     GODOT=/path/to/godot   (иначе ищется в PATH как godot)
set -u

GODOT="${GODOT:-$(command -v godot || true)}"
if [ -z "$GODOT" ]; then
    echo "CI: godot binary not found (задайте GODOT=...)"; exit 2
fi
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 2
FAIL=0
LOGDIR="$(mktemp -d)"

step() { echo; echo "=== $* ==="; }

# 1. Импорт ресурсов (.translation, кэш классов). Ретрай: --import бывает OOM.
step "1/6 import"
for attempt in 1 2; do
    "$GODOT" --headless --path . --import >"$LOGDIR/import.log" 2>&1
    RC=$?
    if [ "$RC" -eq 0 ] && ! grep -q "SCRIPT ERROR" "$LOGDIR/import.log"; then
        echo "import OK (attempt $attempt)"
        break
    fi
    echo "import attempt $attempt failed rc=$RC"
    [ "$attempt" = 2 ] && { grep "SCRIPT ERROR" "$LOGDIR/import.log" | head -5; FAIL=1; }
done

# 2. Линт connect'ов (R1 null-chain, R2 автолоады без is_connected)
step "2/6 lint_connects"
python3 Tests/lint_connects.py || FAIL=1

# 3. Аудит ключей перевода (висячие KEY_*, %-форматы, префиксы)
step "3/6 key_audit"
python3 Tests/key_audit.py || FAIL=1

# 4. Компиляция всех скриптов
step "4/6 compile_all"
"$GODOT" --headless --path . -s Tests/compile_all.gd >"$LOGDIR/compile.log" 2>&1
RC=$?
grep -E "COMPILE_ALL" "$LOGDIR/compile.log" || true
if [ "$RC" -ne 0 ] || grep -q "SCRIPT ERROR" "$LOGDIR/compile.log"; then
    echo "compile FAILED rc=$RC"
    grep "SCRIPT ERROR" "$LOGDIR/compile.log" | sort -u | head -10
    FAIL=1
fi

# 5. Прогон боя (башни, волны, урон, поражение)
step "5/6 play_probe"
timeout 120 "$GODOT" --headless --path . -s Tests/play_probe.gd >"$LOGDIR/play.log" 2>&1
RC=$?
grep -E "PLAY_PROBE" "$LOGDIR/play.log" || true
if [ "$RC" -ne 0 ] || grep -q "PROBE FAIL" "$LOGDIR/play.log" || grep -q "SCRIPT ERROR" "$LOGDIR/play.log"; then
    echo "play_probe FAILED rc=$RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/play.log" | sort -u | head -10
    FAIL=1
fi

# 6. Спецификация волн: счётчик, окно20с, босс в конце, перерыв3с
step "6/6 wave_gen_check"
timeout 60 "$GODOT" --headless --path . -s Tests/wave_gen_check.gd >"$LOGDIR/wave.log" 2>&1
RC=$?
grep -E "WAVE_GEN_CHECK" "$LOGDIR/wave.log" || true
if [ "$RC" -ne 0 ] || grep -q "WAVE_FAIL" "$LOGDIR/wave.log" || grep -q "SCRIPT ERROR" "$LOGDIR/wave.log"; then
    echo "wave_gen_check FAILED rc=$RC"
    grep -E "WAVE_FAIL|SCRIPT ERROR" "$LOGDIR/wave.log" | sort -u | head -15
    FAIL=1
fi

step "result"
if [ "$FAIL" -eq 0 ]; then
    echo "CI: ALL GREEN ✅"
else
    echo "CI: FAILED ❌ (логи: $LOGDIR)"
fi
exit "$FAIL"
