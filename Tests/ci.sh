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

# 1. Clean editor import is a hard gate. A resource-only import is not a
# substitute: it does not validate autoloads, scenes, script dependencies or
# the editor's UID/cache finalization.
step "1/11 import"
"$GODOT" --headless --path . --import >"$LOGDIR/import.log" 2>&1
RC=$?
# Headless Godot шумит безобидными "Do not use progress dialog" / "!tasks.has(p_task)"
# при rc=0 — это не ошибки импорта, их вырезаем точечно (реальные ERROR: остаются).
IMPORT_BAD=$(grep -E "SCRIPT ERROR|ERROR:" "$LOGDIR/import.log" | grep -vE "Do not use progress dialog|tasks.has" || true)
if [ "$RC" -eq 0 ] && [ -z "$IMPORT_BAD" ]; then
    echo "import OK (clean editor import)"
else
    echo "import FAILED: clean editor import is required rc=$RC"
    printf '%s\n' "$IMPORT_BAD" | head -5 || true
    FAIL=1
fi

# 2. Линт connect'ов (R1 null-chain, R2 автолоады без is_connected)
step "2/11 lint_connects"
python3 Tests/lint_connects.py || FAIL=1

# 3. Аудит ключей перевода (висячие KEY_*, %-форматы, префиксы)
step "3/11 key_audit"
python3 Tests/key_audit.py || FAIL=1

# 4. Компиляция всех скриптов
step "4/11 compile_all"
"$GODOT" --headless --path . -s Tests/compile_all.gd >"$LOGDIR/compile.log" 2>&1
RC=$?
grep -E "COMPILE_ALL" "$LOGDIR/compile.log" || true
if [ "$RC" -ne 0 ] || grep -q "SCRIPT ERROR" "$LOGDIR/compile.log"; then
    echo "compile FAILED rc=$RC"
    grep "SCRIPT ERROR" "$LOGDIR/compile.log" | sort -u | head -10
    FAIL=1
fi

# Retry policy regression: the normal four-attempt/15 s budget is unchanged,
# while the startup probe is explicitly one attempt with a 2 s timeout.
timeout 60 "$GODOT" --headless --path . -s Tests/api_retry_probe.gd >"$LOGDIR/api_retry.log" 2>&1
RETRY_RC=$?
grep -E "API_RETRY_PROBE|PROBE FAIL" "$LOGDIR/api_retry.log" || true
if [ "$RETRY_RC" -ne 0 ] || ! grep -q "API_RETRY_PROBE OK" "$LOGDIR/api_retry.log" || grep -q "PROBE FAIL" "$LOGDIR/api_retry.log" || grep -q "SCRIPT ERROR" "$LOGDIR/api_retry.log"; then
    echo "api_retry_probe FAILED rc=$RETRY_RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/api_retry.log" | sort -u | head -10
    FAIL=1
fi

# 5. Прогон боя (башни, волны, урон, поражение)
step "5/11 play_probe"
timeout 120 "$GODOT" --headless --path . -s Tests/play_probe.gd >"$LOGDIR/play.log" 2>&1
RC=$?
grep -E "PLAY_PROBE" "$LOGDIR/play.log" || true
if [ "$RC" -ne 0 ] || grep -q "PROBE FAIL" "$LOGDIR/play.log" || grep -q "SCRIPT ERROR" "$LOGDIR/play.log"; then
    echo "play_probe FAILED rc=$RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/play.log" | sort -u | head -10
    FAIL=1
fi

# 5b. Lazy skin catalog and UI preview/promo resolver regression.
step "5b skin_ui_audit"
timeout 120 "$GODOT" --headless --path . -s Tests/skin_ui_audit.gd >"$LOGDIR/skin_ui.log" 2>&1
SKIN_UI_RC=$?
grep -E "SKIN_UI_AUDIT" "$LOGDIR/skin_ui.log" || true
if [ "$SKIN_UI_RC" -ne 0 ] || ! grep -q "SKIN_UI_AUDIT:" "$LOGDIR/skin_ui.log" || grep -q -E "SKIN_UI_AUDIT FAIL|SCRIPT ERROR|ERROR:" "$LOGDIR/skin_ui.log"; then
    echo "skin_ui_audit FAILED rc=$SKIN_UI_RC"
    grep -E "SKIN_UI_AUDIT FAIL|SCRIPT ERROR|ERROR:" "$LOGDIR/skin_ui.log" | sort -u | head -10
    FAIL=1
