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

def queue_of(mode: str) -> list:
    from pvp_core import QUEUES
    return QUEUES.setdefault(mode, [])



def queue_meta(mode: str) -> dict:
    from pvp_core import QUEUE_META
    return QUEUE_META.setdefault(mode, {})



def drop_from_queues(player_id: str) -> list:
    """Убирает игрока из всех очередей. Возвращает список очередей, где он стоял."""
    from pvp_core import PLAYER_QUEUE, QUEUES
    touched = []
    for mode, queue in QUEUES.items():
        if player_id in queue:
            while player_id in queue:
                queue.remove(player_id)
            queue_meta(mode).pop(player_id, None)
            queue_since(mode).pop(player_id, None)
            touched.append(mode)
    PLAYER_QUEUE.pop(player_id, None)
    return touched



def queue_since(mode: str) -> dict:
    from pvp_core import QUEUE_SINCE
    return QUEUE_SINCE.setdefault(mode, {})



def enqueue(player_id: str, mode: str) -> int:
    from pvp_core import PLAYER_QUEUE, now
    queue = queue_of(mode)
    if player_id not in queue:
        queue.append(player_id)
        # Время ожидания считается от первого входа в поиск: повторный find_match
        # (например, после реконнекта) не должен обнулять окно подбора.
        queue_since(mode)[player_id] = now()
    queue_meta(mode)[player_id] = now()
    PLAYER_QUEUE[player_id] = mode
    return len(queue)



def wait_seconds(mode: str, player_id: str) -> float:
    from pvp_core import now
    since = queue_since(mode).get(player_id)
    if since is None:
        return 0.0
    return max(0.0, now() - float(since))



def _take_out(mode: str, player_id: str) -> None:
    from pvp_core import PLAYER_QUEUE
    queue = queue_of(mode)
    while player_id in queue:
        queue.remove(player_id)
    queue_meta(mode).pop(player_id, None)
    queue_since(mode).pop(player_id, None)
    PLAYER_QUEUE.pop(player_id, None)



def take_pair(mode: str):
    """Снимает из очереди пару с наименьшим разрывом рейтинга.

    Раньше брались просто первые двое (`pop(0)`) — при пяти игроках в очереди
    сильный попадал на случайного. Теперь перебираются все пары и выбирается
    самая ровная, которая влезает в окно ожидания. Если за MATCH_FORCE_AFTER
    секунд ровной пары так и нет — играем с ближайшим по силе, чтобы никто не
    висел в поиске бесконечно. Дуэли по коду рейтинг не учитывают.
    """
    from pvp_core import CONNECTED_CLIENTS, MATCH_FORCE_AFTER, is_duel_mode; from pvp_rating import rating_of, rating_window
    queue = queue_of(mode)
    queue[:] = [pid for pid in queue if pid in CONNECTED_CLIENTS]
    if len(queue) < 2:
        return None

    if is_duel_mode(mode):
        p1, p2 = queue[0], queue[1]
        _take_out(mode, p1)
        _take_out(mode, p2)
        return p1, p2

    best = None                       # ((разрыв, -ожидание), p1, p2)
    for i in range(len(queue)):
        for j in range(i + 1, len(queue)):
            a, b = queue[i], queue[j]
            gap = abs(rating_of(a) - rating_of(b))
            window = max(rating_window(wait_seconds(mode, a)), rating_window(wait_seconds(mode, b)))
            if gap > window:
                continue
            score = (gap, -max(wait_seconds(mode, a), wait_seconds(mode, b)))
            if best is None or score < best[0]:
                best = (score, a, b)

    if best is None:
        oldest = max(queue, key=lambda pid: wait_seconds(mode, pid))
        if wait_seconds(mode, oldest) < MATCH_FORCE_AFTER:
            return None
        others = [pid for pid in queue if pid != oldest]
        closest = min(others, key=lambda pid: abs(rating_of(pid) - rating_of(oldest)))
        best = ((0, 0.0), oldest, closest)

    _, p1, p2 = best
    _take_out(mode, p1)
    _take_out(mode, p2)
    return p1, p2



# ------------------------------- Лобби и комнаты ------------------------------

def close_lobby(code: str, reason: str) -> None:
    from pvp_core import LOBBIES, log
    LOBBIES.pop(code, None)
    log("lobby_closed", code=code, reason=reason)



async def notify_lobby_closed(code: str, reason: str, except_id: str = "") -> None:
    from pvp_core import DUEL_PREFIX, QUEUES, log, send_to
    mode = DUEL_PREFIX + code
    for pid in list(QUEUES.get(mode, [])):
        if pid == except_id:
            continue
        await send_to(pid, {"type": "lobby_closed", "code": code, "reason": reason})
        drop_from_queues(pid)
        log("guest_notified", player=pid, code=code, reason=reason)



