#!/usr/bin/env python3
"""PvP-сервер Tower Defense: матчмейкинг, приватные лобби, релей боя.

Запуск:      python pvp_server.py [--host 0.0.0.0] [--port 8765]
Зависимости: websockets>=14  (см. Server/requirements.txt)

Что внутри:
  * приветствие и версия протокола (hello → hello_ok / update_required);
  * аутентификация по Firebase ID-token (гости разрешаются настройкой);
  * защита: ограничение размера пакета и частоты сообщений, лимит соединений,
    один активный сокет на uid;
  * античит: серверная валидация состояния боя, частоты заклинаний и права
    сообщать о поражении (нарушения → предупреждения → дисквалификация);
  * наблюдаемость: HTTP /healthz и /stats, структурные логи, счётчики,
    аккуратное завершение по SIGTERM;
  * баланс по данным: каждая битва агрегируется (режим, волна, длительность,
    остаток HP, заклинания, башни) и пишется в JSONL для анализа
    (см. Server/analyze_battles.py).

Настройка — переменные окружения (все необязательные):
  IP / PORT                 адрес и порт прослушивания (подставляются хостингом;
                            без IP сервер биндится на :: — IPv6, как требует alwaysdata)
  PVP_GRACE_SECONDS         окно на переподключение в бою (по умолчанию 20)
  PVP_PROTOCOL_VERSION      версия протокола сервера (по умолчанию 3)
  PVP_FIREBASE_API_KEY      Web API key проекта Firebase — включает проверку ID-token
  PVP_REQUIRE_AUTH          1 — пускать только с валидным токеном (по умолчанию:
                            включается само, если задан PVP_FIREBASE_API_KEY)
  PVP_ALLOW_GUESTS          1/0 — разрешать игру без аккаунта (по умолчанию 1)
  PVP_MAX_CLIENTS           максимум одновременных соединений (по умолчанию 400)
  PVP_MAX_PER_IP            соединений с одного IP, 0 — без лимита (по умолчанию 0)
  PVP_MAX_MSG_PER_SEC       сообщений в секунду от игрока, всплеск ×2 (по умолчанию 25)
  PVP_MAX_MSG_BYTES         максимальный размер одного сообщения (по умолчанию 65536)
  PVP_AC_STRIKES            нарушений до дисквалификации (по умолчанию 3)
  PVP_AC_MAX_WAVE_JUMP      максимальный прыжок волны между состояниями (по умолчанию 4)
  PVP_AC_SPELL_PER_SEC      допустимая частота заклинаний (по умолчанию 8)
  PVP_STATS_TOKEN           если задан — /stats требует ?token=...
  PVP_STATS_FILE            путь к JSONL с битвами (по умолчанию ~/pvp_stats/battles.jsonl)
  PVP_LOG_JSON              1 — писать логи в JSON-строках
  PVP_LOG_FILE              свой файл журнала (например ~/pvp_logs/server.log),
                            строки всегда в JSON; ротация при PVP_LOG_FILE_MAX_BYTES
  PVP_LOG_HEARTBEAT         период служебной строки со счётчиками, секунды (60)

Сигналы:
  SIGTERM / SIGINT          аккуратное завершение: игроки получают close(1012),
                            лог shutdown_done, процесс выходит;
  SIGHUP                    «hot restart» (поле alwaysdata «Signal to send to your
                            program to perform a hot restart»): сокеты закрываются,
                            затем процесс перезапускает сам себя через execv —
                            новый код, чистое состояние, тот же порт.

HTTP-эндпоинты (тот же порт, что WebSocket):
  GET /            — админ-панель: кто онлайн, кто в поиске, какие бои идут, журнал
  GET /stats       — то же в JSON (для скриптов и мониторинга)
  GET /logs?lines= — последние строки журнала
  GET /healthz     — «ok» для проверки живости
"""
import argparse
import base64
import asyncio
import http
import re
from urllib.parse import unquote_plus
import logging as _logging
import json
import hashlib
import os
import random
import signal
import statistics
import sys
import time
import urllib.error
import urllib.request
import uuid