fi

# 6. Спецификация волн: счётчик, окно20с, босс в конце, перерыв3с
step "6/11 wave_gen_check"
timeout 60 "$GODOT" --headless --path . -s Tests/wave_gen_check.gd >"$LOGDIR/wave.log" 2>&1
RC=$?
grep -E "WAVE_GEN_CHECK" "$LOGDIR/wave.log" || true
if [ "$RC" -ne 0 ] || grep -q "WAVE_FAIL" "$LOGDIR/wave.log" || grep -q "SCRIPT ERROR" "$LOGDIR/wave.log"; then
    echo "wave_gen_check FAILED rc=$RC"
    grep -E "WAVE_FAIL|SCRIPT ERROR" "$LOGDIR/wave.log" | sort -u | head -15
    FAIL=1
fi

#7. pytest: правила волн сервера, LEVEL_WAVES <-> campaign_waves.json, патчи
step "7/11 pytest"
if python3 -m pytest Tests -q >"$LOGDIR/pytest.log" 2>&1; then
    tail -2 "$LOGDIR/pytest.log"
else
    echo "pytest FAILED"
    tail -15 "$LOGDIR/pytest.log"
    FAIL=1
fi

#8. Регресс «Trying to cast a freed object» (MobileAIController.built_towers)
step "8/11 freed_tower_probe"
timeout 60 "$GODOT" --headless --path . -s Tests/freed_tower_probe.gd >"$LOGDIR/freed.log" 2>&1
RC=$?
grep -E "FREED_TOWER_PROBE" "$LOGDIR/freed.log" || true
if [ "$RC" -ne 0 ] || grep -q "PROBE FAIL" "$LOGDIR/freed.log" || grep -q "SCRIPT ERROR" "$LOGDIR/freed.log"; then
    echo "freed_tower_probe FAILED rc=$RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/freed.log" | sort -u | head -10
    FAIL=1
fi

#9. Кланы: вкладка «Найти» сама запускает поиск при открытии (раньше
#    игрок видел «Кланы не найдены» до нажатия кнопки; запрос уходит на
#    живой шлюз и получает ответ — в headless это 401 + один повтор).
step "9/11 clan_search_probe"
timeout 90 "$GODOT" --headless --path . -s Tests/clan_search_probe.gd >"$LOGDIR/clan.log" 2>&1
RC=$?
grep -E "CLAN_SEARCH_PROBE|PROBE FAIL" "$LOGDIR/clan.log" || true
if [ "$RC" -ne 0 ] || ! grep -q "CLAN_SEARCH_PROBE OK" "$LOGDIR/clan.log" || grep -q "PROBE FAIL" "$LOGDIR/clan.log" || grep -q "SCRIPT ERROR" "$LOGDIR/clan.log" || grep -q "Parse JSON failed" "$LOGDIR/clan.log"; then
    echo "clan_search_probe FAILED rc=$RC"
    grep -E "PROBE FAIL|SCRIPT ERROR|Parse JSON failed" "$LOGDIR/clan.log" | sort -u | head -10
    FAIL=1
fi

#10. Облачное сохранение прогресса: гостевые гейты (_uid/has_account) и
#    реальный push до сетевой границы боевого шлюза (раньше гость получал
#    пустой токен, и карты/деньги/алмазы не уходили в облако вовсе).
step "10/11 progress_push_probe"
timeout 120 "$GODOT" --headless --path . -s Tests/progress_push_probe.gd >"$LOGDIR/progress.log" 2>&1
RC=$?
grep -E "PROGRESS_PUSH|PROBE FAIL" "$LOGDIR/progress.log" || true
if [ "$RC" -ne 0 ] || ! grep -q "PROGRESS_PUSH OK" "$LOGDIR/progress.log" || grep -q "PROBE FAIL" "$LOGDIR/progress.log" || grep -q "SCRIPT ERROR" "$LOGDIR/progress.log"; then
    echo "progress_push_probe FAILED rc=$RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/progress.log" | sort -u | head -10
    FAIL=1