## Арены PvP — только короткие. Кампанийные карты вытянуты в ширину
## (1596..1664 px при окне 768 px) и длиннее (2200..3400 px против 1720),
## поэтому в портретном PvP-окне они не годятся: путь уходит за экран, а бой
## затягивается. Обе арены ниже — 12x14 клеток, 768x896, длина пути ~1720 px.
# Draft: по одному бану каждому игроку, затем по четыре уникальных пика.
DRAFT_TOWER_COUNT = 20
DRAFT_BANS_PER_PLAYER = 1
DRAFT_PICKS_PER_PLAYER = 4
DRAFT_TURN_SECONDS = 25.0


PVP_ARENAS = (0, 1)
## Имена сцен для лога: ноль — историческая арена, единица — вторая.
PVP_ARENA_SCENES = {0: "map_battle_0.tscn", 1: "map_battle_1.tscn"}



def pick_arena(rng: random.Random | None = None) -> int:
    """Арена на матч. Выбирает сервер, чтобы обе стороны играли на одной карте
    и никто не мог подобрать удобную себе: клиент получает номер в match_found."""
    return (rng or random).choice(PVP_ARENAS)



def create_room(mode: str, p1: str, p2: str, host_id: str = "") -> str:
    from pvp_core import METRICS, ROOMS, now; from pvp_match import generate_waves
    room_id = str(uuid.uuid4())
    room = {
        "id": room_id,
        "mode": mode,
        "p1": p1,
        "p2": p2,
        "host": host_id or p1,
        "p1_ready": False,
        "p2_ready": False,
        "started": False,
        "waves": generate_waves(room_id),
        "disconnected": {},     # {player_id: deadline}
        "last_state": {},       # {player_id: последний update_state}
        "created_at": now(),
        "started_at": now(),
        # Арена матча: обе стороны получают один номер и рисуют одну карту.
        "arena": pick_arena(),
        "stats": {              # для баланса по данным и античита
            p1: {"max_wave": 0, "hp": 0, "spells": 0, "towers_max": 0, "last_wave": 0, "spell_times": []},
            p2: {"max_wave": 0, "hp": 0, "spells": 0, "towers_max": 0, "last_wave": 0, "spell_times": []},
        },
    }
    if mode == "draft":
        first_player = random.choice((p1, p2))
        room["draft"] = {
            "phase": "ban",
            "available": list(range(DRAFT_TOWER_COUNT)),
            "bans": {p1: [], p2: []},
            "picks": {p1: [], p2: []},
            "turn": first_player,
            "first_picker": first_player,
            "deadline": now() + DRAFT_TURN_SECONDS,
            "sequence": 0,
            "complete": False,
        }
    ROOMS[room_id] = room
    METRICS["matches_created"] += 1
    return room_id



async def try_pair(mode: str) -> bool:
    """Снимает пару с очереди и создаёт комнату. True — бой создан."""
    from pvp_core import LOBBIES, duel_code, is_duel_mode, now; from pvp_match import announce_match
    pair = take_pair(mode)
    if pair is None:
        return False
    p1, p2 = pair
    if is_duel_mode(mode):
        code = duel_code(mode)
        lobby = LOBBIES.setdefault(code, {"host": p1, "guest": p2, "created_at": now()})
        lobby["last_seen"] = now()
        room_id = create_room(mode, p1, p2, host_id=lobby.get("host", p1))
    else:
        room_id = create_room(mode, p1, p2)
    await announce_match(room_id)
    return True



