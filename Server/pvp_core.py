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

def _load_env_file() -> None:
    """Читает рядом лежащий pvp.env (KEY=VALUE) для переменных, которых нет в
    окружении. Само устройство рестарта (SIGHUP → os.execv) окружение сохраняет,
    но при запуске «с нуля» — панелью хостинга, init-скриптом, после падения —
    переменных нет, и сервер молча работал без ключа Firebase и без БД
    (require_auth=false, кланы/прогресс → 404). Файл-настройки возвращают
    конфигурацию в любом случае; окружение по-прежнему имеет приоритет.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pvp.env")
    try:
        with open(path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        pass



_load_env_file()
GRACE_SECONDS = float(os.environ.get("PVP_GRACE_SECONDS", "20"))
PROTOCOL_VERSION = int(os.environ.get("PVP_PROTOCOL_VERSION", "3"))
MIN_SUPPORTED_VERSION = int(os.environ.get("PVP_MIN_PROTOCOL_VERSION", "1"))

FIREBASE_API_KEY = (os.environ.get("PVP_FIREBASE_API_KEY") or os.environ.get("FIREBASE_API_KEY") or "").strip()
REQUIRE_AUTH = os.environ.get("PVP_REQUIRE_AUTH", "1" if FIREBASE_API_KEY else "0") == "1"
ALLOW_GUESTS = os.environ.get("PVP_ALLOW_GUESTS", "1") == "1"
AUTH_CACHE_TTL = float(os.environ.get("PVP_AUTH_CACHE_TTL", "600"))
AUTH_TIMEOUT = float(os.environ.get("PVP_AUTH_TIMEOUT", "4"))

MAX_CLIENTS = int(os.environ.get("PVP_MAX_CLIENTS", "400"))
MAX_PER_IP = int(os.environ.get("PVP_MAX_PER_IP", "0"))
MAX_MSG_PER_SEC = float(os.environ.get("PVP_MAX_MSG_PER_SEC", "25"))
MAX_MSG_BYTES = int(os.environ.get("PVP_MAX_MSG_BYTES", "65536"))
HELLO_TIMEOUT = float(os.environ.get("PVP_HELLO_TIMEOUT", "15"))
ALLOW_LEGACY = os.environ.get("PVP_ALLOW_LEGACY_CLIENTS", "1") == "1"

AC_STRIKES = int(os.environ.get("PVP_AC_STRIKES", "3"))
AC_MAX_WAVE_JUMP = int(os.environ.get("PVP_AC_MAX_WAVE_JUMP", "6"))
AC_MAX_WAVE = int(os.environ.get("PVP_AC_MAX_WAVE", "300"))
AC_MAX_HP = int(os.environ.get("PVP_AC_MAX_HP", "100000"))
AC_MAX_MONEY = float(os.environ.get("PVP_AC_MAX_MONEY", "1000000"))
AC_MAX_TOWERS = int(os.environ.get("PVP_AC_MAX_TOWERS", "120"))
AC_MAX_ENEMIES = int(os.environ.get("PVP_AC_MAX_ENEMIES", "400"))
AC_SPELL_PER_SEC = float(os.environ.get("PVP_AC_SPELL_PER_SEC", "8"))

STATS_TOKEN = os.environ.get("PVP_STATS_TOKEN", "").strip()
STATS_FILE = os.environ.get(
    "PVP_STATS_FILE",
    os.path.join(os.path.expanduser("~"), "pvp_stats", "battles.jsonl"),
)
LOG_JSON = os.environ.get("PVP_LOG_JSON", "0") == "1"
## Свой журнал в файле: пишется всегда в JSON-строках, чтобы его можно было грепать.
## На alwaysdata удобно указать ~/pvp_logs/server.log — тогда логи не зависят от панели.
LOG_FILE = os.environ.get("PVP_LOG_FILE", "").strip()
LOG_FILE_MAX = int(os.environ.get("PVP_LOG_FILE_MAX_BYTES", "5000000"))
LOG_HEARTBEAT = float(os.environ.get("PVP_LOG_HEARTBEAT", "60"))

LOBBY_TTL_SECONDS = 300.0  # пустое лобби без гостя живёт не дольше 5 минут
QUEUE_TTL_SECONDS = 120.0  # сколько игрок может висеть в очереди без пинга

## ---------------------- Подбор соперников по рейтингу ----------------------
## Рейтинг Эло: новичок начинает с PVP_RATING_START (0), за победу +20…+30,
## за поражение −15…−23 (чем сильнее соперник, тем выгоднее победа).
## Ниже PVP_RATING_MIN (0) рейтинг упасть не может. Уровень славы в стартовый
## рейтинг не подмешивается: рейтинг растёт только боями. Окно разрыва рейтинга растёт со временем ожидания: сначала играем
## только с равными, потом — с кем придётся.
RATING_START = int(os.environ.get("PVP_RATING_START", "0"))
RATING_WIN_MIN = int(os.environ.get("PVP_RATING_WIN_MIN", "20"))    # победа над слабым
RATING_WIN_MAX = int(os.environ.get("PVP_RATING_WIN_MAX", "30"))    # победа над сильным
RATING_LOSS_MIN = int(os.environ.get("PVP_RATING_LOSS_MIN", "15"))  # поражение от сильного
RATING_LOSS_MAX = int(os.environ.get("PVP_RATING_LOSS_MAX", "23"))  # поражение от слабого
## Время боя тоже влияет: затяжная битва даёт больше очков за победу и меньше
## снимает за поражение (проиграть в равной долгой борьбе не так обидно).
RATING_TIME_FAST_S = float(os.environ.get("PVP_RATING_TIME_FAST_S", "180"))   # быстрый бой
RATING_TIME_LONG_S = float(os.environ.get("PVP_RATING_TIME_LONG_S", "900"))   # затяжной бой
RATING_TIME_WEIGHT = float(os.environ.get("PVP_RATING_TIME_WEIGHT", "0.4"))   # доля «времени» в очках
## Подсев стартового рейтинга по уровню славы. По умолчанию 0 — все новички
## начинают ровно с PVP_RATING_START (0). Ненулевое значение оставлено только
## для тестов подбора, где нужно быстро создать игроков с большим разрывом.
RATING_LEVEL_STEP = int(os.environ.get("PVP_RATING_LEVEL_STEP", "0"))
RATING_MIN = int(os.environ.get("PVP_RATING_MIN", "0"))  # ниже нуля рейтинг не падает
RATING_MAX = int(os.environ.get("PVP_RATING_MAX", "2400"))
RATING_FILE = os.environ.get(
    "PVP_RATING_FILE",
    os.path.join(os.path.expanduser("~"), "pvp_stats", "ratings.json"),
)
MATCH_BASE_WINDOW = int(os.environ.get("PVP_MATCH_WINDOW", "120"))            # сразу после входа в поиск
MATCH_WINDOW_GROWTH = float(os.environ.get("PVP_MATCH_WINDOW_GROWTH", "80"))   # + за секунду ожидания
MATCH_MAX_WINDOW = int(os.environ.get("PVP_MATCH_MAX_WINDOW", "1500"))         # потолок разрыва
MATCH_FORCE_AFTER = float(os.environ.get("PVP_MATCH_FORCE_AFTER", "30"))       # «лучше кто угодно»
MATCH_TICK = float(os.environ.get("PVP_MATCH_TICK", "2"))                      # как часто пересматриваем очередь

PUBLIC_MODES = ("classic", "mirror", "modifiers", "draft")
DUEL_PREFIX = "duel:"

STARTED_AT = time.time()

# ----------------------------------- Состояние --------------------------------
CONNECTED_CLIENTS = {}   # {player_id: connection}
PLAYER_META = {}         # {player_id: {...auth, uid, nick, ip, strikes, rate-limit...}}
UID_CONNECTIONS = {}     # {uid: player_id} — один активный сокет на аккаунт

QUEUES = {}              # {mode: [player_id, ...]}
QUEUE_META = {}          # {mode: {player_id: last_seen_ts}}
QUEUE_SINCE = {}         # {mode: {player_id: ts первого входа в поиск}} — для окна рейтинга
PLAYER_QUEUE = {}        # {player_id: mode}
RATINGS = {}             # {player_id: {"r": рейтинг, "w": побед, "l": поражений, "g": боёв}}
LOBBIES = {}             # {code: {"host": pid, "guest": pid|None, "created_at", "last_seen"}}
ROOMS = {}               # {room_id: {...}}
GRACE_TASKS = {}         # {room_id: asyncio.Task}

AUTH_CACHE = {}          # {token: (result, ts)}

METRICS = {
    "connections_total": 0,
    "connections_rejected": 0,
    "auth_ok": 0,
    "auth_failed": 0,
    "guests": 0,
    "messages_in": 0,
    "messages_out": 0,
    "messages_dropped": 0,
    "matches_created": 0,
    "battles_finished": 0,
    "anticheat_warnings": 0,
    "anticheat_disqualifications": 0,
    "protocol_mismatch": 0,
}

BATTLE_AGG = {
    "total": 0,
    "by_mode": {},   # mode -> агрегаты
    "recent": [],    # последние битвы (для /stats)
}
HISTORY_LIMIT = 500


# ------------------------------------ Логи ------------------------------------

def log(event: str, **fields) -> None:
    """Одна строка на событие: JSON при PVP_LOG_JSON=1, иначе читаемый текст.

    Если задан PVP_LOG_FILE — та же строка (всегда в JSON) дописывается в файл.
    """
    payload = {"ts": round(time.time(), 3), "event": event}
    payload.update(fields)
    if LOG_JSON:
        print(json.dumps(payload, ensure_ascii=False), flush=True)
    else:
        tail = " ".join(f"{k}={v}" for k, v in fields.items())
        print(f"[{time.strftime('%H:%M:%S')}] {event} {tail}".rstrip(), flush=True)
    write_log_file(payload)



def write_log_file(payload: dict) -> None:
    if not LOG_FILE:
        return
    try:
        folder = os.path.dirname(LOG_FILE)
        if folder:
            os.makedirs(folder, exist_ok=True)
        if os.path.exists(LOG_FILE) and LOG_FILE_MAX > 0 and os.path.getsize(LOG_FILE) > LOG_FILE_MAX:
            try:
                os.replace(LOG_FILE, LOG_FILE + ".1")
            except Exception as exc:
                log("wide_except", where="write_log_file:" + str(253), error=str(exc))
                pass
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception as exc:
        log("wide_except", where="write_log_file:" + str(257), error=str(exc))
        pass



def now() -> float:
    return time.monotonic()



def uptime() -> float:
    return time.time() - STARTED_AT



# ---------------------------------- Утилиты -----------------------------------

def normalize_mode(raw_mode) -> str:
    """Режим сохраняется как есть: duel:CODE и modifiers не должны схлопываться."""
    mode = str(raw_mode or "").strip()
    if not mode:
        return "classic"
    lowered = mode.lower()
    if lowered.startswith(DUEL_PREFIX):
        code = "".join(ch for ch in mode[len(DUEL_PREFIX):].upper() if ch.isalnum())
        return DUEL_PREFIX + code if code else "classic"
    if lowered in PUBLIC_MODES:
        return lowered
    return "classic"



def is_duel_mode(mode: str) -> bool:
    return mode.startswith(DUEL_PREFIX)



def duel_code(mode: str) -> str:
    return mode[len(DUEL_PREFIX):]



async def send_json(ws, data) -> None:
    try:
        await ws.send(json.dumps(data, ensure_ascii=False))
        METRICS["messages_out"] += 1
    except Exception as exc:
        log("wide_except", where="send_json:" + str(698), error=str(exc))
        METRICS["messages_dropped"] += 1



async def send_to(player_id: str, data) -> None:
    ws = CONNECTED_CLIENTS.get(player_id)
    if ws is not None:
        await send_json(ws, data)



async def broadcast_room(room: dict, data) -> None:
    for pid in (room["p1"], room["p2"]):
        await send_to(pid, data)



def meta_of(player_id: str) -> dict:
    return PLAYER_META.setdefault(player_id, {
        "auth": "guest",
        "uid": "",
        "nick": "",
        "ip": "",
        "connected_at": now(),
        "rate_tokens": float(MAX_MSG_PER_SEC * 2),
        "rate_ts": now(),
        "strikes": 0,
        "hello": False,
        "protocol": 0,
    })



# ------------------------------ Аутентификация --------------------------------

async def verify_firebase_token(token: str) -> dict:
    """Проверяет ID-token через Firebase (accounts:lookup) и возвращает {uid|error}."""
    cached = AUTH_CACHE.get(token)
    if cached is not None:
        result, ts = cached
        if time.monotonic() - ts < AUTH_CACHE_TTL:
            return result
        AUTH_CACHE.pop(token, None)

    if not FIREBASE_API_KEY:
        result = {"error": "no_api_key"}
        AUTH_CACHE[token] = (result, time.monotonic())
        return result

    url = f"https://identitytoolkit.googleapis.com/v1/accounts:lookup?key={FIREBASE_API_KEY}"
    body = json.dumps({"idToken": token}).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})

    def _call() -> dict:
        with urllib.request.urlopen(request, timeout=AUTH_TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8"))

    try:
        payload = await asyncio.to_thread(_call)
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
        except Exception as exc:
            log("wide_except", where="verify_firebase_token:" + str(756), error=str(exc))
            payload = {}
        message = str((payload.get("error") or {}).get("message", "http_error"))
        result = {"error": message}
        if "EXPIRED" not in message and "INVALID" not in message:
            # сетевые/серверные сбои не кэшируем, чтобы не блокировать вход
            return result
        AUTH_CACHE[token] = (result, time.monotonic())
        return result
    except Exception as exc:  # pragma: no cover - сеть
        return {"error": f"network:{exc}"}

    users = payload.get("users") or []
    if not users:
        result = {"error": "no_user"}
        AUTH_CACHE[token] = (result, time.monotonic())
        return result
    user = users[0]
    if user.get("disabled"):
        result = {"error": "disabled"}
        AUTH_CACHE[token] = (result, time.monotonic())
        return result
    result = {
        "uid": str(user.get("localId", "")),
        "email": str(user.get("email", "")),
        "verified": bool(user.get("emailVerified", False)),
    }
    AUTH_CACHE[token] = (result, time.monotonic())
    return result



# -------------------------------- Ограничения ---------------------------------

def take_rate_token(meta: dict) -> bool:
    """Простой token bucket: не больше MAX_MSG_PER_SEC сообщений в секунду."""
    t = now()
    elapsed = max(0.0, t - float(meta.get("rate_ts", t)))
    meta["rate_ts"] = t
    capacity = MAX_MSG_PER_SEC * 2
    meta["rate_tokens"] = min(capacity, float(meta.get("rate_tokens", capacity)) + elapsed * MAX_MSG_PER_SEC)
    if meta["rate_tokens"] < 1.0:
        METRICS["messages_dropped"] += 1
        return False
    meta["rate_tokens"] -= 1.0
    return True



def client_ip(websocket) -> str:
    try:
        headers = websocket.request.headers  # websockets >= 14
        forwarded = headers.get("X-Forwarded-For") or ""
        if forwarded:
            return forwarded.split(",")[0].strip()
    except Exception as exc:
        log("wide_except", where="client_ip:" + str(808), error=str(exc))
        pass
    try:
        return str(websocket.remote_address[0])
    except Exception as exc:
        log("wide_except", where="client_ip:" + str(812), error=str(exc))
        return ""



def count_ip_clients() -> dict:
    ips = {}
    for meta in PLAYER_META.values():
        ip = meta.get("ip", "")
        if ip:
            ips[ip] = ips.get(ip, 0) + 1
    return ips



# --------------------------------- Статистика ---------------------------------

def _mode_agg(mode: str) -> dict:
    norm = "duel" if str(mode or "").lower().startswith("duel") else (mode or "classic")
    return BATTLE_AGG["by_mode"].setdefault(norm, {
        "count": 0,
        "waves": [],
        "durations": [],
        "hp_left": [],
        "spells": [],
        "towers": [],
        "wins_p0": 0,
        "wins_p1": 0,
        "anticheat": 0,
        "guests": 0,
        "draws": 0,
    })



def _push(bucket: list, value: float) -> None:
    bucket.append(value)
    if len(bucket) > HISTORY_LIMIT:
        del bucket[0:len(bucket) - HISTORY_LIMIT]



def _percentile(values: list, q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
    return float(ordered[idx])



async def heartbeat_logger() -> None:
    """Раз в LOG_HEARTBEAT секунд пишет строку со счётчиками — видно, что сервис жив."""
    while True:
        await asyncio.sleep(LOG_HEARTBEAT)
        log("heartbeat",
            online=len(CONNECTED_CLIENTS),
            rooms=len(ROOMS),
            lobbies=len(LOBBIES),
            queues=sum(len(q) for q in QUEUES.values()),
            battles=BATTLE_AGG["total"],
            uptime_s=int(uptime()))