fi

#11. Firebase-сохранение прогресса: merge-запись снимка в users/{uid}
#    до игрового сервера, обратное чтение, независимость от ответа сервера.
#    Дополнительно flow-проба проверяет объединение двух облачных каналов,
#    доталкивание отставшего канала и показ выбора при каждом входе.
step "11/11 firebase_push_probe"
timeout 120 "$GODOT" --headless --path . -s Tests/firebase_push_probe.gd >"$LOGDIR/firebase.log" 2>&1
RC=$?
grep -E "FIREBASE_PUSH|FIREBASE_SOURCES|PROBE FAIL" "$LOGDIR/firebase.log" || true
if [ "$RC" -ne 0 ] || ! grep -q "FIREBASE_PUSH OK" "$LOGDIR/firebase.log" || ! grep -q "FIREBASE_SOURCES OK" "$LOGDIR/firebase.log" || grep -q "PROBE FAIL" "$LOGDIR/firebase.log" || grep -q "SCRIPT ERROR" "$LOGDIR/firebase.log"; then
    echo "firebase_push_probe FAILED rc=$RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/firebase.log" | sort -u | head -10
    FAIL=1
fi

# Flow-входной синхронизации: in-memory двойник, без сети и реальных слотов.
timeout 120 "$GODOT" --headless --path . -s Tests/sync_flow_probe.gd >"$LOGDIR/sync_flow.log" 2>&1
FLOW_RC=$?
grep -E "SYNC_FLOW|PROBE FAIL" "$LOGDIR/sync_flow.log" || true
if [ "$FLOW_RC" -ne 0 ] || ! grep -q "SYNC_FLOW OK" "$LOGDIR/sync_flow.log" || grep -q "PROBE FAIL" "$LOGDIR/sync_flow.log" || grep -q "SCRIPT ERROR" "$LOGDIR/sync_flow.log"; then
    echo "sync_flow_probe FAILED rc=$FLOW_RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/sync_flow.log" | sort -u | head -10
    FAIL=1
fi

# Edge-сценарии Firebase: 404 против сетевого сбоя, повторные записи,
# восстановление после общего отключения и UI-диалог recovery.
timeout 120 "$GODOT" --headless --path . -s Tests/sync_edge_probe.gd >"$LOGDIR/sync_edge.log" 2>&1
EDGE_RC=$?
grep -E "SYNC_EDGE|PROBE FAIL" "$LOGDIR/sync_edge.log" || true
if [ "$EDGE_RC" -ne 0 ] || ! grep -q "SYNC_EDGE OK" "$LOGDIR/sync_edge.log" || grep -q "PROBE FAIL" "$LOGDIR/sync_edge.log" || grep -q "SCRIPT ERROR" "$LOGDIR/sync_edge.log"; then
    echo "sync_edge_probe FAILED rc=$EDGE_RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/sync_edge.log" | sort -u | head -10
    FAIL=1
fi

# Adversarial manual-upload/sync races and malformed/partial responses.
# This is a hard gate, not an expected-failure test: while the production
# bugs are present the probe must make CI red and print every confirmed failure.
timeout 180 "$GODOT" --headless --path . -s Tests/sync_adversarial_probe.gd >"$LOGDIR/sync_adversarial.log" 2>&1
ADVERSARIAL_RC=$?
grep -E "ADVERSARIAL|PROBE FAIL" "$LOGDIR/sync_adversarial.log" || true
if [ "$ADVERSARIAL_RC" -ne 0 ] || ! grep -q "SYNC_ADVERSARIAL OK" "$LOGDIR/sync_adversarial.log" || grep -q -E "ADVERSARIAL FAIL|SCRIPT ERROR" "$LOGDIR/sync_adversarial.log"; then
    echo "sync_adversarial_probe FAILED rc=$ADVERSARIAL_RC"
    grep -E "ADVERSARIAL FAIL|SCRIPT ERROR" "$LOGDIR/sync_adversarial.log" | sort -u | head -30 || true
    FAIL=1
fi