def _draft_state_for_player(room: dict, player_id: str) -> dict:
    """Публичное представление Draft без внутренних player_id и сокетов."""
    from pvp_core import now
    draft = room.get("draft", {})
    p1, p2 = room["p1"], room["p2"]
    opponent_id = p2 if player_id == p1 else p1
    player_index = 0 if player_id == p1 else 1
    opponent_index = 1 - player_index
    turn_id = draft.get("turn")
    turn_index = -1 if turn_id not in (p1, p2) else (0 if turn_id == p1 else 1)
    bans = []
    for pid in (p1, p2):
        for tower_id in draft.get("bans", {}).get(pid, []):
            bans.append({"tower_id": int(tower_id), "player_index": 0 if pid == p1 else 1})
    picks = []
    for pid in (p1, p2):
        for tower_id in draft.get("picks", {}).get(pid, []):
            picks.append({"tower_id": int(tower_id), "player_index": 0 if pid == p1 else 1})
    deadline = float(draft.get("deadline", 0.0))
    return {
        "type": "draft_state",
        "room_id": room["id"],
        "sequence": int(draft.get("sequence", 0)),
        "phase": str(draft.get("phase", "complete")),
        "player_index": player_index,
        "turn_index": turn_index,
        "first_picker_index": 0 if draft.get("first_picker") == p1 else 1,
        "available_tower_ids": sorted(int(t) for t in draft.get("available", [])),
        "bans": bans,
        "picks": picks,
        "my_picks": [int(t) for t in draft.get("picks", {}).get(player_id, [])],
        "opponent_picks": [int(t) for t in draft.get("picks", {}).get(opponent_id, [])],
        "my_bans": [int(t) for t in draft.get("bans", {}).get(player_id, [])],
        "opponent_bans": [int(t) for t in draft.get("bans", {}).get(opponent_id, [])],
        "complete": bool(draft.get("complete", False)),
        "remaining_seconds": max(0.0, deadline - now()) if not draft.get("complete", False) else 0.0,
    }


async def send_draft_state(room: dict, player_ids: list | None = None) -> None:
    """Отправляет персонализированный снимок Draft обоим игрокам."""
    from pvp_core import CONNECTED_CLIENTS, send_to
    recipients = player_ids if player_ids is not None else (room["p1"], room["p2"])
    for pid in recipients:
        if pid in (room["p1"], room["p2"]) and pid in CONNECTED_CLIENTS:
            await send_to(pid, _draft_state_for_player(room, pid))


async def _apply_draft_action(room: dict, player_id: str, action: str, tower_id: int, auto: bool = False) -> bool:
    from pvp_core import log, now, send_to
    draft = room.get("draft")
    if not draft or draft.get("complete") or room.get("started"):
        return False
    p1, p2 = room["p1"], room["p2"]
    if player_id not in (p1, p2) or player_id != draft.get("turn"):
        return False
    if tower_id not in draft.get("available", []):
        return False
    other_id = p2 if player_id == p1 else p1

    if draft.get("phase") == "ban":
        if action != "ban" or len(draft["bans"].get(player_id, [])) >= DRAFT_BANS_PER_PLAYER:
            return False
        draft["bans"][player_id].append(tower_id)
        draft["available"].remove(tower_id)
        bans_total = sum(len(draft["bans"].get(pid, [])) for pid in (p1, p2))
        if bans_total >= 2 * DRAFT_BANS_PER_PLAYER:
            draft["phase"] = "pick"
            draft["turn"] = draft["first_picker"]
        else:
            draft["turn"] = other_id
    elif draft.get("phase") == "pick":
        if action != "pick" or len(draft["picks"].get(player_id, [])) >= DRAFT_PICKS_PER_PLAYER:
            return False
        draft["picks"][player_id].append(tower_id)
        draft["available"].remove(tower_id)
        picks_total = sum(len(draft["picks"].get(pid, [])) for pid in (p1, p2))
        if picks_total >= 2 * DRAFT_PICKS_PER_PLAYER:
            draft["phase"] = "complete"
            draft["turn"] = None
            draft["complete"] = True
            draft["deadline"] = 0.0
        else:
            draft["turn"] = other_id
    else:
        return False

    draft["sequence"] = int(draft.get("sequence", 0)) + 1
    if not draft.get("complete"):
        draft["deadline"] = now() + DRAFT_TURN_SECONDS
    log("draft_autopick" if auto else "draft_action", room=room["id"], player=player_id,
        action=action, tower_id=tower_id, phase=draft["phase"], sequence=draft["sequence"])
    await send_draft_state(room)
    return True


async def handle_draft_action(player_id: str, data: dict) -> None:
    """Проверяет и применяет один серверный Draft-ход."""
    from pvp_core import ROOMS, send_to
    room_id = str(data.get("room_id", ""))
    room = ROOMS.get(room_id)
    if not room or room.get("mode") != "draft" or player_id not in (room.get("p1"), room.get("p2")):
        return
    draft = room.get("draft")
    action = str(data.get("action", ""))
    raw_tower = data.get("tower_id")
    if isinstance(raw_tower, bool) or not isinstance(raw_tower, int):
        raw_tower = -1
    accepted = await _apply_draft_action(room, player_id, action, int(raw_tower))
    if not accepted:
        await send_to(player_id, {"type": "draft_action_rejected", "reason": "invalid_or_out_of_turn"})
        await send_draft_state(room, [player_id])


