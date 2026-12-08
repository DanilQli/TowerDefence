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
import asyncio
import http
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
GRACE_SECONDS = float(os.environ.get("PVP_GRACE_SECONDS", "20"))
PROTOCOL_VERSION = int(os.environ.get("PVP_PROTOCOL_VERSION", "3"))
MIN_SUPPORTED_VERSION = int(os.environ.get("PVP_MIN_PROTOCOL_VERSION", "1"))

## Настройки из файла рядом со скриптом.
##
## Панель alwaysdata не даёт API для переменных окружения процесса, а без них
## сервер стартует в «локальном» режиме: без Firebase-проверки токенов и с
## SQLite вместо PostgreSQL. Здесь читаем pvp.env из папки скрипта; переменные
## окружения, заданные снаружи, всегда главнее файла.
def load_env_file(path: str | None = None) -> None:
    import pathlib
    target = pathlib.Path(path or (pathlib.Path(__file__).resolve().parent / "pvp.env"))
    try:
        if not target.is_file():
            return
        for raw in target.read_text(encoding="utf-8").splitlines():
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


load_env_file()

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
    log("rating_changed", room=room.get("id", ""), p1=p1, p1_rating=rating_of(p1),
        p1_delta=delta1, p2=p2, p2_rating=rating_of(p2), p2_delta=delta2,
        duration_s=round(duration, 1), winner=winner_id, reason=reason)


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
    log("match_created", room=room_id, mode=mode, p1=p1, p2=p2)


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

    # Один активный сокет на аккаунт: старое соединение закрываем, новое пускаем.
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
        # «Кто где играет» — в PostgreSQL, чтобы состояние переживало
        # перезапуск сервиса и было видно из HTTP-эндпоинтов.
        # Устройство приходит в hello: device_id и device_name.
        try:
            import chat_store as _sessions
            _sessions.ensure_game_tables()
            state = _sessions.session_touch(
                uid,
                str(data.get("device_id", "") or "")[:128],
                str(data.get("device_name", "") or "")[:80],
                str(data.get("platform", "") or "")[:40],
            )
            _sessions.profile_upsert(
                uid,
                nick=str(meta.get("nick", "") or ""),
                rating=int(RATINGS.get(player_id, {}).get("rating", 0) or 0),
            )
            if state.get("replaced"):
                # Аккаунт был активен на другом устройстве по данным базы,
                # хотя сокета в памяти уже нет (например, после рестарта).
                log("session_replaced", uid=uid, device=state.get("previous_device", ""))
                await send_json(ws, {
                    "type": "replaced_by_new_connection",
                    "previous_device": str(state.get("previous_device", "")),
                })
        except Exception as exc:
            log("session_touch_failed", uid=uid, error=str(exc))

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
        # Аккаунт ушёл из игры: помечаем офлайн, чтобы диалог «вы вошли на
        # другом устройстве» не срабатывал на давно закрытую сессию.
        try:
            import chat_store as _sessions
            _sessions.session_end(uid)
        except Exception as exc:
            log("session_end_failed", uid=uid, error=str(exc))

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
# --------------------------- Админ-панель (HTML) ------------------------------
## Одна страница, без внешних ресурсов: сама опрашивает /stats и /logs каждые 2 с.
ADMIN_HTML = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tower Defense — PvP сервер</title>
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


