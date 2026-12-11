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

PUBLIC_MODES = ("classic", "mirror", "modifiers")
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
            except Exception:
                pass
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception:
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


def queue_of(mode: str) -> list:
    return QUEUES.setdefault(mode, [])


def queue_meta(mode: str) -> dict:
    return QUEUE_META.setdefault(mode, {})


def drop_from_queues(player_id: str) -> list:
    """Убирает игрока из всех очередей. Возвращает список очередей, где он стоял."""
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
    return QUEUE_SINCE.setdefault(mode, {})


def enqueue(player_id: str, mode: str) -> int:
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
    since = queue_since(mode).get(player_id)
    if since is None:
        return 0.0
    return max(0.0, now() - float(since))


# -------------------------------- Рейтинг Эло ---------------------------------
def rating_of(player_id: str) -> int:
    return int(RATINGS.get(player_id, {}).get("r", RATING_START))


def seed_rating(player_id: str, level: int = 0) -> None:
    """Первый рейтинг новичка — ровно PVP_RATING_START (0).

    level оставлен в сигнатуре для совместимости, но в стартовый рейтинг он
    больше не входит: очки даёт только бой, иначе у новичка 40-го уровня
    рейтинг «из воздуха» расходился с тем, что играет на экране.
    """
    if player_id in RATINGS:
        return
    seed = RATING_START + max(0, int(level)) * max(0, RATING_LEVEL_STEP)
    RATINGS[player_id] = {
        "r": max(RATING_MIN, min(RATING_MAX, seed)),
        "w": 0,
        "l": 0,
        "g": 0,
    }


def load_ratings() -> None:
    try:
        with open(RATING_FILE, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except FileNotFoundError:
        log("ratings_empty", file=RATING_FILE)
        return
    except Exception as exc:
        log("ratings_load_failed", file=RATING_FILE, error=str(exc))
        return
    players = payload.get("players") if isinstance(payload, dict) else None
    if not isinstance(players, dict):
        log("ratings_load_failed", file=RATING_FILE, error="bad format")
        return
    for key, item in players.items():
        if not isinstance(item, dict):
            continue
        RATINGS[str(key)] = {
            "r": max(RATING_MIN, min(RATING_MAX, int(item.get("r", RATING_START)))),
            "w": int(item.get("w", 0)),
            "l": int(item.get("l", 0)),
            "g": int(item.get("g", 0)),
            # Ник и уровень храним рядом с рейтингом: иначе после перезапуска
            # в общем рейтинге вместо имён появлялись пустые строки.
            "nick": str(item.get("nick", ""))[:32],
            "level": int(item.get("level", 0)),
        }
    log("ratings_loaded", file=RATING_FILE, players=len(RATINGS))


_RATINGS_FILE_MTIME = 0.0


def reload_ratings_if_changed() -> None:
    """Доливает в память игроков из файла, если файл изменился.

    На alwaysdata сайт может перезапускаться между входами, а бой идут разные
    процессы — файл рейтингов остаётся единственной общей памятью. Без этого
    общий рейтинг в новом процессе видел только тех, кто подключился после его
    старта: отсюда «1 место из 1» у каждого игрока.
    """
    global _RATINGS_FILE_MTIME
    try:
        mtime = os.path.getmtime(RATING_FILE)
    except OSError:
        return
    if mtime <= _RATINGS_FILE_MTIME:
        return
    _RATINGS_FILE_MTIME = mtime
    try:
        with open(RATING_FILE, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except Exception:
        return
    players = payload.get("players") if isinstance(payload, dict) else None
    if not isinstance(players, dict):
        return
    for key, item in players.items():
        if not isinstance(item, dict):
            continue
        pid = str(key)
        if pid in RATINGS:
            continue  # своя, более свежая запись (бой мог закончиться только что)
        RATINGS[pid] = {
            "r": max(RATING_MIN, min(RATING_MAX, int(item.get("r", RATING_START)))),
            "w": int(item.get("w", 0)),
            "l": int(item.get("l", 0)),
            "g": int(item.get("g", 0)),
            "nick": str(item.get("nick", ""))[:32],
            "level": int(item.get("level", 0)),
        }


def save_ratings() -> None:
    """Атомарная запись: рейтинги переживают перезапуск сервиса."""
    try:
        folder = os.path.dirname(RATING_FILE)
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp = RATING_FILE + ".tmp"
        # В файл попадают только аккаунты (u_...): гость живёт одну сессию, и его
        # запись в файле была бы мусором, который копится годами.
        stored = {key: value for key, value in RATINGS.items() if key.startswith("u_")}
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"updated": int(time.time()), "players": stored}, fh, ensure_ascii=False)
        os.replace(tmp, RATING_FILE)
        global _RATINGS_FILE_MTIME
        try:
            _RATINGS_FILE_MTIME = os.path.getmtime(RATING_FILE)
        except OSError:
            pass
    except Exception as exc:
        log("ratings_save_failed", file=RATING_FILE, error=str(exc))


_LAST_SAVE_AT = 0.0


def save_ratings_throttled(min_seconds: float = 3.0) -> None:
    """Запись файла рейтингов не чаще раза в min_seconds.

    Новые аккаунты попадают в файл сразу при входе (иначе после перезапуска
    общий рейтинг схлопывался до одного игрока — тех, кто был онлайн).
    """
    global _LAST_SAVE_AT
    now_ts = time.time()
    if now_ts - _LAST_SAVE_AT < min_seconds:
        return
    _LAST_SAVE_AT = now_ts
    save_ratings()


def duration_factor(duration: float) -> float:
    """0 — бой был быстрым (≤3 мин), 1 — затяжным (≥15 мин), между — линейно."""
    if duration <= RATING_TIME_FAST_S:
        return 0.0
    if duration >= RATING_TIME_LONG_S:
        return 1.0
    return (duration - RATING_TIME_FAST_S) / (RATING_TIME_LONG_S - RATING_TIME_FAST_S)


def rating_delta(score: float, expected: float, duration: float = 0.0) -> int:
    """Очки за бой: победа +20…+30, поражение −15…−23.

    Внутри диапазона двигают два фактора: сила соперника (апсет ценится) и
    длительность боя — за долгую победу дают больше, за долгое поражение снимают
    меньше. Вес времени — RATING_TIME_WEIGHT (по умолчанию 0.4).
    """
    if score > 0.0 and score < 1.0:
        return 0
    time_factor = duration_factor(duration)
    strength_part = 1.0 - RATING_TIME_WEIGHT
    if score >= 1.0:
        # Победа: сильнее соперник (expected ниже) и дольше бой — больше очков.
        mix = strength_part * (1.0 - expected) + RATING_TIME_WEIGHT * time_factor
        return int(round(RATING_WIN_MIN + (RATING_WIN_MAX - RATING_WIN_MIN) * mix))
    # Поражение: штраф больше, если проиграл слабому (expected высокий) или быстро,
    # и меньше, если бой был долгим: время здесь инвертировано.
    mix = strength_part * expected + RATING_TIME_WEIGHT * (1.0 - time_factor)
    return -int(round(RATING_LOSS_MIN + (RATING_LOSS_MAX - RATING_LOSS_MIN) * mix))


def apply_rating_result(room: dict, winner_id: str, reason: str = "game_over") -> None:
    """Эло по итогу боя. Технические исходы (обрыв, античит) тоже учитываются:
    иначе игрок мог бы «сохранять» рейтинг, просто выдёргивая сеть."""
    p1, p2 = room.get("p1", ""), room.get("p2", "")
    if not p1 or not p2 or p1 == p2:
        return
    seed_rating(p1)
    seed_rating(p2)
    r1, r2 = rating_of(p1), rating_of(p2)
    expected1 = 1.0 / (1.0 + 10.0 ** ((r2 - r1) / 400.0))
    if winner_id == p1:
        score1 = 1.0
    elif winner_id == p2:
        score1 = 0.0
    else:
        score1 = 0.5
    duration = max(0.0, now() - float(room.get("started_at", room.get("created_at", now()))))
    delta1 = rating_delta(score1, expected1, duration)
    delta2 = rating_delta(1.0 - score1, 1.0 - expected1, duration)
    for pid, delta in ((p1, delta1), (p2, delta2)):
        entry = RATINGS[pid]
        entry["r"] = max(RATING_MIN, min(RATING_MAX, int(entry["r"]) + delta))
        entry["g"] = int(entry["g"]) + 1
        if winner_id == pid:
            entry["w"] = int(entry["w"]) + 1
        elif winner_id in (p1, p2):
            entry["l"] = int(entry["l"]) + 1
    publish_rating(p1)
    publish_rating(p2)
    log("rating_changed", room=room.get("id", ""), p1=p1, p1_rating=rating_of(p1),
        p1_delta=delta1, p2=p2, p2_rating=rating_of(p2), p2_delta=delta2,
        duration_s=round(duration, 1), winner=winner_id, reason=reason)


