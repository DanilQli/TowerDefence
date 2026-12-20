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

# ---------------------------------- Обработчики -------------------------------

async def handle_hello(ws, session_id: str, data: dict) -> str:
    """Возвращает идентификатор игрока (uid или гость). Пустая строка — отказ."""
    from pvp_core import ALLOW_GUESTS, CONNECTED_CLIENTS, GRACE_SECONDS, METRICS, MIN_SUPPORTED_VERSION, PROTOCOL_VERSION, RATINGS, REQUIRE_AUTH, UID_CONNECTIONS, log, meta_of, send_json, verify_firebase_token; from pvp_rating import rating_of, save_ratings_throttled, seed_rating
    raw_version = data.get("v", PROTOCOL_VERSION)
    try:
        claimed_version = int(raw_version)
    except (TypeError, ValueError):
        claimed_version = PROTOCOL_VERSION
    meta = meta_of(session_id)
    meta["hello"] = True
    meta["protocol"] = claimed_version
    meta["nick"] = str(data.get("nick", ""))[:32]
    try:
        meta["level"] = max(0, int(data.get("level", 0)))
    except (TypeError, ValueError):
        meta["level"] = 0

    if claimed_version < MIN_SUPPORTED_VERSION:
        METRICS["protocol_mismatch"] += 1
        await send_json(ws, {
            "type": "update_required",
            "v": PROTOCOL_VERSION,
            "client_v": claimed_version,
            "reason": "protocol_too_old",
        })
        log("protocol_mismatch", player=session_id, client_v=claimed_version)
        await ws.close(code=4406, reason="update_required")
        return ""

    token = str(data.get("token", "")).strip()
    uid = ""
    auth_kind = "guest"

    if token:
        result = await verify_firebase_token(token)
        if result.get("uid"):
            uid = result["uid"]
            auth_kind = "firebase"
            METRICS["auth_ok"] += 1
        else:
            METRICS["auth_failed"] += 1
            log("auth_failed", player=session_id, reason=result.get("error", "invalid"))
            if REQUIRE_AUTH:
                await send_json(ws, {"type": "auth_failed", "reason": str(result.get("error", "invalid"))})
                await ws.close(code=4401, reason="auth_failed")
                return ""
    elif REQUIRE_AUTH:
        METRICS["auth_failed"] += 1
        await send_json(ws, {"type": "auth_failed", "reason": "token_required"})
        await ws.close(code=4401, reason="auth_required")
        return ""
    elif not ALLOW_GUESTS:
        await send_json(ws, {"type": "auth_failed", "reason": "guests_disabled"})
        await ws.close(code=4401, reason="guests_disabled")
        return ""

    if auth_kind == "guest":
        METRICS["guests"] += 1

    # один активный сокет на аккаунт: старое соединение закрываем, новое пускаем
    if uid and uid in UID_CONNECTIONS:
        old_pid = UID_CONNECTIONS[uid]
        old_ws = CONNECTED_CLIENTS.get(old_pid)
        if old_ws is not None and old_ws is not ws:
            await send_json(old_ws, {"type": "replaced_by_new_connection"})
            try:
                await old_ws.close(code=4402, reason="replaced")
            except Exception as exc:
                log("wide_except", where="handle_hello:" + str(1458), error=str(exc))
                pass
        UID_CONNECTIONS.pop(uid, None)

    player_id = f"u_{uid}" if uid else f"g_{session_id}"
    meta["auth"] = auth_kind
    meta["uid"] = uid
    if uid:
        UID_CONNECTIONS[uid] = player_id

    was_known = player_id in RATINGS
    old_nick = str(RATINGS.get(player_id, {}).get("nick", ""))
    old_level = int(RATINGS.get(player_id, {}).get("level", 0))
    seed_rating(player_id, int(meta.get("level", 0)))
    if player_id in RATINGS:
        RATINGS[player_id]["nick"] = str(meta.get("nick", ""))[:32]
        RATINGS[player_id]["level"] = int(meta.get("level", 0))
    # Аккаунт новый или сменил ник/уровень — фиксируем в файле, чтобы он
    # остался в общем рейтинге и после перезапуска сервиса.
    if uid and (not was_known
                or old_nick != RATINGS[player_id].get("nick", "")
                or old_level != int(RATINGS[player_id].get("level", 0))):
        save_ratings_throttled()
    await send_json(ws, {
        "type": "hello_ok",
        "v": PROTOCOL_VERSION,
        "auth": auth_kind,
        "uid": uid,
        "my_id": player_id,
        "rating": rating_of(player_id),
        "grace_seconds": GRACE_SECONDS,
        "server_time": int(time.time()),
        "features": ["draft_pickban_v1"],
    })
    log("hello_ok", player=player_id, auth=auth_kind, client_v=claimed_version)
    return player_id