try:
    import websockets
    from websockets.datastructures import Headers
    from websockets.http11 import Response
except ImportError:  # pragma: no cover - подсказка для пользователя
    raise SystemExit("Нужен пакет websockets: pip install -r requirements.txt")

# ---------------------------------- Настройки ---------------------------------

# ------------------------------- Генерация волн -------------------------------
# Правила зеркалят клиент (Systems/WaveGenerator.gd): в окне WAVE_DURATION
# рандомно распределяются min(28 + wave_number, 30) врагов (первый выходит
# сразу), последний враг добирает задержку до конца окна, босс появляется
# строго в конце окна (задержка 0) ПОСЛЕ КАЖДОЙ волны. «Каменный голем»
# (BOSS_1) не появляется раньше 8-й волны, с 20-й волны с шансом 30% в конце
# выходит второй босс. Перерыв между волнами у клиента: WAVE_BREAK = 3 с.
WAVE_DURATION = 20.0
WAVE_COUNT = 40
MAX_BOSS_ID = 13
PETRIFY_BOSS_ID = 1
PETRIFY_MIN_WAVE = 8
DOUBLE_BOSS_FROM_WAVE = 20   # с 20-й волны в конце волны может выйти второй босс
DOUBLE_BOSS_CHANCE = 0.30
DOUBLE_BOSS_BANNED = (1, 4, 7, 11, 13)   # окаменение, призыватели, Дракон и Пожиратель
ENEMY_IDS = tuple(range(8))               # Enemy_1..Enemy_8



def _enemy_weights() -> list:
    """Тот же перекос, что в клиенте: слабые враги встречаются чаще."""
    pool = []
    for enemy_id in ENEMY_IDS:
        weight = 1.0 - (float(enemy_id) / (float(len(ENEMY_IDS) - 1) + 1.0))
        pool.extend([enemy_id] * int(weight * 10.0))
    return pool



ENEMY_POOL = _enemy_weights()




def pick_wave_boss(wave_number: int, rng: random.Random) -> int:
    pool = [b for b in range(1, MAX_BOSS_ID + 1)
            if not (b == PETRIFY_BOSS_ID and wave_number < PETRIFY_MIN_WAVE)]
    return rng.choice(pool) if pool else -1



def pick_second_boss(rng: random.Random, first_boss: int) -> int:
    pool = [b for b in range(1, MAX_BOSS_ID + 1)
            if b != first_boss and b not in DOUBLE_BOSS_BANNED]
    return rng.choice(pool) if pool else -1



def generate_wave(wave_number: int, rng: random.Random) -> list:
    """Как в клиенте: min(28 + wave_number, 30) врагов, случайные моменты
    спавна в окне [0; WAVE_DURATION), босс — в конце окна после каждой волны."""
    wave = []
    enemy_count = min(28 + wave_number, 30)
    # Случайные моменты спавна (первому врагу точка не нужна — он выходит сразу).
    spawn_times = [round(rng.uniform(0.0, WAVE_DURATION), 1)
                   for _ in range(max(0, enemy_count - 1))]
    spawn_times.sort()
    # Не позже WAVE_DURATION - 0.1: босс строго в конце окна.
    spawn_times = [min(t, WAVE_DURATION - 0.1) for t in spawn_times]
    prev_time = 0.0
    for i in range(enemy_count):
        enemy_id = rng.choice(ENEMY_POOL)
        next_time = spawn_times[i] if i < len(spawn_times) else WAVE_DURATION
        delay = round(next_time - prev_time, 1)
        wave.append(["Enemy_%d" % (enemy_id + 1), delay])
        prev_time = next_time
    # Босс после КАЖДОЙ волны — в конце окна, задержка 0.
    boss = pick_wave_boss(wave_number, rng)
    if boss > 0:
        wave.append(["BOSS_%d" % boss, 0.0])
    if wave_number >= DOUBLE_BOSS_FROM_WAVE and rng.random() < DOUBLE_BOSS_CHANCE:
        second = pick_second_boss(rng, boss)
        if second > 0:
            wave.append(["BOSS_%d" % second, 0.0])
    return wave