def publish_rating(uid: str) -> None:
    """Зеркалит рейтинг и счётчики игрока в общий рейтинг PostgreSQL.

    Раньше лидерборд жил в Firestore и обновлялся клиентом: экран показывал
    то, что клиент успел записать, а не то, что посчитал сервер. Теперь строка
    в player_leaderboard — единственный источник, и пишет её сам PvP-сервер.
    Ошибка базы не должна ронять бой, поэтому всё завёрнуто в try.
    """
    entry = RATINGS.get(uid)
    if not entry:
        return
    try:
        import chat_store as store
        if store._pg_dsn():
            store._init_db()
        store.leaderboard_upsert(
            uid,
            rating=int(entry.get("r", 0)),
            pvp_wins=int(entry.get("w", 0)),
            pvp_games=int(entry.get("g", 0)),
        )
    except Exception as exc:  # база недоступна — бой от этого не страдает
        log("leaderboard_publish_failed", uid=uid, error=str(exc))


def rating_window(wait: float) -> float:
    """Допустимый разрыв рейтинга: 120 сразу, +80 за каждую секунду ожидания."""
    return min(float(MATCH_MAX_WINDOW), float(MATCH_BASE_WINDOW) + MATCH_WINDOW_GROWTH * max(0.0, wait))


def _take_out(mode: str, player_id: str) -> None:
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


# ------------------------------- Генерация волн -------------------------------
# Правила одинаковые с клиентом (Systems/WaveGenerator.gd): каждая сессия
# получает свой набор волн по сиду комнаты, «Каменный голем» (BOSS_1) не
# появляется раньше 8-й волны, а после 25-й с шансом 30% выходят два босса.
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


def _spawn_delay(remaining: float, min_delay: float, rng: random.Random) -> float:
    if remaining < min_delay:
        return remaining
    return round(rng.uniform(min_delay, min(1.0, remaining)), 1)


def pick_wave_boss(wave_number: int, rng: random.Random) -> int:
    pool = [b for b in range(1, MAX_BOSS_ID + 1)
            if not (b == PETRIFY_BOSS_ID and wave_number < PETRIFY_MIN_WAVE)]
    return rng.choice(pool) if pool else -1


def pick_second_boss(rng: random.Random, first_boss: int) -> int:
    pool = [b for b in range(1, MAX_BOSS_ID + 1)
            if b != first_boss and b not in DOUBLE_BOSS_BANNED]
    return rng.choice(pool) if pool else -1


def generate_wave(wave_number: int, rng: random.Random) -> list:
    wave = []
    remaining = WAVE_DURATION
    min_delay = 0.1
    guard = 0
    while remaining > 0.0 and guard < 400:
        guard += 1
        enemy_id = rng.choice(ENEMY_POOL)
        delay = _spawn_delay(remaining, min_delay, rng)
        wave.append(["Enemy_%d" % (enemy_id + 1), delay])
        remaining -= delay
    boss = pick_wave_boss(wave_number, rng)
    if boss > 0:
        wave.append(["BOSS_%d" % boss, 2.0])
    if wave_number >= DOUBLE_BOSS_FROM_WAVE and rng.random() < DOUBLE_BOSS_CHANCE:
        second = pick_second_boss(rng, boss)
        if second > 0:
            wave.append(["BOSS_%d" % second, 3.0])
    return wave


def generate_waves(seed_key: str, count: int = WAVE_COUNT) -> list:
    """Набор волн для комнаты: у каждой сессии свой, у обоих игроков — одинаковый."""
    rng = random.Random()
    rng.seed(int.from_bytes(hashlib.sha256(("pvp_waves_v2:" + str(seed_key)).encode()).digest()[:8], "big"))
    return [generate_wave(i + 1, rng) for i in range(max(1, int(count)))]


async def send_json(ws, data) -> None:
    try:
        await ws.send(json.dumps(data, ensure_ascii=False))
        METRICS["messages_out"] += 1
    except Exception:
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
        except Exception:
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
    except Exception:
        pass
    try:
        return str(websocket.remote_address[0])
    except Exception:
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