# ----------------------------------- Соединение --------------------------------

async def handler(websocket, *_args):
    # Тело POST-запроса без Upgrade дочитываем здесь: у websockets 14+ это
    # соединение уже принято, а bytes сверх заголовков лежат в его буфере.
    # Без дочитывания гость прокси считает ответ «оборванным» → 502.
    from pvp_core import ALLOW_LEGACY, CONNECTED_CLIENTS, GRACE_SECONDS, HELLO_TIMEOUT, LOBBIES, MAX_CLIENTS, MAX_MSG_BYTES, MAX_PER_IP, METRICS, PLAYER_META, PLAYER_QUEUE, PROTOCOL_VERSION, client_ip, count_ip_clients, duel_code, is_duel_mode, log, meta_of, now, send_json, take_rate_token; from pvp_http import _drain_body; from pvp_lobby import close_lobby, drop_from_queues, handle_draft_action, handle_find_match, handle_leave_room, notify_lobby_closed; from pvp_match import handle_game_over, handle_ready, handle_rejoin, handle_spell_cast, handle_update_state
    body_reader = getattr(websocket, "body_reader", None)
    if body_reader is not None and not body_reader.done:
        try:
            await asyncio.wait_for(_drain_body(body_reader), timeout=10.0)
        except Exception as exc:
            log("wide_except", where="handler:" + str(1730), error=str(exc))
            pass
    session_id = str(uuid.uuid4())
    player_id = session_id
    CONNECTED_CLIENTS[player_id] = websocket
    meta = meta_of(player_id)
    meta["ip"] = client_ip(websocket)
    meta["connected_at"] = now()
    METRICS["connections_total"] += 1
    log("connected", session=session_id, ip=meta["ip"], online=len(CONNECTED_CLIENTS))

    if len(CONNECTED_CLIENTS) > MAX_CLIENTS:
        METRICS["connections_rejected"] += 1
        await send_json(websocket, {"type": "server_full", "limit": MAX_CLIENTS})
        await websocket.close(code=4409, reason="server_full")
        CONNECTED_CLIENTS.pop(player_id, None)
        return

    if MAX_PER_IP > 0:
        same_ip = count_ip_clients()
        if same_ip.get(meta["ip"], 0) > MAX_PER_IP:
            METRICS["connections_rejected"] += 1
            await send_json(websocket, {"type": "too_many_connections", "limit": MAX_PER_IP})
            await websocket.close(code=4409, reason="too_many_connections")
            CONNECTED_CLIENTS.pop(player_id, None)
            PLAYER_META.pop(player_id, None)
            return

    loose_until = now() + HELLO_TIMEOUT

    try:
        async for message in websocket:
            METRICS["messages_in"] += 1
            if len(message) > MAX_MSG_BYTES:
                METRICS["messages_dropped"] += 1
                await send_json(websocket, {"type": "payload_too_large", "limit": MAX_MSG_BYTES})
                continue
            if not take_rate_token(meta):
                continue
            try:
                data = json.loads(message)
            except Exception as exc:
                log("wide_except", where="handler:" + str(1771), error=str(exc))
                continue
            if not isinstance(data, dict):
                continue

            action = data.get("type")

            if action == "hello":
                claimed = await handle_hello(websocket, player_id, data)
                if not claimed:
                    return
                CONNECTED_CLIENTS.pop(player_id, None)
                CONNECTED_CLIENTS[claimed] = websocket
                PLAYER_META[claimed] = PLAYER_META.pop(player_id, meta)
                player_id = claimed
                continue

            if not meta.get("hello"):
                if ALLOW_LEGACY:
                    # старые сборки: работаем как гость без приветствия
                    meta["hello"] = True
                    meta["protocol"] = 1
                    await send_json(websocket, {
                        "type": "hello_ok",
                        "v": PROTOCOL_VERSION,
                        "auth": "guest",
                        "legacy": True,
                        "my_id": player_id,
                        "grace_seconds": GRACE_SECONDS,
                    })
                elif now() > loose_until:
                    await send_json(websocket, {"type": "hello_required"})
                    await websocket.close(code=4408, reason="hello_timeout")
                    return
                else:
                    continue

            if action == "find_match":
                await handle_find_match(websocket, player_id, data)
            elif action == "draft_action":
                await handle_draft_action(player_id, data)
            elif action == "cancel_search":
                for mode in drop_from_queues(player_id):
                    if is_duel_mode(mode):
                        code = duel_code(mode)
                        lobby = LOBBIES.get(code, {})
                        if lobby.get("host") == player_id:
                            close_lobby(code, "host_cancelled")
                            await notify_lobby_closed(code, "host_left")
                log("search_cancelled", player=player_id)
            elif action == "ready":
                await handle_ready(player_id, data)
            elif action == "update_state":
                await handle_update_state(player_id, data)
            elif action == "spell_cast":
                await handle_spell_cast(player_id, data)
            elif action == "game_over":
                await handle_game_over(websocket, player_id, data)
            elif action == "leave_room":
                await handle_leave_room(player_id, data)
            elif action == "rejoin":
                claimed = await handle_rejoin(websocket, session_id, player_id, data)
                if claimed and claimed != player_id:
                    CONNECTED_CLIENTS.pop(player_id, None)
                    PLAYER_META[claimed] = PLAYER_META.pop(player_id, meta)
                    player_id = claimed
            elif action in ("ping", "heartbeat"):
                lobby_mode = PLAYER_QUEUE.get(player_id)
                if lobby_mode and is_duel_mode(lobby_mode):
                    lobby = LOBBIES.get(duel_code(lobby_mode))
                    if lobby:
                        lobby["last_seen"] = now()
                await send_json(websocket, {"type": "pong", "ts": int(time.time())})

    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        await cleanup_session(player_id, session_id, websocket)