def generate_waves(seed_key: str, count: int = WAVE_COUNT) -> list:
    """Набор волн для комнаты: у каждой сессии свой, у обоих игроков — одинаковый."""
    rng = random.Random()
    rng.seed(int.from_bytes(hashlib.sha256(("pvp_waves_v2:" + str(seed_key)).encode()).digest()[:8], "big"))
    return [generate_wave(i + 1, rng) for i in range(max(1, int(count)))]



def record_battle(room: dict, winner_id: str, reason: str) -> None:
    """Складывает итог битвы в агрегаты и дописывает строку в JSONL (баланс по данным)."""
    from pvp_core import BATTLE_AGG, HISTORY_LIMIT, PLAYER_META, _mode_agg, _push, meta_of, now; from pvp_rating import rating_of
    mode = room.get("mode", "classic")
    agg = _mode_agg(mode)
    stats = room.get("stats", {})
    p1, p2 = room["p1"], room["p2"]

    waves = {pid: int(stats.get(pid, {}).get("max_wave", 0)) for pid in (p1, p2)}
    spells = {pid: int(stats.get(pid, {}).get("spells", 0)) for pid in (p1, p2)}
    towers = {pid: int(stats.get(pid, {}).get("towers_max", 0)) for pid in (p1, p2)}
    hp = {pid: int(stats.get(pid, {}).get("hp", 0)) for pid in (p1, p2)}
    duration = max(0.0, now() - float(room.get("started_at", room.get("created_at", now()))))
    guests = sum(1 for pid in (p1, p2) if PLAYER_META.get(pid, {}).get("auth") != "firebase")

    agg["count"] += 1
    for pid in (p1, p2):
        _push(agg["waves"], waves[pid])
        _push(agg["hp_left"], hp[pid])
        _push(agg["spells"], spells[pid])
        _push(agg["towers"], towers[pid])
    _push(agg["durations"], duration)
    if winner_id == p1:
        agg["wins_p0"] += 1
    elif winner_id == p2:
        agg["wins_p1"] += 1
    else:
        agg["draws"] += 1
    if reason == "anticheat":
        agg["anticheat"] += 1
    agg["guests"] += guests
    BATTLE_AGG["total"] += 1

    row = {
        "ts": round(time.time(), 3),
        "mode": mode,
        "room": room.get("id", ""),
        "winner_index": 0 if winner_id == p1 else (1 if winner_id == p2 else -1),
        "reason": reason,
        "duration": round(duration, 1),
        "players": [
            {
                "index": 0,
                "nick": PLAYER_META.get(p1, {}).get("nick", ""),
                "auth": PLAYER_META.get(p1, {}).get("auth"),
                "max_wave": waves[p1],
                "hp": hp[p1],
                "spells": spells[p1],
                "towers": towers[p1],
                "rating": rating_of(p1),
                "strikes": int(PLAYER_META.get(p1, {}).get("strikes", 0)),
            },
            {
                "index": 1,
                "nick": meta_of(p2).get("nick", ""),
                "auth": meta_of(p2).get("auth"),
                "max_wave": waves[p2],
                "hp": hp[p2],
                "spells": spells[p2],
                "towers": towers[p2],
                "strikes": int(meta_of(p2).get("strikes", 0)),
            },
        ],
    }
    BATTLE_AGG["recent"].append(row)
    if len(BATTLE_AGG["recent"]) > HISTORY_LIMIT:
        del BATTLE_AGG["recent"][0]
    write_battle_row(row)