def record_battle(room: dict, winner_id: str, reason: str) -> None:
    """Складывает итог битвы в агрегаты и дописывает строку в JSONL (баланс по данным)."""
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
    if not STATS_FILE:
        return
    try:
        os.makedirs(os.path.dirname(STATS_FILE), exist_ok=True)
        with open(STATS_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as exc:  # не роняем игру из-за статистики
        log("stats_write_failed", path=STATS_FILE, error=str(exc))


def battles_history(limit: int = 100) -> list:
    """История боёв: последние записи из JSONL-файла (переживает рестарты).

    Если файла нет или он пуст — отдаём то, что накопилось в памяти.
    """
    limit = max(1, min(int(limit), 1000))
    rows = []
    if STATS_FILE:
        try:
            with open(STATS_FILE, "r", encoding="utf-8", errors="replace") as fh:
                tail = fh.read().splitlines()[-limit:]
            for line in tail:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
        except FileNotFoundError:
            rows = []
        except Exception as exc:
            log("history_read_failed", path=STATS_FILE, error=str(exc))
            rows = []
    if not rows:
        rows = [dict(item) for item in BATTLE_AGG["recent"][-limit:]]
    return rows


def players_payload() -> list:
    """Кто сейчас на сервере: ищет матч, в бою или просто подключён."""
    items = []
    for player_id in list(CONNECTED_CLIENTS.keys()):
        meta = PLAYER_META.get(player_id, {})
        mode = PLAYER_QUEUE.get(player_id, "")
        room_id = ""
        for rid, room in ROOMS.items():
            if player_id in (room["p1"], room["p2"]):
                room_id = rid
                break
        stats = ROOMS.get(room_id, {}).get("stats", {}).get(player_id, {})
        if room_id:
            state = "battle"
        elif mode:
            state = "search"
        else:
            state = "idle"
        items.append({
            "id": player_id,
            "nick": str(meta.get("nick", "")),
            "auth": str(meta.get("auth", "guest")),
            "state": state,
            "mode": mode,
            "room": room_id,
            "wave": int(stats.get("max_wave", 0)),
            "hp": int(stats.get("hp", 0)),
            "towers": int(stats.get("towers_max", 0)),
            "strikes": int(meta.get("strikes", 0)),
            "rating": rating_of(player_id),
            "wait_s": round(wait_seconds(mode, player_id), 1) if mode else 0.0,
            "protocol": int(meta.get("protocol", 0)),
            "connected_s": round(now() - float(meta.get("connected_at", now())), 1),
            "ip": str(meta.get("ip", "")),
        })
    order = {"battle": 0, "search": 1, "idle": 2}
    items.sort(key=lambda item: (order.get(item["state"], 3), -item["connected_s"]))
    return items[:200]


def lobbies_payload() -> list:
    """Приватные лобби по коду: кто хост, кто гость и сколько лобби живёт."""
    out = []
    for code, lobby in list(LOBBIES.items()):
        host = str(lobby.get("host", ""))
        guest = str(lobby.get("guest", "") or "")
        out.append({
            "code": code,
            "host": host,
            "host_nick": str(PLAYER_META.get(host, {}).get("nick", "")),
            "host_online": host in CONNECTED_CLIENTS,
            "guest": guest,
            "guest_nick": str(PLAYER_META.get(guest, {}).get("nick", "")),
            "age_s": round(now() - float(lobby.get("created_at", now())), 1),
        })
    out.sort(key=lambda item: item["code"])
    return out


def rooms_payload() -> list:
    """Активные бои: режим, игроки, волна и остаток HP у каждого."""
    out = []
    for room_id, room in list(ROOMS.items()):
        players = []
        for pid in (room["p1"], room["p2"]):
            stats = room.get("stats", {}).get(pid, {})
            players.append({
                "id": pid,
                "nick": str(PLAYER_META.get(pid, {}).get("nick", "")),
                "online": pid in CONNECTED_CLIENTS,
                "wave": int(stats.get("max_wave", 0)),
                "hp": int(stats.get("hp", 0)),
                "spells": int(stats.get("spells", 0)),
                "rating": rating_of(pid),
            })
        out.append({
            "id": room_id,
            "mode": room["mode"],
            "started": bool(room.get("started", False)),
            "age_s": round(now() - float(room.get("started_at", now())), 1),
            "players": players,
        })
    return out


def logs_tail(lines: int = 120) -> str:
    """Последние строки своего журнала (PVP_LOG_FILE) — для панели и /logs."""
    if not LOG_FILE:
        return ("Журнал в файл выключен. Добавьте в Environment сайта "
                "PVP_LOG_FILE=/home/towerdefence/pvp_logs/server.log и перезапустите.")
    try:
        with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as fh:
            data = fh.readlines()
        return "".join(data[-max(1, min(lines, 2000)):])
    except FileNotFoundError:
        return f"Файла журнала ещё нет: {LOG_FILE}"
    except Exception as exc:
        return f"Не удалось прочитать {LOG_FILE}: {exc}"


def leaderboard_payload(limit: int = 10) -> list:
    """Топ игроков по рейтингу — для панели и проверки, что Эло считается."""
    reload_ratings_if_changed()
    items = []
    for player_id, entry in RATINGS.items():
        games = int(entry.get("g", 0))
        wins = int(entry.get("w", 0))
        meta = PLAYER_META.get(player_id, {})
        items.append({
            "id": player_id,
            "nick": str(meta.get("nick", "") or entry.get("nick", "")),
            "auth": str(meta.get("auth", "guest")),
            "online": player_id in CONNECTED_CLIENTS,
            "rating": int(entry.get("r", RATING_START)),
            "level": int(entry.get("level", 0)),
            "wins": wins,
            "losses": int(entry.get("l", 0)),
            "games": games,
            "winrate": round(100.0 * wins / games, 0) if games else 0.0,
        })
    items.sort(key=lambda item: (-item["rating"], -item["games"]))
    return items[:limit]


def stats_payload() -> dict:
    modes = {}
    for mode, agg in BATTLE_AGG["by_mode"].items():
        waves = agg["waves"]
        modes[mode] = {
            "battles": agg["count"],
            "waves_avg": round(statistics.fmean(waves), 1) if waves else 0.0,
            "waves_median": round(statistics.median(waves), 1) if waves else 0.0,
            "waves_p90": round(_percentile(waves, 0.9), 1),
            "waves_max": max(waves) if waves else 0,
            "duration_avg_s": round(statistics.fmean(agg["durations"]), 1) if agg["durations"] else 0.0,
            "hp_left_avg": round(statistics.fmean(agg["hp_left"]), 1) if agg["hp_left"] else 0.0,
            "spells_avg": round(statistics.fmean(agg["spells"]), 1) if agg["spells"] else 0.0,
            "towers_avg": round(statistics.fmean(agg["towers"]), 1) if agg["towers"] else 0.0,
            "wins_player0": agg["wins_p0"],
            "wins_player1": agg["wins_p1"],
            "draws": agg["draws"],
            "anticheat": agg["anticheat"],
            "guest_players": agg["guests"],
        }

    queues = {mode: len(queue) for mode, queue in QUEUES.items() if queue}
    players = players_payload()
    return {
        "ok": True,
        "uptime_s": round(uptime(), 1),
        "protocol_version": PROTOCOL_VERSION,
        "require_auth": REQUIRE_AUTH,
        "online": len(CONNECTED_CLIENTS),
        "searching": sum(1 for item in players if item["state"] == "search"),
        "in_battle": sum(1 for item in players if item["state"] == "battle"),
        "lobbies": len(LOBBIES),
        "rooms": len(ROOMS),
        "queues": queues,
        "players": players,
        "lobbies_detail": lobbies_payload(),
        "rooms_detail": rooms_payload(),
        "metrics": dict(METRICS),
        "battles_total": BATTLE_AGG["total"],
        "recent_battles": BATTLE_AGG["recent"][-30:],
        "leaderboard": leaderboard_payload(),
        "rated_players": len(RATINGS),
        "rating_config": {
            "start": RATING_START,
            "win": [RATING_WIN_MIN, RATING_WIN_MAX],
            "loss": [RATING_LOSS_MIN, RATING_LOSS_MAX],
            "time_fast_s": RATING_TIME_FAST_S,
            "time_long_s": RATING_TIME_LONG_S,
            "time_weight": RATING_TIME_WEIGHT,
            "level_step": RATING_LEVEL_STEP,
            "window": MATCH_BASE_WINDOW,
            "window_growth": MATCH_WINDOW_GROWTH,
            "max_window": MATCH_MAX_WINDOW,
            "force_after": MATCH_FORCE_AFTER,
        },
        "modes": modes,
        "restart_enabled": bool(STATS_TOKEN),
        "grace_seconds": GRACE_SECONDS,
        "stats_file": STATS_FILE,
        "log_file": LOG_FILE,
    }


# ------------------------------- Лобби и комнаты ------------------------------
def close_lobby(code: str, reason: str) -> None:
    LOBBIES.pop(code, None)
    log("lobby_closed", code=code, reason=reason)


async def notify_lobby_closed(code: str, reason: str, except_id: str = "") -> None:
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
PVP_ARENAS = (0, 1)
## Имена сцен для лога: ноль — историческая арена, единица — вторая.
PVP_ARENA_SCENES = {0: "map_battle_0.tscn", 1: "map_battle_1.tscn"}


def pick_arena(rng: random.Random | None = None) -> int:
    """Арена на матч. Выбирает сервер, чтобы обе стороны играли на одной карте
    и никто не мог подобрать удобную себе: клиент получает номер в match_found."""
    return (rng or random).choice(PVP_ARENAS)


def create_room(mode: str, p1: str, p2: str, host_id: str = "") -> str:
    room_id = str(uuid.uuid4())
    ROOMS[room_id] = {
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
    METRICS["matches_created"] += 1
    return room_id


async def announce_match(room_id: str) -> None:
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
    log("match_created", room=room_id, mode=mode, p1=p1, p2=p2,
        arena=PVP_ARENA_SCENES.get(int(room.get("arena", 0)), "map_battle_0.tscn"))


async def finish_room(room_id: str, winner_id: str, reason: str = "game_over") -> None:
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
    try:
        await asyncio.sleep(GRACE_SECONDS)
    except asyncio.CancelledError:
        return
    room = ROOMS.get(room_id)
    if not room or player_id not in room["disconnected"]:
        return
    survivor = room["p2"] if player_id == room["p1"] else room["p1"]
    await finish_room(room_id, survivor, "opponent_lost")


def start_grace(room_id: str, player_id: str) -> None:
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
    meta = meta_of(player_id)
    meta["strikes"] = int(meta.get("strikes", 0)) + 1
    METRICS["anticheat_warnings"] += 1
    log("anticheat_warning", player=player_id, room=room.get("id", ""), reason=reason,
        strikes=meta["strikes"])
    return meta["strikes"] >= AC_STRIKES


def sanitize_state(room: dict, player_id: str, data: dict) -> tuple:
    """Проверяет состояние боя. Возвращает (ok, reason, clean_payload)."""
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
        except Exception:
            pass


# ---------------------------------- Обработчики -------------------------------
async def handle_hello(ws, session_id: str, data: dict) -> str:
    """Возвращает идентификатор игрока (uid или гость). Пустая строка — отказ."""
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
            except Exception:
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
    })
    log("hello_ok", player=player_id, auth=auth_kind, client_v=claimed_version)
    return player_id


async def try_pair(mode: str) -> bool:
    """Снимает пару с очереди и создаёт комнату. True — бой создан."""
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


async def matchmaker() -> None:
    """Фоновый подбор пар: окно рейтинга растёт со временем, поэтому очередь
    надо пересматривать регулярно, а не только когда пришёл новый игрок.
    Иначе «слабый» и «сильный» просто висели бы до конца поиска."""
    while True:
        await asyncio.sleep(MATCH_TICK)
        try:
            for mode in list(QUEUES.keys()):
                if is_duel_mode(mode):
                    continue
                while await try_pair(mode):
                    pass
        except asyncio.CancelledError:
            return
        except Exception as exc:  # цикл не должен умирать из-за одной ошибки
            log("matchmaker_error", error=str(exc))


async def handle_find_match(ws, player_id: str, data: dict) -> None:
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