async def cleanup_session(player_id: str, session_id: str, websocket) -> None:
    """Убирает игрока после закрытия сокета: очереди, лобби, комнаты, лобби-коды.

    Отдельная функция (а не тело finally), чтобы выход по раннему условию не был
    «return в finally» — Python 3.14 предупреждает о таком коде.
    """
    from pvp_core import CONNECTED_CLIENTS, GRACE_SECONDS, GRACE_TASKS, LOBBIES, PLAYER_META, ROOMS, UID_CONNECTIONS, duel_code, is_duel_mode, log, send_to; from pvp_lobby import close_lobby, drop_from_queues, notify_lobby_closed; from pvp_match import start_grace
    owner = CONNECTED_CLIENTS.get(player_id) is websocket
    if CONNECTED_CLIENTS.get(session_id) is websocket:
        CONNECTED_CLIENTS.pop(session_id, None)
    if not owner:
        # Сокет уже переехал к другому player_id (hello/rejoin) — просто чистим очередь.
        drop_from_queues(player_id)
        log("socket_detached", session=session_id, player=player_id)
        return

    was_in_room = [rid for rid, r in ROOMS.items() if player_id in (r["p1"], r["p2"])]
    CONNECTED_CLIENTS.pop(player_id, None)
    uid = str(PLAYER_META.get(player_id, {}).get("uid", ""))
    if uid and UID_CONNECTIONS.get(uid) == player_id:
        UID_CONNECTIONS.pop(uid, None)

    for mode in drop_from_queues(player_id):
        if is_duel_mode(mode):
            code = duel_code(mode)
            lobby = LOBBIES.get(code, {})
            if lobby.get("host") == player_id:
                close_lobby(code, "host_left")
                await notify_lobby_closed(code, "host_left", except_id=player_id)
            elif lobby.get("guest") == player_id:
                lobby["guest"] = None

    for room_id in was_in_room:
        room = ROOMS.get(room_id)
        if not room:
            continue
        survivor = room["p2"] if player_id == room["p1"] else room["p1"]
        if not room["started"] and room.get("mode") != "draft":
            GRACE_TASKS.pop(room_id, None)
            ROOMS.pop(room_id, None)
            if is_duel_mode(room["mode"]):
                LOBBIES.pop(duel_code(room["mode"]), None)
            await send_to(survivor, {"type": "game_finished", "winner_id": survivor,
                                     "reason": "opponent_left_lobby"})
            log("room_closed_before_start", room=room_id, player=player_id)
            continue
        start_grace(room_id, player_id)
        await send_to(survivor, {
            "type": "opponent_disconnected",
            "room_id": room_id,
            "grace_seconds": GRACE_SECONDS,
        })
        log("player_disconnected_in_battle", player=player_id, room=room_id, grace=GRACE_SECONDS)

    PLAYER_META.pop(player_id, None)
    log("disconnected", player=player_id, online=len(CONNECTED_CLIENTS))