# Firebase-first login: a bounded probe, Firebase-only first phase, delayed
# full API reconciliation, and no repeated dialog for the same snapshot.
timeout 120 "$GODOT" --headless --path . -s Tests/startup_firebase_first_probe.gd >"$LOGDIR/startup_firebase_first.log" 2>&1
STARTUP_RC=$?
grep -E "STARTUP_FIREBASE_FIRST|PROBE FAIL" "$LOGDIR/startup_firebase_first.log" || true
if [ "$STARTUP_RC" -ne 0 ] || ! grep -q "STARTUP_FIREBASE_FIRST OK" "$LOGDIR/startup_firebase_first.log" || grep -q "PROBE FAIL" "$LOGDIR/startup_firebase_first.log" || grep -q "SCRIPT ERROR" "$LOGDIR/startup_firebase_first.log"; then
    echo "startup_firebase_first_probe FAILED rc=$STARTUP_RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/startup_firebase_first.log" | sort -u | head -10
    FAIL=1
fi

# Сам аддон Firestore: новый метод сохраняет код ошибки, legacy get_doc не меняется.
timeout 120 "$GODOT" --headless --path . -s Tests/firestore_addon_probe.gd >"$LOGDIR/firestore_addon.log" 2>&1
ADDON_RC=$?
grep -E "FIRESTORE_ADDON|PROBE FAIL" "$LOGDIR/firestore_addon.log" || true
if [ "$ADDON_RC" -ne 0 ] || ! grep -q "FIRESTORE_ADDON OK" "$LOGDIR/firestore_addon.log" || grep -q "PROBE FAIL" "$LOGDIR/firestore_addon.log" || grep -q "SCRIPT ERROR" "$LOGDIR/firestore_addon.log"; then
    echo "firestore_addon_probe FAILED rc=$ADDON_RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/firestore_addon.log" | sort -u | head -10
    FAIL=1
fi

# Startup profile read must be bounded by a timeout, while a fast document
# result still passes through unchanged.
timeout 120 "$GODOT" --headless --path . -s Tests/auth_profile_timeout_probe.gd >"$LOGDIR/auth_profile_timeout.log" 2>&1
PROFILE_TIMEOUT_RC=$?
grep -E "AUTH_PROFILE_TIMEOUT|PROBE FAIL" "$LOGDIR/auth_profile_timeout.log" || true
if [ "$PROFILE_TIMEOUT_RC" -ne 0 ] || ! grep -q "AUTH_PROFILE_TIMEOUT OK" "$LOGDIR/auth_profile_timeout.log" || grep -q "PROBE FAIL" "$LOGDIR/auth_profile_timeout.log" || grep -q "SCRIPT ERROR" "$LOGDIR/auth_profile_timeout.log"; then
    echo "auth_profile_timeout_probe FAILED rc=$PROFILE_TIMEOUT_RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/auth_profile_timeout.log" | sort -u | head -10
    FAIL=1
fi

# Settings entry points for the explicit one-way cloud upload. Both real
# scenes must create the button and resolve its translations.
timeout 120 "$GODOT" --headless --path . -s Tests/cloud_upload_ui_probe.gd >"$LOGDIR/cloud_upload_ui.log" 2>&1
CLOUD_UI_RC=$?
grep -E "CLOUD_UPLOAD_UI|PROBE FAIL" "$LOGDIR/cloud_upload_ui.log" || true
if [ "$CLOUD_UI_RC" -ne 0 ] || ! grep -q "CLOUD_UPLOAD_UI OK" "$LOGDIR/cloud_upload_ui.log" || grep -q -E "PROBE FAIL|SCRIPT ERROR|ERROR:" "$LOGDIR/cloud_upload_ui.log"; then
    echo "cloud_upload_ui_probe FAILED rc=$CLOUD_UI_RC"
    grep -E "PROBE FAIL|SCRIPT ERROR|ERROR:" "$LOGDIR/cloud_upload_ui.log" | sort -u | head -10 || true
    FAIL=1
fi