async def handle_ready(player_id: str, data: dict) -> None:
    room_id = str(data.get("room_id", ""))
    room = ROOMS.get(room_id)
    if not room:
        await send_to(player_id, {"type": "rejoin_failed", "room_id": room_id, "reason": "no_room"})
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


async def handle_leave_room(player_id: str, data: dict) -> None:
    room_id = str(data.get("room_id", ""))
    room = ROOMS.get(room_id)
    if not room or player_id not in (room["p1"], room["p2"]):
        return
    opponent_id = room["p2"] if player_id == room["p1"] else room["p1"]
    await finish_room(room_id, opponent_id, "left_room")


async def handle_rejoin(ws, session_id: str, route_id: str, data: dict) -> str:
    """Возвращает player_id, под которым сокет продолжает бой (или пустую строку)."""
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
        except Exception:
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
    log("rejoined", player=old_id, room=room_id)
    return old_id


# ----------------------------------- Соединение --------------------------------
async def handler(websocket, *_args):
    # Тело POST-запроса без Upgrade дочитываем здесь: у websockets 14+ это
    # соединение уже принято, а bytes сверх заголовков лежат в его буфере.
    # Без дочитывания гость прокси считает ответ «оборванным» → 502.
    body_reader = getattr(websocket, "body_reader", None)
    if body_reader is not None and not body_reader.done:
        try:
            await asyncio.wait_for(_drain_body(body_reader), timeout=10.0)
        except Exception:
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
            except Exception:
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
        if not room["started"]:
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


# ------------------------------ HTTP: health/stats ----------------------------
## Иконка вкладки админки: щит с башней. Отдаётся как SVG — без внешних файлов
## и без токена: браузер запрашивает favicon сам, до ввода ?token=...
# Иконка вкладки = настоящая иконка игры (Assets/Icons/app_icon.png, 192px PNG).
# Отдаём как PNG: /favicon.png + /favicon.ico (браузеры просят оба).
FAVICON_PNG_B64 = (
    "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"
    "og2ajpGI0bJlPcqqBrIXp/FDIYZH5xkbG+dVr7uNf/3C16mJJ2lsixA1dSaGJtENEz1ikinkqrsz1sbRogZOoUIpZ6Emw5Sz"
    "RQipKLqC7kskPumJWZ65/0la2+pZtboHt+IyNTHP+cGLrO/uxvUE5WIZu1jh8uAQltuGNy4ojBaINaRwQ5ILvseatloi60NM"
    "F8qs69jM/NgEMxMLpAee4/CJU6Rqa6mUPVrjzdQmGslNZRgfnsMUKlNKmtONWcyijy5NVEcBx0VRJFIGRA2NS0GB+UMT3LKq"
    "jsnheaQETVXwXJWerh3UROIcHj7Kse9cZOPWGF0bW8lemqBUcUnURIgaSo1XJgEsUDWaHkAul/Ni4folut6/pFJOGUep+X71"
    "9/sGgAgCrWhXVlZ8ykrFDnio/0rP/8ZqEZyvKdTFo1ooHI0Ek4WyCCwFvWIRlSnWRCUpJYoQPpqUaIpEVUBRQJMC01A5ODHB"
    "4cfnKVku6zd28uDhS0ycusCtW5sJWgVnjowwfTpLzEyhmSFiqwxW7Wkn1RRm6swizzxwlFlPQTQ3ErTVMnlpgoa2JO/6tTtJ"
    "pcKcPDPEkweHGB6brpZNSwVNgWQsxsaOLkSrh2XbVIKAwDQwYmFylxdxKgFuKsVY0eLBx57nV+++i9f/0m0UsouUrTxWuYTv"
    "BqAIfEUQSsbQpCC1rgOp+Fw6dh6HAE/4OLrE9z00X2FTQzeDw6fo3rGaV79yLwu5IlPpAscPnebssQs0tnagJ6Ioikp9Ksr8"
    "4Dl8TSWcMSg4BSL2/0/ce0fZeVZn37+nP6eX6X1GGvVeLMlykXsFYwMCQm8hEFoIIcmbkChKg0AKxAQCJCT0gDDgLnfLlq1i"
    "9a7R9F7OnN6een9/nJFtknz53i8xYa+lNWvOzDqPZmbve5f72telsYoO7r/wBMlknB/NvUhrTzt6fYyu5d2su+EKtNkCfacG"
    "KHoe/UOjlDyZo4Mj6KisXdWNEY6g6CZFV3BSmsCSLcLyDONyBkM3ELJCXA8ya8qcyUzT0BmlT9NomFDxZYFwfDRNoepbdMZb"
    "sZpthnJDLGmNE6zCXNGnWLGJREIiHFAjskoSlz5eNT5vaGjw/VjLLzTGrqfYAV3+hbLov2P/7QC4TFIkPNS4FHyZbHLlypWq"
    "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"
)

FAVICON_PNG = base64.b64decode(FAVICON_PNG_B64)