async def sweeper() -> None:
    """Чистит протухшие лобби и очереди: клиенты могут умереть, не закрыв сокет."""
    from pvp_core import CONNECTED_CLIENTS, LOBBIES, LOBBY_TTL_SECONDS, QUEUES, QUEUE_TTL_SECONDS, RATINGS, now, send_to; from pvp_lobby import close_lobby, drop_from_queues, notify_lobby_closed, queue_meta
    while True:
        await asyncio.sleep(5.0)
        t = now()
        for code, lobby in list(LOBBIES.items()):
            if lobby.get("host") not in CONNECTED_CLIENTS:
                close_lobby(code, "host_gone")
                await notify_lobby_closed(code, "host_left")
                continue
            if lobby.get("guest") is None and t - float(lobby.get("created_at", t)) > LOBBY_TTL_SECONDS:
                close_lobby(code, "expired")
                await notify_lobby_closed(code, "expired")
        for mode, queue in list(QUEUES.items()):
            meta = queue_meta(mode)
            for pid in list(queue):
                if pid not in CONNECTED_CLIENTS:
                    drop_from_queues(pid)
                    continue
                if t - float(meta.get(pid, t)) > QUEUE_TTL_SECONDS:
                    drop_from_queues(pid)
                    await send_to(pid, {"type": "search_timeout"})

        # Гостевые записи рейтинга живут только пока игрок на сервере: иначе
        # словарь растёт с каждым подключением.
        for pid in list(RATINGS.keys()):
            if pid.startswith("g_") and pid not in CONNECTED_CLIENTS:
                RATINGS.pop(pid, None)



def _signal_hot_restart() -> None:
    """Посылаем себе SIGHUP: main() поймает его и перезапустит процесс."""
    from pvp_core import log
    try:
        os.kill(os.getpid(), signal.SIGHUP)
    except Exception as exc:  # pragma: no cover
        log("restart_signal_failed", error=str(exc))