# Explicit login/account-switch keeps automatic cloud reconciliation, while
# restored-session startup passes check_cloud=false through the real entry point.
timeout 120 "$GODOT" --headless --path . -s Tests/auth_sync_trigger_probe.gd >"$LOGDIR/auth_sync_trigger.log" 2>&1
AUTH_SYNC_RC=$?
grep -E "AUTH_SYNC_TRIGGER|PROBE FAIL" "$LOGDIR/auth_sync_trigger.log" || true
if [ "$AUTH_SYNC_RC" -ne 0 ] || ! grep -q "AUTH_SYNC_TRIGGER OK" "$LOGDIR/auth_sync_trigger.log" || grep -q -E "PROBE FAIL|SCRIPT ERROR|ERROR:" "$LOGDIR/auth_sync_trigger.log"; then
    echo "auth_sync_trigger_probe FAILED rc=$AUTH_SYNC_RC"
    grep -E "PROBE FAIL|SCRIPT ERROR|ERROR:" "$LOGDIR/auth_sync_trigger.log" | sort -u | head -10 || true
    FAIL=1
fi

# Враждебная проба новой модели триггеров: автоматика никогда не пишет в
# Firebase, конфликты ревизий ограничены, смена аккаунта в полёте безопасна.
timeout 180 "$GODOT" --headless --path . -s Tests/sync_break_probe.gd >"$LOGDIR/sync_break.log" 2>&1
BREAK_RC=$?
grep -E "SYNC_BREAK|PROBE FAIL" "$LOGDIR/sync_break.log" || true
if [ "$BREAK_RC" -ne 0 ] || ! grep -q "SYNC_BREAK OK" "$LOGDIR/sync_break.log" || grep -q "PROBE FAIL" "$LOGDIR/sync_break.log" || grep -q "SCRIPT ERROR" "$LOGDIR/sync_break.log"; then
    echo "sync_break_probe FAILED rc=$BREAK_RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/sync_break.log" | sort -u | head -10 || true
    FAIL=1
fi

# Вторая враждебная проба: битая мета при старте, мусорный Firestore,
# хаос входа, враждебный user_data, пауза дерева, диалог на мусоре.
timeout 180 "$GODOT" --headless --path . -s Tests/sync_break2_probe.gd >"$LOGDIR/sync_break2.log" 2>&1
BREAK2_RC=$?
grep -E "SYNC_BREAK2|PROBE FAIL" "$LOGDIR/sync_break2.log" || true
if [ "$BREAK2_RC" -ne 0 ] || ! grep -q "SYNC_BREAK2 OK" "$LOGDIR/sync_break2.log" || grep -q "PROBE FAIL" "$LOGDIR/sync_break2.log" || grep -q "SCRIPT ERROR" "$LOGDIR/sync_break2.log"; then
    echo "sync_break2_probe FAILED rc=$BREAK2_RC"
    grep -E "PROBE FAIL|SCRIPT ERROR" "$LOGDIR/sync_break2.log" | sort -u | head -10 || true
    FAIL=1
fi

# Марафон реальной игры: кампания до авто-победы, поражение, песочница,
# хаос спама x12 и меню — через настоящие сцены Godot. Главный инвариант:
# автоматика ни разу не пишет в Firebase (fs_writes=0 при живом фейке).
timeout 300 "$GODOT" --headless --path . -s Tests/marathon_probe.gd >"$LOGDIR/marathon.log" 2>&1
MARATHON_RC=$?
grep -E "MARATHON_STATS|MARATHON OK|MARATHON_FAIL" "$LOGDIR/marathon.log" || true
if [ "$MARATHON_RC" -ne 0 ] || ! grep -q "MARATHON OK" "$LOGDIR/marathon.log" || grep -q "MARATHON_FAIL" "$LOGDIR/marathon.log" || grep -q "SCRIPT ERROR" "$LOGDIR/marathon.log"; then
    echo "marathon_probe FAILED rc=$MARATHON_RC"
    grep -E "MARATHON_FAIL|SCRIPT ERROR" "$LOGDIR/marathon.log" | sort -u | head -10 || true
    FAIL=1
fi

step "result"
if [ "$FAIL" -eq 0 ]; then
    echo "CI: ALL GREEN ✅"
else
    echo "CI: FAILED ❌ (логи: $LOGDIR)"
fi
exit "$FAIL"