async def expire_draft_turns() -> None:
    """Автопик после таймаута, чтобы Draft не застревал из-за AFK."""
    from pvp_core import ROOMS, now
    current = now()
    for room in list(ROOMS.values()):
        draft = room.get("draft")
        if room.get("mode") != "draft" or room.get("started") or not draft or draft.get("complete"):
            continue
        if current < float(draft.get("deadline", 0.0)):
            continue
        choices = list(draft.get("available", []))
        if not choices:
            # Защита от неконсистентного набора башен в старом/повреждённом состоянии.
            draft["phase"] = "complete"
            draft["turn"] = None
            draft["complete"] = True
            draft["deadline"] = 0.0
            draft["sequence"] = int(draft.get("sequence", 0)) + 1
            await send_draft_state(room)
            continue
        tower_id = random.choice(choices)
        await _apply_draft_action(room, str(draft.get("turn", "")), str(draft.get("phase", "")), tower_id, auto=True)


async def matchmaker() -> None:
    """Фоновый подбор пар: окно рейтинга растёт со временем, поэтому очередь
    надо пересматривать регулярно, а не только когда пришёл новый игрок.
    Иначе «слабый» и «сильный» просто висели бы до конца поиска."""
    from pvp_core import MATCH_TICK, QUEUES, is_duel_mode, log
    while True:
        await asyncio.sleep(MATCH_TICK)
        try:
            for mode in list(QUEUES.keys()):
                if is_duel_mode(mode):
                    continue
                while await try_pair(mode):
                    pass
            await expire_draft_turns()
        except asyncio.CancelledError:
            return
        except Exception as exc:  # цикл не должен умирать из-за одной ошибки
            log("matchmaker_error", error=str(exc))



async def handle_find_match(ws, player_id: str, data: dict) -> None:
    from pvp_core import CONNECTED_CLIENTS, LOBBIES, duel_code, is_duel_mode, log, normalize_mode, now, send_json; from pvp_rating import rating_of
    mode = normalize_mode(data.get("mode", "classic"))
    drop_from_queues(player_id)

    if is_duel_mode(mode):
        code = duel_code(mode)
        if not code:
            await send_json(ws, {"type": "lobby_not_found", "code": "", "reason": "bad_code"})
            return
        wants_host = bool(data.get("host", False))
        lobby = LOBBIES.get(code)
        if wants_host:
            if lobby is not None and lobby.get("host") not in (None, player_id):
                await send_json(ws, {"type": "lobby_not_found", "code": code, "reason": "code_busy"})
                return
            lobby = LOBBIES.setdefault(code, {"host": player_id, "guest": None, "created_at": now()})
            lobby["host"] = player_id
            lobby["guest"] = None
            lobby["last_seen"] = now()
            log("lobby_created", code=code, host=player_id)
        else:
            if lobby is None:
                await send_json(ws, {"type": "lobby_not_found", "code": code, "reason": "no_lobby"})
                log("lobby_not_found", player=player_id, code=code, reason="no_lobby")
                return
            if lobby.get("host") not in CONNECTED_CLIENTS:
                LOBBIES.pop(code, None)
                await send_json(ws, {"type": "lobby_not_found", "code": code, "reason": "host_left"})
                log("lobby_not_found", player=player_id, code=code, reason="host_left")
                return
            if lobby.get("guest") not in (None, player_id):
                await send_json(ws, {"type": "lobby_not_found", "code": code, "reason": "lobby_full"})
                return
            lobby["guest"] = player_id
            lobby["last_seen"] = now()
            log("lobby_joined", player=player_id, code=code)

    depth = enqueue(player_id, mode)
    log("searching", player=player_id, mode=mode, queue=depth, rating=rating_of(player_id))

    if not await try_pair(mode):
        if is_duel_mode(mode):
            await send_json(ws, {
                "type": "lobby_state",
                "code": duel_code(mode),
                "waiting": True,
                "guest_present": False,
            })
        return



async def handle_leave_room(player_id: str, data: dict) -> None:
    from pvp_core import GRACE_TASKS, ROOMS, log, send_to; from pvp_match import finish_room
    room_id = str(data.get("room_id", ""))
    room = ROOMS.get(room_id)
    if not room or player_id not in (room["p1"], room["p2"]):
        return
    opponent_id = room["p2"] if player_id == room["p1"] else room["p1"]
    if room.get("mode") == "draft" and not room.get("started"):
        ROOMS.pop(room_id, None)
        task = GRACE_TASKS.pop(room_id, None)
        if task and not task.done():
            task.cancel()
        await send_to(opponent_id, {"type": "game_finished", "winner_id": opponent_id, "reason": "opponent_left_draft"})
        log("draft_left", room=room_id, player=player_id)
        return
    await finish_room(room_id, opponent_id, "left_room")