async def main() -> None:
    from pvp_core import ALLOW_GUESTS, BATTLE_AGG, CONNECTED_CLIENTS, FIREBASE_API_KEY, GRACE_SECONDS, MAX_MSG_BYTES, PROTOCOL_VERSION, REQUIRE_AUTH, STATS_FILE, STATS_TOKEN, heartbeat_logger, log, uptime, verify_firebase_token; from pvp_http import process_request; from pvp_lobby import matchmaker; from pvp_rating import load_ratings
    parser = argparse.ArgumentParser(description="PvP-сервер Tower Defense")
    # На хостингах (alwaysdata, Render, Koyeb и т.п.) адрес и порт приходят в
    # переменных окружения IP и PORT: слушать нужно ровно их, иначе прокси
    # хостинга не сможет достучаться до процесса.
    # --host по умолчанию не задан: ниже выбираем адрес из IP или :: (IPv6) —
    # именно этого требует alwaysdata («program must listen in IPv6 on :: or $IP»).
    parser.add_argument("--host", default=None,
                        help="адрес прослушивания; по умолчанию IP из окружения, иначе :: (IPv6)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    parser.add_argument("--grace", type=float, default=GRACE_SECONDS,
                        help="секунды на переподключение игрока посреди боя")
    args = parser.parse_args()
    globals()["GRACE_SECONDS"] = float(args.grace)

    if REQUIRE_AUTH and not FIREBASE_API_KEY:
        log("warn", message="PVP_REQUIRE_AUTH=1 без PVP_FIREBASE_API_KEY: токены проверить нечем, "
                            "пускать будем только гостей при ALLOW_GUESTS")
    if not FIREBASE_API_KEY:
        log("warn", message="PVP_FIREBASE_API_KEY не задан — аутентификация по Firebase выключена")

    load_ratings()
    asyncio.create_task(sweeper())
    asyncio.create_task(heartbeat_logger())
    asyncio.create_task(matchmaker())

    stop_event = asyncio.Event()
    stop_kind = {"hard": False, "restart": False}

    def _stop(*_args) -> None:
        stop_kind["hard"] = True
        stop_event.set()

    def _restart(*_args) -> None:
        # alwaysdata умеет «hot restart» по сигналу: запускаемся заново сами.
        stop_kind["restart"] = True
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _stop)
        except NotImplementedError:  # pragma: no cover - Windows
            pass
    if hasattr(signal, "SIGHUP"):
        try:
            loop.add_signal_handler(signal.SIGHUP, _restart)
        except NotImplementedError:  # pragma: no cover - Windows
            pass

    # Кандидаты адреса: явный --host → $IP → :: (IPv6, требование alwaysdata) → 0.0.0.0
    env_ip = os.environ.get("IP", "").strip()
    # HTTP-фронт включается по умолчанию: websockets 14+ не читает тело
    # POST-запросов и закрывает такие соединения — из-за этого /api/* отдавали
    # 502 у всех клиентов. Отключить можно PVP_HTTP_FRONT=0 (тогда останется
    # прежняя схема «один websockets-сервер»).
    http_front = os.environ.get("PVP_HTTP_FRONT", "1") != "0"
    internal_port = int(os.environ.get("PVP_INTERNAL_PORT", str(args.port + 1)))
    if http_front:
        candidates = ["127.0.0.1"]
    elif args.host:
        candidates = [args.host]
    elif env_ip:
        candidates = [env_ip]
    else:
        candidates = ["::", "0.0.0.0"]

    # Отладка HTTP-слоя: PVP_WS_DEBUG=1 печатает в лог причины отказа
    # (websockets по умолчанию молча закрывает соединение на плохом запросе).
    if os.environ.get("PVP_WS_DEBUG", "0") == "1":
        _logging.getLogger("websockets.server").setLevel(_logging.DEBUG)

    servers = []
    bound = []
    for host in candidates:
        try:
            server = await websockets.serve(handler, host,
                                            internal_port if http_front else args.port,
                                            max_size=MAX_MSG_BYTES,
                                            process_request=process_request)
        except OSError as exc:
            log("bind_failed", host=host,
                port=internal_port if http_front else args.port, error=str(exc))
            continue
        servers.append(server)
        bound.append(host)
        if args.host or env_ip:
            break  # адрес задан явно — второй слушатель не нужен
    if not servers:
        log("bind_all_failed", tried=candidates, port=args.port)
        return

    front_server = None
    front_servers = []
    if http_front:
        try:
            _srv_dir = os.path.dirname(os.path.abspath(__file__))
            if _srv_dir not in sys.path:
                sys.path.insert(0, _srv_dir)
            import http_gateway
            import chat_store
            # Фронт слушает те же адреса, что требует хостинг: без --host это
            # :: (IPv6, требование alwaysdata) И 0.0.0.0 для локальных прогонов.
            front_hosts = [args.host or env_ip] if (args.host or env_ip) else ["::", "0.0.0.0"]
            for front_host in front_hosts:
                try:
                    front_servers.append(await http_gateway.start_front(
                        front_host, args.port, internal_port, verify_firebase_token,
                        chat_store, STATS_TOKEN,
                    ))
                except OSError as exc:
                    log("http_front_bind_failed", host=front_host, port=args.port, error=str(exc))
            if front_servers:
                front_server = front_servers
                log("http_front_started", host=",".join(front_hosts), port=args.port,
                    upstream=internal_port)
        except Exception as exc:
            log("wide_except", where="main:" + str(3672), error=str(exc))
            log("http_front_failed", error=str(exc))
            # Фронт не поднялся — играем без него: сокет уже слушает сам websockets.
            http_front = False

    try:
        log("server_started", host=",".join(bound), port=args.port, protocol=PROTOCOL_VERSION,
            require_auth=REQUIRE_AUTH, allow_guests=ALLOW_GUESTS, grace=GRACE_SECONDS,
            stats_file=STATS_FILE)
        await stop_event.wait()
    finally:
        if front_server is not None:
            for front in front_servers:
                front.close()
        for server in servers:
            server.close()
        for server in servers:
            try:
                await server.wait_closed()
            except Exception as exc:
                log("wide_except", where="main:" + str(3691), error=str(exc))
                pass

    reason = "restart" if stop_kind["restart"] else "shutdown"
    log("shutdown_begin", reason=reason, online=len(CONNECTED_CLIENTS))
    for pid, ws in list(CONNECTED_CLIENTS.items()):
        try:
            await ws.close(code=1012, reason="server_restart")
        except Exception as exc:
            log("wide_except", where="main:" + str(3699), error=str(exc))
            pass
    CONNECTED_CLIENTS.clear()
    log("shutdown_done", reason=reason, battles=BATTLE_AGG["total"], uptime_s=int(uptime()))

    if stop_kind["restart"]:
        # Тот же процесс, тот же порт, свежий код и чистое состояние в памяти.
        sys.stdout.flush()
        sys.stderr.flush()
        log("restart_exec", argv=sys.argv)
        try:
            os.execv(sys.executable, [sys.executable, *sys.argv])
        except Exception as exc:  # pragma: no cover - экзотика
            log("restart_failed", error=str(exc))



if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:  # pragma: no cover
        sys.exit(0)