def http_response(connection, status: int, body: str, content_type: str = "text/plain; charset=utf-8"):
    """HTTP-ответ с правильным Content-Type (websockets.respond умеет только text/plain)."""
    data = body.encode("utf-8")
    try:
        headers = Headers()
        headers["Content-Type"] = content_type
        headers["Content-Length"] = str(len(data))
        headers["Cache-Control"] = "no-store"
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

    if route == "/healthz":
        # Живость проверяем без токена: этим пользуется мониторинг и сам хостинг.
        return http_response(connection, 200, "ok\n")

    if route in ("/", "/admin"):
        if not token_ok(query):
            return http_response(connection, 403, "forbidden: нужен ?token=...\n")
        return http_response(connection, 200, admin_page(), "text/html; charset=utf-8")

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

    # Read-only clan endpoints: websockets process_request accepts GET requests.
    # Mutating clan actions stay disabled until a real HTTP POST handler and
    # server-authoritative economy are connected.
    if route in ("/api/clan/my", "/api/clan/search"):
        from urllib.parse import parse_qs
        auth_hdr = str(request.headers.get("Authorization", "") or "").strip()
        token = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
        if not token:
            return http_response(connection, 401, json.dumps({"ok": False, "error": "missing_token"}), "application/json; charset=utf-8")
        auth = await verify_firebase_token(token)
        uid = str(auth.get("uid", "") or "").strip()
        if not uid:
            return http_response(connection, 401, json.dumps({"ok": False, "error": "unauthorized"}), "application/json; charset=utf-8")
        try:
            import chat_store
            # Never silently substitute a local SQLite database for configured PostgreSQL.
            if chat_store._pg_dsn():
                chat_store._init_db()
                if chat_store._MODE != "postgres":
                    raise RuntimeError("clan_database_unavailable")
            if route == "/api/clan/my":
                economy_enabled = os.environ.get("EXPERIMENTAL_SERVER_ECONOMY") == "1"
                data = {"ok": True, "data": chat_store.clan_my(uid), "capabilities": {"economy": economy_enabled}}
                if economy_enabled:
                    import clan_transactions
                    data["wallet"] = clan_transactions.register(uid)
            else:
                params = parse_qs(query, keep_blank_values=False)
                q = str(params.get("q", [""])[0])[:100]
                want_type = str(params.get("type", [""])[0])[:16]
                want_region = str(params.get("region", [""])[0])[:16]
                try:
                    max_required = int(str(params.get("max_trophies", ["-1"])[0]))
                except ValueError:
                    max_required = -1
                data = {"ok": True, "items": chat_store.clan_search(q, want_type, want_region, max_required)}
            return http_response(connection, 200, json.dumps(data, ensure_ascii=False), "application/json; charset=utf-8")
        except Exception:
            log("clan_read_failed")
            return http_response(connection, 500, json.dumps({"ok": False, "error": "server_error"}), "application/json; charset=utf-8")

    # ---- Чаты между друзьями (приватный доступ только по Firebase ID-токену) ----
    if route.startswith("/api/chat/"):
        from urllib.parse import parse_qs
        _srv_dir = os.path.dirname(os.path.abspath(__file__))
        if _srv_dir not in sys.path:
            sys.path.insert(0, _srv_dir)
        try:
            import chat_store
        except Exception as exc:
            err = {"ok": False, "error": f"chat_store import failed: {exc}"}
            return http_response(connection, 500, json.dumps(err, ensure_ascii=False), "application/json; charset=utf-8")

        qs = parse_qs(query, keep_blank_values=False)
        qget = lambda k, d="": (qs.get(k, [d])[0] if qs.get(k) else d)
        auth_hdr = str(request.headers.get("Authorization", "") or "").strip()
        id_token = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else qget("token")
        if not id_token:
            return http_response(connection, 401, json.dumps({"ok": False, "error": "missing_token"}), "application/json; charset=utf-8")
        auth_res = await verify_firebase_token(id_token)
        caller_uid = str(auth_res.get("uid", "") or "").strip()
        if not caller_uid:
            reason = str(auth_res.get("error", "unauthorized") or "unauthorized")
            return http_response(connection, 401, json.dumps({"ok": False, "error": reason}), "application/json; charset=utf-8")
        try:
            if route == "/api/chat/conversations":
                limit = int(qget("limit", "20") or 20)
                data = {"ok": True, "items": chat_store.get_conversations(caller_uid, limit)}
                return http_response(connection, 200, json.dumps(data, ensure_ascii=False), "application/json; charset=utf-8")
            if route == "/api/chat/messages":
                peer_uid = qget("peer_uid")
                limit = int(qget("limit", "50") or 50)
                data = {"ok": True, "items": chat_store.get_messages(caller_uid, peer_uid, limit)}
                return http_response(connection, 200, json.dumps(data, ensure_ascii=False), "application/json; charset=utf-8")
            if route == "/api/referral/status":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                uid = str(auth_res.get("uid", "")).strip()
                return self._json_response(200, {"ok": True, "data": chat_store.referral_status(uid)})
            if route == "/api/referral/bind":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                uid = str(auth_res.get("uid", "")).strip()
                try:
                    body = json.loads((await request.text()) or "{}")
                except Exception:
                    body = {}
                ok, reason = chat_store.referral_bind(
                    uid, str(body.get("inviter_uid", "")), str(body.get("invitee_nick", "Player"))
                )
                if not ok:
                    return self._json_response(400, {"ok": False, "error": reason})
                return self._json_response(200, {"ok": True})
            if route == "/api/referral/sync":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                uid = str(auth_res.get("uid", "")).strip()
                try:
                    body = json.loads((await request.text()) or "{}")
                except Exception:
                    body = {}
                chat_store.referral_sync(
                    uid,
                    str(body.get("nick", "Player")),
                    int(body.get("campaign_3stars", 0)),
                    int(body.get("glory_level", 1)),
                    int(body.get("pvp_wins", 0)),
                )
                return self._json_response(200, {"ok": True})
            if route == "/api/referral/claim":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                uid = str(auth_res.get("uid", "")).strip()
                try:
                    body = json.loads((await request.text()) or "{}")
                except Exception:
                    body = {}
                milestone_id = str(body.get("milestone_id", ""))
                ok, reason = chat_store.referral_claim(
                    uid, str(body.get("invitee_uid", "")), milestone_id
                )
                if not ok:
                    return self._json_response(400, {"ok": False, "error": reason})
                # Награду начисляет сервер (referral_claim); в ответе отдаём
                # состав выплаты, чтобы клиент мог показать ровно то, что пришло.
                return self._json_response(200, {"ok": True, "reward": chat_store.referral_reward(milestone_id)})
            if route == "/api/clan/my":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                return self._json_response(200, {"ok": True, "data": chat_store.clan_my(str(auth_res.get("uid", "")))})
            if route == "/api/clan/search":
                q_str = str(request.query.get("q", ""))
                return self._json_response(200, {"ok": True, "items": chat_store.clan_search(q_str)})
            if route == "/api/clan/create":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                # Legacy endpoint has no authoritative wallet/campaign validation.
                # Fail closed until all clients and existing saves are migrated.
                return self._json_response(503, {"ok": False, "error": "economy_migration_required"})
            if route == "/api/clan/join":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                body = json.loads((await request.text()) or "{}")
                ok, reason = chat_store.clan_join(str(auth_res.get("uid", "")), str(body.get("nick", "Player")), int(body.get("clan_id", 0)))
                return self._json_response(200 if ok else 400, {"ok": ok, "error": reason})
            if route == "/api/clan/leave":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                ok, reason = chat_store.clan_leave(str(auth_res.get("uid", "")))
                return self._json_response(200 if ok else 400, {"ok": ok, "error": reason})
            if route == "/api/clan/kick":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                body = json.loads((await request.text()) or "{}")
                ok, reason = chat_store.clan_kick(str(auth_res.get("uid", "")), str(body.get("target_uid", "")))
                return self._json_response(200 if ok else 400, {"ok": ok, "error": reason})
            if route == "/api/clan/promote":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                body = json.loads((await request.text()) or "{}")
                ok, reason = chat_store.clan_promote(str(auth_res.get("uid", "")), str(body.get("target_uid", "")))
                return self._json_response(200 if ok else 400, {"ok": ok, "error": reason})
            if route == "/api/clan/chat/send":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                body = json.loads((await request.text()) or "{}")
                ok, reason = chat_store.clan_chat_send(str(auth_res.get("uid", "")), str(body.get("nick", "Player")), str(body.get("text", "")))
                return self._json_response(200 if ok else 400, {"ok": ok, "error": reason})
            if route == "/api/clan/cards/request":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                body = json.loads((await request.text()) or "{}")
                ok, reason = chat_store.clan_cards_request(str(auth_res.get("uid", "")), str(body.get("nick", "Player")), str(body.get("card_id", "Turret_1T1")), str(body.get("rarity", "common")))
                return self._json_response(200 if ok else 400, {"ok": ok, "error": reason})
            if route == "/api/clan/cards/donate":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                body = json.loads((await request.text()) or "{}")
                ok, reason, card_id = chat_store.clan_cards_donate(str(auth_res.get("uid", "")), int(body.get("req_id", 0)))
                return self._json_response(200 if ok else 400, {"ok": ok, "error": reason, "card_id": card_id})
            if route == "/api/promo/redeem":
                auth_res = await self._require_auth(request)
                if not auth_res.get("ok"):
                    return self._json_response(401, {"error": auth_res.get("error", "unauthorized")})
                uid = str(auth_res.get("uid", "")).strip()
                try:
                    body = json.loads((await request.text()) or "{}")
                except Exception:
                    body = {}
                code = str(body.get("code", "")).strip().upper()
                ok, reason, reward = chat_store.redeem_promo_code(uid, code)
                if not ok:
                    return self._json_response(400, {"ok": False, "error": reason})
                return self._json_response(200, {"ok": True, "reward": reward})
            if route == "/api/chat/send":
                msg = chat_store.send_message(caller_uid, qget("to_uid"), qget("text"), qget("from_nick"))
                data = {"ok": True, "message": msg}
                return http_response(connection, 200, json.dumps(data, ensure_ascii=False), "application/json; charset=utf-8")
            if route == "/api/chat/read":
                updated = chat_store.mark_read(caller_uid, qget("peer_uid"))
                data = {"ok": True, "updated": updated}
                return http_response(connection, 200, json.dumps(data, ensure_ascii=False), "application/json; charset=utf-8")
        except ValueError as exc:
            err = {"ok": False, "error": str(exc)}
            return http_response(connection, 400, json.dumps(err, ensure_ascii=False), "application/json; charset=utf-8")
        except Exception as exc:
            err = {"ok": False, "error": str(exc)}
            return http_response(connection, 500, json.dumps(err, ensure_ascii=False), "application/json; charset=utf-8")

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

    # Таблицы главного хранилища создаём заранее: без них первый же игрок
    # получал бы «database_unavailable» вместо понятной ошибки в логе.
    try:
        import chat_store as _store
        if _store._pg_dsn():
            _store.ensure_game_tables()
            if _store._MODE == "postgres":
                log("storage_ready", mode="postgres")
            else:
                log("warn", message="CHAT_DATABASE_URL задан, но PostgreSQL недоступен — "
                                    "прогресс и друзья работать не будут")
        else:
            _store._init_db()
            log("warn", message="CHAT_DATABASE_URL не задан — хранилище в SQLite "
                                "(только для локальной разработки)")
    except Exception as exc:
        log("storage_init_failed", error=str(exc))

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
    if args.host:
        candidates = [args.host]
    elif env_ip:
        candidates = [env_ip]
    else:
        candidates = ["::", "0.0.0.0"]

    # WebSocket engine is private; the gateway handles POST bodies on the public port.
    import chat_store
    import http_gateway
    upstream = await websockets.serve(handler, "127.0.0.1", 0,
                                      max_size=MAX_MSG_BYTES,
                                      process_request=process_request)
    upstream_port = upstream.sockets[0].getsockname()[1]
    servers = []
    bound = []
    for host in candidates:
        try:
            server = await asyncio.start_server(
                lambda reader, writer: http_gateway.handle(reader, writer, upstream_port,
                                                          verify_firebase_token, chat_store),
                host, args.port, limit=http_gateway.MAX_HEADER + 1)
        except OSError as exc:
            log("bind_failed", host=host, port=args.port, error=str(exc))
            continue
        servers.append(server)
        bound.append(host)
        if args.host or env_ip:
            break
    if not servers:
        upstream.close()
        await upstream.wait_closed()
        log("bind_all_failed", tried=candidates, port=args.port)
        return
    try:
        log("server_started", host=",".join(bound), port=args.port, protocol=PROTOCOL_VERSION,
            require_auth=REQUIRE_AUTH, allow_guests=ALLOW_GUESTS, grace=GRACE_SECONDS,
            stats_file=STATS_FILE)
        await stop_event.wait()
    finally:
        for server in servers: server.close()
        for server in servers: await server.wait_closed()
        upstream.close()
        await upstream.wait_closed()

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