# --------------------------- Админ-панель (HTML) ------------------------------
## Одна страница, без внешних ресурсов: сама опрашивает /stats и /logs каждые 2 с.
ADMIN_HTML = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tower Defense — PvP сервер</title>
<link rel="icon" href="/favicon.png" type="image/png">
<link rel="apple-touch-icon" href="/favicon.png">
<style>
*{box-sizing:border-box}
body{margin:0;font:14px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;background:#0b1120;color:#e6edf7}
header{display:flex;flex-wrap:wrap;gap:14px;align-items:center;justify-content:space-between;
 padding:14px 20px;background:linear-gradient(90deg,#131c2f,#0e1524);border-bottom:1px solid #26324a}
h1{font-size:17px;margin:0;letter-spacing:.4px}
h1 span{color:#ffd24a}
.dot{width:9px;height:9px;border-radius:50%;display:inline-block;margin-right:7px;background:#2bd46a;
 box-shadow:0 0 8px #2bd46a}
.dot.bad{background:#ff5252;box-shadow:0 0 8px #ff5252}
.meta{color:#9fb0c9;font-size:12.5px}
main{padding:16px 20px 40px;max-width:1400px;margin:0 auto}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:18px}
.tile{background:#121a2b;border:1px solid #23304a;border-radius:12px;padding:12px 14px}
.tile b{display:block;font-size:26px;color:#ffd97d;line-height:1.1}
.tile i{font-style:normal;color:#93a6c2;font-size:12px;text-transform:uppercase;letter-spacing:.6px}
section{margin-bottom:20px}
h2{font-size:13.5px;text-transform:uppercase;letter-spacing:.9px;color:#8fa4c4;margin:0 0 8px}
table{width:100%;border-collapse:collapse;background:#111a2a;border:1px solid #22304a;border-radius:12px;overflow:hidden}
th,td{padding:8px 11px;text-align:left;border-bottom:1px solid #1b2537;font-size:13px;white-space:nowrap}
th{background:#16213400;color:#8ea3c2;font-weight:600;font-size:11.5px;text-transform:uppercase;letter-spacing:.5px}
tr:last-child td{border-bottom:none}
tr:hover td{background:#16203a}
.tag{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11.5px;border:1px solid}
.tag.search{color:#ffd97d;border-color:#5a4a1e;background:#2a2313}
.tag.battle{color:#7ef0a8;border-color:#1f5233;background:#102a1d}
.tag.idle{color:#9fb0c9;border-color:#2b3750;background:#161f31}
.tag.classic{color:#7ef0a8;border-color:#1f5233;background:#102a1d}
.tag.mirror{color:#8ecbff;border-color:#24405e;background:#122436}
.tag.modifiers{color:#d9adff;border-color:#452a63;background:#251639}
.tag.duel{color:#ffcf7a;border-color:#5a4a1e;background:#2a2313}
.tag.guest{color:#9fb0c9;border-color:#2b3750;background:#161f31}
.tag.fb{color:#8ecbff;border-color:#24405e;background:#122436}
.empty{color:#7f90a9;padding:10px 2px;font-size:13px}
.warn{background:#2a1a12;border:1px solid #7a4a1e;color:#ffcf9a;border-radius:12px;
 padding:10px 14px;margin-bottom:16px;font-size:13px}
pre{margin:0;background:#0e1626;border:1px solid #22304a;border-radius:12px;padding:12px;
 max-height:320px;overflow:auto;font-size:12px;line-height:1.5;color:#c8d6ea}
button{background:#1d2942;color:#dbe6f5;border:1px solid #2c3b58;border-radius:9px;
 padding:6px 12px;font-size:12.5px;cursor:pointer}
button:hover{background:#26344f}
footer{color:#6f819c;font-size:12px;padding:0 20px 24px;max-width:1400px;margin:0 auto}
code{background:#16203a;padding:1px 6px;border-radius:6px;font-size:12px}
</style></head>
<body>
<header>
 <div style="display:flex;align-items:center;gap:10px">
  <span class="dot" id="dot"></span>
  <h1>Tower Defense <span>PvP</span> — админ-панель</h1>
 </div>
 <div class="meta">протокол <b id="proto">__VERSION__</b> · вход: <b id="auth">—</b> ·
  обновлено <b id="stamp">—</b></div>
 <div style="display:flex;gap:8px">
  <button id="restart">Перезапустить</button>
  <button id="pause">Пауза</button>
 </div>
</header>
<main>
 <div class="warn" id="warn" style="display:none">
  Панель открыта всем, у кого есть адрес. Задайте в Environment сайта
  <code>PVP_STATS_TOKEN=любая_строка</code> и перезапустите — тогда панель, <code>/stats</code>,
  <code>/logs</code> и <code>/battles</code> будут открываться только по <code>?token=…</code>.
 </div>
 <div class="tiles">
  <div class="tile"><i>онлайн</i><b id="t-online">0</b></div>
  <div class="tile"><i>в поиске</i><b id="t-search">0</b></div>
  <div class="tile"><i>в бою</i><b id="t-battle">0</b></div>
  <div class="tile"><i>боёв всего</i><b id="t-battles">0</b></div>
  <div class="tile"><i>аптайм</i><b id="t-uptime">—</b></div>
  <div class="tile"><i>отклонено</i><b id="t-rejected">0</b></div>
 </div>

 <section><h2>Рейтинг игроков</h2>
  <table><thead><tr><th>#</th><th>ник</th><th>вход</th><th>рейтинг</th><th>боёв</th><th>побед</th><th>поражений</th><th>winrate</th></tr></thead>
  <tbody id="b-rating"></tbody></table></section>

 <section><h2>Кто ищет матч (<span id="c-search">0</span>)</h2>
  <table><thead><tr><th>ник</th><th>вход</th><th>режим</th><th>рейтинг</th><th>ждёт, с</th><th>протокол</th><th>id</th></tr></thead>
  <tbody id="b-search"></tbody></table></section>

 <section><h2>Идут бои (<span id="c-rooms">0</span>)</h2>
  <table><thead><tr><th>режим боя</th><th>игрок 1</th><th>волна</th><th>HP</th><th>игрок 2</th><th>волна</th><th>HP</th><th>длится, с</th></tr></thead>
  <tbody id="b-rooms"></tbody></table></section>

 <section><h2>Приватные лобби (<span id="c-lobbies">0</span>)</h2>
  <table><thead><tr><th>код</th><th>хост</th><th>гость</th><th>живёт, с</th></tr></thead>
  <tbody id="b-lobbies"></tbody></table></section>

 <section><h2>Все подключения</h2>
  <table><thead><tr><th>ник</th><th>состояние</th><th>режим / комната</th><th>волна</th><th>нарушений</th><th>подключён, с</th><th>ip</th></tr></thead>
  <tbody id="b-players"></tbody></table></section>

 <section><h2>Режимы боёв</h2>
  <table><thead><tr><th>режим</th><th>боёв</th><th>в очереди</th><th>волн ср.</th><th>медиана</th>
   <th>p90</th><th>макс.</th><th>длит. ср., с</th><th>HP ср.</th><th>побед 1 / 2</th>
   <th>ничьи</th><th>античит</th><th>гостей</th></tr></thead>
  <tbody id="b-modes"></tbody></table></section>

 <section><h2>История боёв (<span id="c-history">0</span>)
  <button id="more" style="float:right">Показать 200</button></h2>
  <table><thead><tr><th>время</th><th>режим</th><th>игрок 1</th><th>волны</th><th>HP</th>
   <th>игрок 2</th><th>волны</th><th>HP</th><th>длит., с</th><th>победил</th><th>причина</th></tr></thead>
  <tbody id="b-recent"></tbody></table></section>

 <section><h2>Журнал сервера (последние 60 строк)</h2><pre id="log">—</pre></section>
</main>
<footer>Страница сама обновляется каждые 2 секунды · JSON: <code>/stats</code> ·
 журнал: <code>/logs?lines=200</code> · история: <code>/battles?limit=200</code> ·
 перезапуск: <code>POST /restart</code> · проверка живости: <code>/healthz</code></footer>
<script>
const TOKEN = new URLSearchParams(location.search).get('token') || '';
const q = TOKEN ? ('?token=' + encodeURIComponent(TOKEN)) : '';
let paused = false;
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s === undefined || s === null ? '' : s)
  .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
const row = (cells) => '<tr>' + cells.map(c => '<td>' + c + '</td>').join('') + '</tr>';
const empty = (n, text) => '<tr><td colspan="' + n + '" class="empty">' + text + '</td></tr>';
function fmtUptime(s){ s = Math.round(s||0); const d = Math.floor(s/86400), h = Math.floor(s%86400/3600),
  m = Math.floor(s%3600/60); return (d? d+'д ':'') + (h||d? h+'ч ':'') + m + 'м'; }
function authTag(a){ return a === 'firebase'
  ? '<span class="tag fb">аккаунт</span>' : '<span class="tag guest">гость</span>'; }
const MODE_NAMES = {classic:'Классика', mirror:'Зеркало', modifiers:'Модификаторы', duel:'Дуэль'};
function modeKey(m){
  const raw = String(m || '').toLowerCase();
  if (raw.indexOf('duel') === 0) return 'duel';
  return MODE_NAMES[raw] ? raw : 'classic';
}
function modeName(m){
  const raw = String(m || '');
  if (raw.toLowerCase().indexOf('duel') === 0) {
    const code = raw.split(':')[1];
    return 'Дуэль' + (code ? ' ' + code : '');
  }
  return MODE_NAMES[modeKey(raw)] || (raw || '—');
}
function modeTag(m){ return '<span class="tag ' + modeKey(m) + '">' + esc(modeName(m)) + '</span>'; }
function ratingCell(r){ return r === undefined || r === null ? '—' : '<b>' + Math.round(r) + '</b>'; }
function ratingHint(r){ return r === undefined || r === null ? '' : ' <span style="color:#6f819c">' + Math.round(r) + '</span>'; }
function playerCell(p, index){
  if (!p) return '—';
  const name = p.nick ? esc(p.nick) : 'игрок ' + ((p.index === undefined ? index : p.index) + 1);
  return name + ' ' + authTag(p.auth);
}
function renderModes(d){
  const modes = d.modes || {};
  const qmap = d.queues || {};
  const keys = Object.keys(modes).sort();
  $('b-modes').innerHTML = keys.length ? keys.map(m => {
    const s = modes[m] || {};
    return row([
      modeTag(m), s.battles || 0, qmap[m] || 0,
      s.waves_avg || 0, s.waves_median || 0, s.waves_p90 || 0, s.waves_max || 0,
      s.duration_avg_s || 0, s.hp_left_avg || 0,
      (s.wins_player0 || 0) + ' / ' + (s.wins_player1 || 0), s.draws || 0,
      s.anticheat ? '<span style="color:#ff8a8a">' + s.anticheat + '</span>' : '0',
      s.guest_players || 0
    ]);
  }).join('') : empty(13, 'Боёв пока не было — таблица заполнится после первого матча');
}
function renderHistory(list){
  const rows = (list || []).slice().reverse();
  $('c-history').textContent = rows.length;
  $('b-recent').innerHTML = rows.length ? rows.map(b => {
    const a = (b.players || [])[0] || {}, c = (b.players || [])[1] || {};
    const winner = b.winner_index === 0 ? playerCell(a, 0)
      : b.winner_index === 1 ? playerCell(c, 1) : 'ничья';
    return row([
      b.ts ? new Date(b.ts * 1000).toLocaleString() : '—',
      modeTag(b.mode),
      playerCell(a, 0), a.max_wave === undefined ? '—' : a.max_wave, a.hp === undefined ? '—' : a.hp,
      playerCell(c, 1), c.max_wave === undefined ? '—' : c.max_wave, c.hp === undefined ? '—' : c.hp,
      Math.round(b.duration || 0), winner,
      '<span class="tag ' + (b.reason === 'anticheat' ? 'search' : 'idle') + '">' + esc(b.reason) + '</span>'
    ]);
  }).join('') : empty(11, 'Боёв пока не было');
}

async function tick(){
  if (paused) return;
  try {
    const res = await fetch('/stats' + q, {cache:'no-store'});
    const d = await res.json();
    $('dot').className = 'dot';
    $('t-online').textContent = d.online;
    $('t-search').textContent = d.searching;
    $('t-battle').textContent = d.in_battle;
    $('t-battles').textContent = d.battles_total;
    $('t-uptime').textContent = fmtUptime(d.uptime_s);
    $('t-rejected').textContent = (d.metrics && d.metrics.connections_rejected) || 0;
    $('warn').style.display = d.restart_enabled ? 'none' : 'block';
    $('proto').textContent = d.protocol_version;
    $('auth').textContent = d.require_auth ? 'только с аккаунтом' : 'гости разрешены';
    $('stamp').textContent = new Date().toLocaleTimeString();

    const search = (d.players||[]).filter(p => p.state === 'search');
    $('c-search').textContent = search.length;
    $('b-search').innerHTML = search.length ? search.map(p => row([
      esc(p.nick || '—'), authTag(p.auth), modeTag(p.mode), ratingCell(p.rating),
      Math.round(p.wait_s || 0), p.protocol, '<span style="color:#6f819c">' + esc(p.id) + '</span>'
    ])).join('') : empty(7, 'Сейчас никто не ищет матч');

    const board = d.leaderboard || [];
    $('b-rating').innerHTML = board.length ? board.map((p, i) => row([
      i + 1, esc(p.nick || '—') + (p.online ? '' : ' <span style="color:#6f819c">(офлайн)</span>'),
      authTag(p.auth), ratingCell(p.rating), p.games, p.wins, p.losses,
      Math.round(p.winrate) + '%'
    ])).join('') : empty(8, 'Боёв ещё не было — рейтинги пусты');

    const rooms = d.rooms_detail || [];
    $('c-rooms').textContent = rooms.length;
    $('b-rooms').innerHTML = rooms.length ? rooms.map(r => {
      const a = r.players[0] || {}, b = r.players[1] || {};
      return row([
        modeTag(r.mode),
        esc(a.nick || a.id) + ratingHint(a.rating), a.wave, a.hp,
        esc(b.nick || b.id) + ratingHint(b.rating), b.wave, b.hp, Math.round(r.age_s)
      ]);
    }).join('') : empty(8, 'Активных боёв нет');

    const lobbies = d.lobbies_detail || [];
    $('c-lobbies').textContent = lobbies.length;
    $('b-lobbies').innerHTML = lobbies.length ? lobbies.map(l => row([
      '<b>' + esc(l.code) + '</b>', esc(l.host_nick || l.host) + (l.host_online ? '' : ' (ушёл)'),
      l.guest ? esc(l.guest_nick || l.guest) : '<span style="color:#8fa4c4">ждёт гостя</span>',
      Math.round(l.age_s)
    ])).join('') : empty(4, 'Открытых лобби нет');

    const players = d.players || [];
    $('b-players').innerHTML = players.length ? players.map(p => row([
      esc(p.nick || '—'), '<span class="tag ' + p.state + '">' +
        (p.state === 'battle' ? 'в бою' : p.state === 'search' ? 'в поиске' : 'просто онлайн') + '</span>',
      p.mode ? modeTag(p.mode) : (p.room ? '<span style="color:#6f819c">' + esc(String(p.room).slice(0, 8)) + '</span>' : '—'),
      p.wave || '—',
      p.strikes ? '<span style="color:#ff8a8a">' + p.strikes + '</span>' : '0',
      Math.round(p.connected_s), '<span style="color:#6f819c">' + esc(p.ip) + '</span>'
    ])).join('') : empty(7, 'Никого нет на сервере');

    renderModes(d);
    renderHistory(d.recent_battles || []);

    const logs = await fetch('/logs?lines=60' + (TOKEN ? '&token=' + encodeURIComponent(TOKEN) : ''), {cache:'no-store'});
    $('log').textContent = await logs.text();
  } catch (e) {
    $('dot').className = 'dot bad';
    $('stamp').textContent = 'нет связи с сервером';
  }
}
$('pause').onclick = () => { paused = !paused; $('pause').textContent = paused ? 'Продолжить' : 'Пауза'; if(!paused) tick(); };
$('more').onclick = async () => {
  try {
    const res = await fetch('/battles?limit=200' + (TOKEN ? '&token=' + encodeURIComponent(TOKEN) : ''), {cache:'no-store'});
    if (!res.ok) { $('stamp').textContent = 'история недоступна'; return; }
    paused = true; $('pause').textContent = 'Продолжить';
    renderHistory(await res.json());
  } catch (e) { $('stamp').textContent = 'нет связи с сервером'; }
};
$('restart').onclick = async () => {
  if (!confirm('Перезапустить PvP-сервер? Активные бои оборвутся.')) return;
  try {
    const res = await fetch('/restart' + q, {method:'POST', cache:'no-store'});
    if (res.ok) { $('stamp').textContent = 'перезапуск…'; $('dot').className = 'dot bad'; }
    else { $('stamp').textContent = 'перезапуск запрещён: задайте PVP_STATS_TOKEN'; }
  } catch (e) { $('stamp').textContent = 'нет связи с сервером'; }
};
tick(); setInterval(tick, 2000);
</script>
</body></html>
"""


def reason_phrase(status: int) -> str:
    try:
        return http.HTTPStatus(status).phrase
    except Exception:
        return "OK"


## Сколько байт тела готовы прочитать для /api/* (прогресс приходит одним JSON).
MAX_API_BODY = int(os.environ.get("PVP_MAX_API_BODY", "6000000"))


class BodyReader:
    """Читает тело HTTP-запроса ровно по Content-Length.

    Зачем: bytes, прочитанные из сокета сверх заголовков, нельзя «вернуть»
    в поток. Раньше on_request отдавал только Request, а лишние байты тела
    терялись — POST с телом обрывался, и прокси alwaysdata возвращал
    502 Bad Gateway на КАЖДЫЙ /api/-запрос с телом (промокоды, кланы, чат).
    """

    def __init__(self, tail: bytes = b"", length: int = 0) -> None:
        self._tail = bytes(tail or b"")
        self.length = max(0, int(length))
        self._read = 0

    @property
    def done(self) -> bool:
        return self._read >= self.length

    def read(self, n: int) -> bytes:
        """Вернуть до n байт тела (синхронно из буфера, если он уже есть)."""
        if self.done:
            return b""
        want = min(n, self.length - self._read)
        chunk = self._tail[:want]
        self._tail = self._tail[len(chunk):]
        self._read += len(chunk)
        return chunk


async def _drain_body(body_reader) -> None:
    """Дочитывает тело запроса до конца (чтобы прокси не увидел обрыв)."""
    if body_reader is None:
        return
    while not body_reader.done:
        chunk = body_reader.read(65536)
        if not chunk:
            break
        await asyncio.sleep(0)


def _query_dict(path: str) -> dict:
    """Query-строка → словарь (значения раскодированы, повтор — первое значение)."""
    out: dict = {}
    raw = path.split("?", 1)[1] if "?" in path else ""
    for part in raw.split("&"):
        if not part:
            continue
        key, _, value = part.partition("=")
        key, value = unquote_plus(key), unquote_plus(value)
        if key and key not in out:
            out[key] = value
    return out


def _request_json(body: bytes) -> dict:
    if not body:
        return {}
    try:
        parsed = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


## Префиксы, которые обслуживает шлюз /api/* (см. http_gateway.py).
API_PREFIXES = ("/api/",)


async def _handle_api_request(body_reader, request) -> "Response":
    """POST /api/... из самого PvP-сервера (без отдельного http_gateway).

    Порядок проверок повторяет шлюз: есть ли токен → валиден ли он (Firebase
    accounts:lookup) → есть ли маршрут. Тело читается до конца, чтобы браузер
    и прокси не получили оборванное соединение.
    """
    try:
        length = int(str(request.headers.get("Content-Length", "0") or "0"))
    except (TypeError, ValueError):
        length = 0
    if length > MAX_API_BODY:
        return http_response(None, 413, json.dumps({"ok": False, "error": "body_too_large"}),
                             "application/json; charset=utf-8")
    body = b""
    if length and body_reader is not None:
        body = body_reader.read(length)
        while body_reader is not None and not body_reader.done:
            body += body_reader.read(length - len(body))
    payload = _request_json(body)

    auth_hdr = str(request.headers.get("Authorization", "") or "").strip()
    query = _query_dict(str(getattr(request, "path", "") or ""))
    token = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else query.get("token", "")
    if not token:
        return http_response(None, 401, json.dumps({"ok": False, "error": "missing_token"}),
                             "application/json; charset=utf-8")
    auth = await verify_firebase_token(token)
    uid = str(auth.get("uid", "") or "").strip()
    if not uid:
        return http_response(None, 401,
                             json.dumps({"ok": False, "error": str(auth.get("error", "unauthorized"))}),
                             "application/json; charset=utf-8")

    params: dict = {}
    for source in (query, payload):
        for key, value in source.items():
            if value is not None and key not in params:
                params[key] = value
    route = str(getattr(request, "path", "") or "").split("?", 1)[0].rstrip("/") or "/"
    # Шлюз (http_gateway.py) умеет больше: прогресс, друзья, подарки, дуэли,
    # ежедневные награды. Если он лежит рядом (alwaysdata, локальный запуск),
    # отдаём запрос ему — один источник правды для всех /api-маршрутов.
    try:
        import importlib
        _srv_dir = os.path.dirname(os.path.abspath(__file__))
        if _srv_dir not in sys.path:
            sys.path.insert(0, _srv_dir)
        gateway = importlib.import_module("http_gateway")
        import chat_store as _store
        status, data = await gateway.dispatch_post(route, {"authorization": "Bearer " + token},
                                                   body or b"{}", verify_firebase_token, _store)
        if not (status == 404 and str(data.get("error")) == "not_found"):
            return http_response(None, status, json.dumps(data, ensure_ascii=False),
                                 "application/json; charset=utf-8")
    except ModuleNotFoundError:
        pass
    except Exception as exc:  # шлюз может быть несовместим — не роняем сервер
        log("gateway_fallback", route=route, error=str(exc))
    try:
        status, data = await _api_dispatch(route, uid, params)
    except Exception as exc:  # сервер не должен падать из-за одного запроса
        log("api_error", route=route, error=str(exc))
        status, data = 500, {"ok": False, "error": "server_error"}
    return http_response(None, status, json.dumps(data, ensure_ascii=False),
                         "application/json; charset=utf-8")


async def _api_dispatch(route: str, uid: str, params: dict):
    """Маршруты API, которые имеет смысл держать в PvP-сервере.

    Полный набор (прогресс, друзья, подарки, дуэли, кланы, ежедневные) живёт
    в http_gateway.py; здесь — то, что нужно игре всегда, в том числе когда
    шлюз не поднят: профиль, сессии и чат.
    """
    _srv_dir = os.path.dirname(os.path.abspath(__file__))
    if _srv_dir not in sys.path:
        sys.path.insert(0, _srv_dir)
    import chat_store

    def arg(key, default=""):
        value = params.get(key, default)
        return default if value is None else value

    def as_int(key, default=0):
        try:
            return int(str(arg(key, default)).strip())
        except (TypeError, ValueError):
            return default

    if route == "/api/session/login":
        chat_store.profile_touch(uid, str(arg("nick", "")), (arg("avatar_id", "") or None),
                                 str(arg("frame_id", "")), str(arg("friend_code", "")))
        state = chat_store.session_login(uid, str(arg("device_id", "")),
                                        str(arg("device_name", "")), str(arg("platform", "")))
        return 200, {"ok": True, "data": state, "active": state.get("active", True)}
    if route == "/api/session/touch":
        chat_store.profile_touch(uid, str(arg("nick", "")), (arg("avatar_id", "") or None),
                                 str(arg("frame_id", "")), str(arg("friend_code", "")))
        state = chat_store.session_touch(uid, str(arg("device_id", "")),
                                         str(arg("device_name", "")), str(arg("platform", "")))
        return 200, {"ok": True, "data": state}
    if route == "/api/session/end":
        chat_store.session_end(uid)
        return 200, {"ok": True}
    if route == "/api/session/state":
        return 200, {"ok": True, "data": chat_store.session_state(uid)}
    if route == "/api/profile/save":
        chat_store.profile_touch(uid, str(arg("nick", "") or arg("nickname", "")),
                                 (arg("avatar_id", "") or None),
                                 str(arg("frame_id", "") or arg("cosmetic_frame", "")),
                                 str(arg("friend_code", "")))
        return 200, {"ok": True, "data": chat_store.profile_get(uid)}
    if route == "/api/profile/get":
        if str(arg("code", "")).strip():
            return 200, {"ok": True, "data": chat_store.profile_find_by_code(str(arg("code")))}
        uids_raw = str(arg("uids", "")).strip()
        if uids_raw:
            items = chat_store.profile_batch([u for u in uids_raw.split(",") if u.strip()])
            return 200, {"ok": True, "items": items}
        target = str(arg("uid", "")).strip() or uid
        return 200, {"ok": True, "data": chat_store.profile_get(target)}
    if route == "/api/chat/conversations":
        return 200, {"ok": True, "items": chat_store.get_conversations(uid, as_int("limit", 20))}
    if route == "/api/chat/messages":
        return 200, {"ok": True, "items": chat_store.get_messages(uid, str(arg("peer_uid")), as_int("limit", 50))}
    if route == "/api/chat/send":
        msg = chat_store.send_message(uid, str(arg("to_uid")), str(arg("text")), str(arg("from_nick")))
        return 200, {"ok": True, "message": msg}
    if route == "/api/chat/read":
        return 200, {"ok": True, "updated": chat_store.mark_read(uid, str(arg("peer_uid")))}
    if route.startswith("/api/referral/"):
        if route == "/api/referral/status":
            return 200, {"ok": True, "data": chat_store.referral_status(uid)}
        if route == "/api/referral/bind":
            inviter = str(arg("inviter_uid"))
            ok, reason, _extra = chat_store.referral_bind(uid, inviter, str(arg("invitee_nick", "Player")))
            if not ok:
                return 400, {"ok": False, "error": reason}
            reward: dict = {}
            if chat_store.referral_register_bind(uid, inviter):
                reward = chat_store.referral_bind_reward()
            return 200, {"ok": True, "reward": reward, "first_time": bool(reward)}
        if route == "/api/referral/sync":
            chat_store.referral_sync(uid, str(arg("nick", "Player")), as_int("campaign_3stars", 0),
                                     as_int("glory_level", 1), as_int("pvp_wins", 0))
            return 200, {"ok": True}
        if route == "/api/referral/claim":
            ok, reason = chat_store.referral_claim(uid, str(arg("invitee_uid")),
                                                   str(arg("milestone_id")))
            return (200, {"ok": True}) if ok else (400, {"ok": False, "error": reason})
    if route == "/api/promo/redeem":
        ok, reason, reward = chat_store.redeem_promo_code(uid, str(arg("code", "")).strip().upper())
        return (200, {"ok": True, "reward": reward}) if ok else (400, {"ok": False, "error": reason})
    if route.startswith("/api/clan/"):
        # Кланы обслуживает общий модуль (он же использует http_gateway).
        return _api_dispatch_clans(route, uid, params, chat_store, arg, as_int)
    return 404, {"ok": False, "error": "not_found"}


def _api_dispatch_clans(route: str, uid: str, params: dict, chat_store, arg, as_int):
    """Клановые действия: тонкая обёртка над chat_store (как в http_gateway)."""
    def text(key, limit):
        value = str(arg(key, ""))
        if len(value) > limit:
            raise ValueError("invalid_input")
        return value

    def cid_arg():
        cid = params.get("clan_id")
        try:
            cid = int(str(cid).strip())
        except (TypeError, ValueError):
            raise ValueError("invalid_input")
        if not 0 < cid < 2 ** 63:
            raise ValueError("invalid_input")
        return cid

    def target_arg(key="target_uid"):
        value = str(arg(key, "")).strip()
        if not value or len(value) > 128:
            raise ValueError("invalid_input")
        return value

    try:
        if route == "/api/clan/my":
            return 200, {"ok": True, "data": chat_store.clan_my(uid)}
        if route == "/api/clan/search":
            items = chat_store.clan_search(text("q", 64), text("type", 16), text("region", 16),
                                           as_int("max_trophies", -1))
            return 200, {"ok": True, "items": items}
        if route == "/api/clan/create":
            chat_store.profile_touch(uid, text("nick", 32), (arg("avatar_id", "") or None),
                                     str(arg("frame_id", "")), str(arg("friend_code", "")))
            ok, reason = chat_store.clan_create(
                uid, text("nick", 32), text("name", 32),
                description=text("description", 200), emblem=text("emblem", 32),
                clan_type=text("type", 16) or "open",
                required_trophies=as_int("required_trophies", 0), region=text("region", 16),
            )
            return (200 if ok else 400), {"ok": ok, "error": reason}
        if route == "/api/clan/join":
            ok, reason = chat_store.clan_join(uid, text("nick", 32), cid_arg())
        elif route == "/api/clan/leave":
            ok, reason = chat_store.clan_leave(uid)
        elif route == "/api/clan/kick":
            ok, reason = chat_store.clan_kick(uid, target_arg())
        elif route == "/api/clan/promote":
            ok, reason = chat_store.clan_promote(uid, target_arg())
        elif route == "/api/clan/demote":
            ok, reason = chat_store.clan_demote(uid, target_arg())
        elif route == "/api/clan/transfer":
            ok, reason = chat_store.clan_transfer(uid, target_arg())
        elif route == "/api/clan/update":
            fields = {k: params[k] for k in ("name", "description", "emblem", "type",
                                             "clan_type", "required_trophies", "region")
                      if k in params}
            ok, reason = chat_store.clan_update(uid, fields)
        elif route == "/api/clan/requests":
            return 200, {"ok": True, "data": chat_store.clan_my(uid)}
        elif route == "/api/clan/requests/resolve":
            ok, reason = chat_store.clan_request_resolve(uid, target_arg(), bool(params.get("accept", True)))
        elif route == "/api/clan/invite":
            ok, reason = chat_store.clan_invite(uid, target_arg(), text("nick", 32))
        elif route == "/api/clan/invites":
            return 200, {"ok": True, "items": chat_store.clan_invites_for(uid)}
        elif route == "/api/clan/invites/resolve":
            ok, reason = chat_store.clan_invite_resolve(uid, cid_arg(), bool(params.get("accept", True)))
        elif route == "/api/clan/chat":
            return 200, chat_store.clan_chat_since(uid, as_int("since_id", 0), as_int("limit", 100))
        elif route == "/api/clan/chat/send":
            ok, reason = chat_store.clan_chat_send(uid, text("nick", 32), text("text", 400))
        else:
            return 404, {"ok": False, "error": "not_found"}
        pending = reason == "request_sent"
        return (200 if (ok or pending) else 400), {"ok": bool(ok or pending), "error": reason,
                                                  "pending": pending}
    except (ValueError, TypeError, OverflowError):
        return 400, {"ok": False, "error": "invalid_input"}


def http_response(connection, status: int, body, content_type: str = "text/plain; charset=utf-8",
                  cache_seconds: int = 0):
    """HTTP-ответ с правильным Content-Type (websockets.respond умеет только text/plain).

    body — str (кодируется в UTF-8) или готовые bytes (например, PNG-иконка).
    """
    data = body if isinstance(body, (bytes, bytearray)) else str(body).encode("utf-8")
    try:
        headers = Headers()
        headers["Content-Type"] = content_type
        headers["Content-Length"] = str(len(data))
        # По умолчанию — no-store (панель живая). Статике (favicon) можно кэш.
        headers["Cache-Control"] = ("max-age=%d" % cache_seconds) if cache_seconds > 0 else "no-store"
        return Response(status, reason_phrase(status), headers, data)
    except Exception:  # pragma: no cover - старые версии websockets
        return connection.respond(status, body)


def token_ok(query: str) -> bool:
    if not STATS_TOKEN:
        return True
    for part in query.split("&"):
        if part.startswith("token="):
            return part[len("token="):] == STATS_TOKEN
    return False


def _signal_hot_restart() -> None:
    """Посылаем себе SIGHUP: main() поймает его и перезапустит процесс."""
    try:
        os.kill(os.getpid(), signal.SIGHUP)
    except Exception as exc:  # pragma: no cover
        log("restart_signal_failed", error=str(exc))


def admin_page() -> str:
    return ADMIN_HTML.replace("__VERSION__", str(PROTOCOL_VERSION))


async def process_request(connection, request):
    """Обычные HTTP-запросы: /healthz и /stats (для мониторинга), остальное — 404."""
    try:
        path = str(request.path)
        upgrade = str(request.headers.get("Upgrade", "")).lower()
    except Exception:
        return None
    # Апгрейд до WebSocket — всегда пропускаем дальше, это основной трафик игры.
    if upgrade == "websocket":
        return None
    route = path.split("?", 1)[0].rstrip("/") or "/"
    query = path.split("?", 1)[1] if "?" in path else ""

    # POST /api/... обслуживаем здесь же: тело запроса должно быть прочитано
    # полностью, иначе прокси хостинга отдаёт 502 (см. BodyReader).
    if route.startswith("/api/"):
        if str(getattr(request, "method", "GET")).upper() != "POST":
            return http_response(None, 405, json.dumps({"ok": False, "error": "method_not_allowed"}),
                                 "application/json; charset=utf-8")
        return await _handle_api_request(getattr(connection, "body_reader", None), request)

    if route == "/healthz":
        # Живость проверяем без токена: этим пользуется мониторинг и сам хостинг.
        return http_response(connection, 200, "ok\n")

    if route in ("/", "/admin"):
        if not token_ok(query):
            return http_response(connection, 403, "forbidden: нужен ?token=...\n")
        return http_response(connection, 200, admin_page(), "text/html; charset=utf-8")

    if route in ("/favicon.png", "/favicon.ico", "/favicon.svg"):
        # Иконка вкладки — настоящая иконка игры.
        # Браузер запрашивает её без токена, поэтому отвечаем всегда.
        return http_response(connection, 200, FAVICON_PNG,
                             "image/png", cache_seconds=86400)

    if route == "/stats":
        if not token_ok(query):
            return http_response(connection, 403, "forbidden\n")
        body = json.dumps(stats_payload(), ensure_ascii=False, indent=1) + "\n"
        return http_response(connection, 200, body, "application/json; charset=utf-8")

    if route == "/logs":
        if not token_ok(query):
            return http_response(connection, 403, "forbidden\n")
        lines = 120
        for part in query.split("&"):
            if part.startswith("lines="):
                try:
                    lines = int(part[len("lines="):])
                except ValueError:
                    lines = 120
        return http_response(connection, 200, logs_tail(lines))

    if route == "/battles":
        if not token_ok(query):
            return http_response(connection, 403, "forbidden\n")
        limit = 100
        for part in query.split("&"):
            if part.startswith("limit="):
                try:
                    limit = int(part[len("limit="):])
                except ValueError:
                    limit = 100
        body = json.dumps(battles_history(limit), ensure_ascii=False) + "\n"
        return http_response(connection, 200, body, "application/json; charset=utf-8")

    # ---- Чаты между друзьями (приватный доступ только по Firebase ID-токену) ----
    # Все /api/-маршруты обработаны выше (_handle_api_request).
    # Ветка остаётся недостижимой на случай будущего рефакторинга.
    if False:  # pragma: no cover
        pass

    if route == "/restart":
        # Перезапуск по HTTP: сервер сам себе посылает SIGHUP и поднимает свежий
        # код (тот же приём, что «hot restart» в панели alwaysdata).
        if not STATS_TOKEN:
            return http_response(connection, 403,
                                 "restart disabled: задайте PVP_STATS_TOKEN в Environment сайта\n")
        if not token_ok(query):
            return http_response(connection, 403, "forbidden\n")
        if str(getattr(request, "method", "GET")).upper() not in ("GET", "POST"):
            return http_response(connection, 405, "method not allowed\n")
        try:
            asyncio.get_running_loop().call_later(0.4, _signal_hot_restart)
        except RuntimeError:  # pragma: no cover
            return http_response(connection, 500, "restart failed\n")
        log("restart_requested", via="http")
        return http_response(connection, 200, "restarting\n")

    return http_response(connection, 404, "not found\n")


async def main() -> None:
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
            except Exception:
                pass

    reason = "restart" if stop_kind["restart"] else "shutdown"
    log("shutdown_begin", reason=reason, online=len(CONNECTED_CLIENTS))
    for pid, ws in list(CONNECTED_CLIENTS.items()):
        try:
            await ws.close(code=1012, reason="server_restart")
        except Exception:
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