def write_battle_row(row: dict) -> None:
    from pvp_core import STATS_FILE, log
    if not STATS_FILE:
        return
    try:
        os.makedirs(os.path.dirname(STATS_FILE), exist_ok=True)
        with open(STATS_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as exc:  # не роняем игру из-за статистики
        log("stats_write_failed", path=STATS_FILE, error=str(exc))



async def announce_match(room_id: str) -> None:
    from pvp_core import LOBBIES, ROOMS, broadcast_room, duel_code, is_duel_mode, log, now, send_to; from pvp_lobby import PVP_ARENA_SCENES; from pvp_rating import rating_of
    room = ROOMS[room_id]
    p1, p2 = room["p1"], room["p2"]
    mode = room["mode"]
    await send_to(p1, {
        "type": "match_found",
        "room_id": room_id,
        "player_index": 0,
        "opponent_id": p2,
        "my_id": p1,
        "mode": mode,
        "arena": int(room.get("arena", 0)),
        "rating": rating_of(p1),
        "opponent_rating": rating_of(p2),
    })
    await send_to(p2, {
        "type": "match_found",
        "room_id": room_id,
        "player_index": 1,
        "opponent_id": p1,
        "my_id": p2,
        "mode": mode,
        "arena": int(room.get("arena", 0)),
        "rating": rating_of(p2),
        "opponent_rating": rating_of(p1),
    })
    if is_duel_mode(mode):
        code = duel_code(mode)
        lobby = LOBBIES.get(code)
        if lobby is not None:
            lobby["guest"] = p2 if lobby.get("host") == p1 else p1
            lobby["last_seen"] = now()
        await broadcast_room(room, {"type": "lobby_state", "code": code, "waiting": False, "guest_present": True})
    if mode == "draft":
        from pvp_lobby import send_draft_state
        await send_draft_state(room)
    log("match_created", room=room_id, mode=mode, p1=p1, p2=p2,
        arena=PVP_ARENA_SCENES.get(int(room.get("arena", 0)), "map_battle_0.tscn"))



async def finish_room(room_id: str, winner_id: str, reason: str = "game_over") -> None:
    from pvp_core import GRACE_TASKS, LOBBIES, METRICS, ROOMS, broadcast_room, duel_code, is_duel_mode, log; from pvp_rating import apply_rating_result, rating_of, save_ratings
    task = GRACE_TASKS.pop(room_id, None)
    if task and not task.done() and task is not asyncio.current_task():
        task.cancel()
    room = ROOMS.pop(room_id, None)
    if not room:
        return
    mode = room["mode"]
    if is_duel_mode(mode):
        LOBBIES.pop(duel_code(mode), None)
    record_battle(room, winner_id, reason)
    before = {pid: rating_of(pid) for pid in (room["p1"], room["p2"])}
    apply_rating_result(room, winner_id, reason)
    save_ratings()
    after = {pid: rating_of(pid) for pid in (room["p1"], room["p2"])}
    METRICS["battles_finished"] += 1
    await broadcast_room(room, {
        "type": "game_finished",
        "winner_id": winner_id,
        "reason": reason,
        # Рейтинг после боя и его изменение — клиент показывает «+12» на итогах.
        "ratings": after,
        "rating_delta": {pid: after[pid] - before[pid] for pid in after},
    })
    log("battle_finished", room=room_id, mode=mode, winner=winner_id, reason=reason)



async def grace_expired(room_id: str, player_id: str) -> None:
    from pvp_core import GRACE_SECONDS, ROOMS
    try:
        await asyncio.sleep(GRACE_SECONDS)
    except asyncio.CancelledError:
        return
    room = ROOMS.get(room_id)
    if not room or player_id not in room["disconnected"]:
        return
    survivor = room["p2"] if player_id == room["p1"] else room["p1"]
    if room.get("mode") == "draft" and not room.get("started"):
        from pvp_core import GRACE_TASKS, ROOMS, log, send_to
        ROOMS.pop(room_id, None)
        GRACE_TASKS.pop(room_id, None)
        await send_to(survivor, {"type": "game_finished", "winner_id": survivor, "reason": "opponent_left_draft"})
        log("draft_closed_after_disconnect", room=room_id, player=player_id)
        return
    await finish_room(room_id, survivor, "opponent_lost")



def start_grace(room_id: str, player_id: str) -> None:
    from pvp_core import GRACE_SECONDS, GRACE_TASKS, ROOMS, now
    room = ROOMS.get(room_id)
    if not room:
        return
    room["disconnected"][player_id] = now() + GRACE_SECONDS
    task = GRACE_TASKS.pop(room_id, None)
    if task and not task.done():
        task.cancel()
    GRACE_TASKS[room_id] = asyncio.create_task(grace_expired(room_id, player_id))



# ---------------------------------- Античит -----------------------------------

def register_violation(room: dict, player_id: str, reason: str) -> bool:
    """Возвращает True, если игрока пора дисквалифицировать."""
    from pvp_core import AC_STRIKES, METRICS, log, meta_of
    meta = meta_of(player_id)
    meta["strikes"] = int(meta.get("strikes", 0)) + 1
    METRICS["anticheat_warnings"] += 1
    log("anticheat_warning", player=player_id, room=room.get("id", ""), reason=reason,
        strikes=meta["strikes"])
    return meta["strikes"] >= AC_STRIKES



def sanitize_state(room: dict, player_id: str, data: dict) -> tuple:
    """Проверяет состояние боя. Возвращает (ok, reason, clean_payload)."""
    from pvp_core import AC_MAX_ENEMIES, AC_MAX_HP, AC_MAX_MONEY, AC_MAX_TOWERS, AC_MAX_WAVE, AC_MAX_WAVE_JUMP
    stats = room["stats"].setdefault(player_id, {})
    try:
        hp = int(data.get("hp"))
        wave = int(data.get("wave"))
        money = float(data.get("money", 0) or 0)
    except (TypeError, ValueError):
        return False, "bad_numbers", {}
    if isinstance(data.get("hp"), bool) or isinstance(data.get("wave"), bool):
        return False, "bad_numbers", {}

    towers = data.get("towers") or []
    enemies = data.get("enemies") or []
    effects = data.get("effects") or []
    if not isinstance(towers, list) or not isinstance(enemies, list) or not isinstance(effects, list):
        return False, "bad_payload", {}
    if len(towers) > AC_MAX_TOWERS:
        return False, "too_many_towers", {}
    if room.get("mode") == "draft":
        draft = room.get("draft", {})
        if not draft.get("complete"):
            return False, "draft_incomplete", {}
        picked = set(int(t) for t in draft.get("picks", {}).get(player_id, []))
        for tower in towers:
            if not isinstance(tower, dict):
                return False, "draft_tower_invalid", {}
            # The Godot clients serialize built towers with a `type` field such
            # as "Turret_7T1" (not `type_id`). Validate that exact wire format
            # and translate the one-based scene number to the Draft's zero-based
            # tower ID before checking the server-authoritative pick list.
            tower_type = tower.get("type")
            if not isinstance(tower_type, str) or not tower_type.startswith("Turret_") or not tower_type.endswith("T1"):
                return False, "draft_tower_invalid", {}
            tower_number = tower_type[len("Turret_"):-len("T1")]
            if not tower_number.isdigit():
                return False, "draft_tower_invalid", {}
            tower_id = int(tower_number) - 1
            if tower_id not in picked:
                return False, "draft_tower_not_picked", {}
    if len(enemies) > AC_MAX_ENEMIES:
        return False, "too_many_enemies", {}
    if hp < 0 or hp > AC_MAX_HP:
        return False, "hp_out_of_range", {}
    if money < 0 or money > AC_MAX_MONEY:
        return False, "money_out_of_range", {}
    if wave < 0 or wave > AC_MAX_WAVE:
        return False, "wave_out_of_range", {}

    # Прыжок и откат волны проверяем только когда предыдущее состояние известно:
    # после реконнекта первое состояние может прийти сразу с середины волны.
    if stats.get("has_state"):
        last_wave = int(stats.get("last_wave", 0))
        if wave < last_wave:
            return False, "wave_regression", {}
        if wave - last_wave > AC_MAX_WAVE_JUMP:
            return False, "wave_jump", {}

    clean = {
        "type": "opponent_state",
        "hp": hp,
        "money": money,
        "wave": wave,
        "towers": towers,
        "enemies": enemies,
        "effects": effects,
    }
    stats["hp"] = hp
    stats["has_state"] = True
    stats["last_wave"] = wave
    stats["max_wave"] = max(int(stats.get("max_wave", 0)), wave)
    stats["towers_max"] = max(int(stats.get("towers_max", 0)), len(towers))
    return True, "", clean



def spell_allowed(room: dict, player_id: str) -> bool:
    from pvp_core import AC_SPELL_PER_SEC, now
    stats = room["stats"].setdefault(player_id, {})
    times = [t for t in stats.get("spell_times", []) if now() - t <= 1.0]
    if len(times) >= AC_SPELL_PER_SEC:
        stats["spell_times"] = times
        return False
    times.append(now())
    stats["spell_times"] = times
    stats["spells"] = int(stats.get("spells", 0)) + 1
    return True



async def disqualify(room_id: str, player_id: str, reason: str) -> None:
    from pvp_core import CONNECTED_CLIENTS, METRICS, ROOMS, log
    room = ROOMS.get(room_id)
    if not room:
        return
    opponent = room["p2"] if player_id == room["p1"] else room["p1"]
    METRICS["anticheat_disqualifications"] += 1
    log("anticheat_disqualified", player=player_id, room=room_id, reason=reason)
    ws = CONNECTED_CLIENTS.get(player_id)
    await finish_room(room_id, opponent, "anticheat")
    if ws is not None:
        try:
            await ws.close(code=4403, reason="anticheat")
        except Exception as exc:
            log("wide_except", where="disqualify:" + str(1387), error=str(exc))
            pass



async def handle_ready(player_id: str, data: dict) -> None:
    from pvp_core import ROOMS, broadcast_room, log, now, send_to
    room_id = str(data.get("room_id", ""))
    room = ROOMS.get(room_id)
    if not room:
        await send_to(player_id, {"type": "rejoin_failed", "room_id": room_id, "reason": "no_room"})
        return
    if room.get("mode") == "draft" and not room.get("draft", {}).get("complete"):
        from pvp_lobby import send_draft_state
        await send_draft_state(room, [player_id])
        return
    if player_id == room["p1"]:
        room["p1_ready"] = True
    elif player_id == room["p2"]:
        room["p2_ready"] = True
    else:
        return
    if room["p1_ready"] and room["p2_ready"] and not room["started"]:
        room["started"] = True
        room["started_at"] = now()
        await broadcast_room(room, {
            "type": "game_start",
            "mode": room["mode"],
            "waves": room["waves"],
        })
        log("game_started", room=room_id, mode=room["mode"])



async def handle_update_state(player_id: str, data: dict) -> None:
    from pvp_core import AC_STRIKES, ROOMS, meta_of, send_to
    room_id = str(data.get("room_id", ""))
    room = ROOMS.get(room_id)
    if not room or player_id not in (room["p1"], room["p2"]):
        return
    ok, reason, payload = sanitize_state(room, player_id, data)
    if not ok:
        should_kick = register_violation(room, player_id, reason)
        await send_to(player_id, {
            "type": "anticheat_warning",
            "reason": reason,
            "strikes": int(meta_of(player_id).get("strikes", 0)),
            "limit": AC_STRIKES,
        })
        if should_kick:
            await disqualify(room_id, player_id, reason)
        return

    opponent_id = room["p2"] if player_id == room["p1"] else room["p1"]
    room["last_state"][player_id] = payload
    await send_to(opponent_id, payload)

    if int(payload["hp"]) <= 0 and room["started"]:
        await finish_room(room_id, opponent_id, "base_destroyed")



async def handle_spell_cast(player_id: str, data: dict) -> None:
    from pvp_core import METRICS, ROOMS, send_to
    room_id = str(data.get("room_id", ""))
    room = ROOMS.get(room_id)
    if not room or player_id not in (room["p1"], room["p2"]):
        return
    if not spell_allowed(room, player_id):
        METRICS["messages_dropped"] += 1
        return
    opponent_id = room["p2"] if player_id == room["p1"] else room["p1"]
    await send_to(opponent_id, {
        "type": "opponent_spell_cast",
        "spell_id": data.get("spell_id"),
        "x": data.get("x"),
        "y": data.get("y"),
        "radius": data.get("radius"),
        "from_x": data.get("from_x", -1.0),
        "from_y": data.get("from_y", -1.0),
    })



async def handle_game_over(ws, player_id: str, data: dict) -> None:
    from pvp_core import AC_STRIKES, ROOMS, meta_of, send_json
    room_id = str(data.get("room_id", ""))
    room = ROOMS.get(room_id)
    if not room or player_id not in (room["p1"], room["p2"]):
        return
    loser_id = str(data.get("loser_id", player_id))
    # Античит: поражение может объявить только сам проигравший.
    if loser_id != player_id:
        should_kick = register_violation(room, player_id, "false_game_over")
        await send_json(ws, {
            "type": "anticheat_warning",
            "reason": "false_game_over",
            "strikes": int(meta_of(player_id).get("strikes", 0)),
            "limit": AC_STRIKES,
        })
        if should_kick:
            await disqualify(room_id, player_id, "false_game_over")
        return
    winner_id = room["p2"] if loser_id == room["p1"] else room["p1"]
    await finish_room(room_id, winner_id, "game_over")



async def handle_rejoin(ws, session_id: str, route_id: str, data: dict) -> str:
    """Возвращает player_id, под которым сокет продолжает бой (или пустую строку)."""
    from pvp_core import CONNECTED_CLIENTS, GRACE_TASKS, ROOMS, log, send_json, send_to; from pvp_lobby import drop_from_queues
    room_id = str(data.get("room_id", ""))
    old_id = str(data.get("player_id", ""))
    room = ROOMS.get(room_id)
    if not room or old_id not in (room["p1"], room["p2"]):
        await send_json(ws, {"type": "rejoin_failed", "room_id": room_id, "reason": "room_closed"})
        return ""
    previous = CONNECTED_CLIENTS.pop(old_id, None)
    if previous is not None and previous is not ws:
        try:
            await previous.close()
        except Exception as exc:
            log("wide_except", where="handle_rejoin:" + str(1693), error=str(exc))
            pass
    CONNECTED_CLIENTS[old_id] = ws
    for stale in (session_id, route_id):
        if stale != old_id and CONNECTED_CLIENTS.get(stale) is ws:
            CONNECTED_CLIENTS.pop(stale, None)
    drop_from_queues(old_id)
    room["disconnected"].pop(old_id, None)
    task = GRACE_TASKS.pop(room_id, None)
    if task and not task.done():
        task.cancel()
    opponent_id = room["p2"] if old_id == room["p1"] else room["p1"]
    await send_json(ws, {
        "type": "rejoin_ok",
        "room_id": room_id,
        "player_index": 0 if old_id == room["p1"] else 1,
        "opponent_id": opponent_id,
        "my_id": old_id,
        "mode": room["mode"],
        "started": room["started"],
        "waves": room["waves"],
        "opponent_state": room["last_state"].get(opponent_id, {}),
    })
    await send_to(opponent_id, {"type": "opponent_reconnected", "room_id": room_id})
    if room.get("mode") == "draft" and not room.get("started"):
        from pvp_lobby import send_draft_state
        await send_draft_state(room, [old_id])
    log("rejoined", player=old_id, room=room_id)
    return old_id


