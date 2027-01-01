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

# -------------------------------- Рейтинг Эло ---------------------------------

def rating_of(player_id: str) -> int:
    from pvp_core import RATINGS, RATING_START
    return int(RATINGS.get(player_id, {}).get("r", RATING_START))



def seed_rating(player_id: str, level: int = 0) -> None:
    """Первый рейтинг новичка — ровно PVP_RATING_START (0).

    level оставлен в сигнатуре для совместимости, но в стартовый рейтинг он
    больше не входит: очки даёт только бой, иначе у новичка 40-го уровня
    рейтинг «из воздуха» расходился с тем, что играет на экране.
    """
    from pvp_core import RATINGS, RATING_LEVEL_STEP, RATING_MAX, RATING_MIN, RATING_START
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
    from pvp_core import RATINGS, RATING_FILE, RATING_MAX, RATING_MIN, RATING_START, log
    try:
        with open(RATING_FILE, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except FileNotFoundError:
        log("ratings_empty", file=RATING_FILE)
        return
    except Exception as exc:
        log("wide_except", where="load_ratings:" + str(367), error=str(exc))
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
    from pvp_core import RATINGS, RATING_FILE, RATING_MAX, RATING_MIN, RATING_START, log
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
    except Exception as exc:
        log("wide_except", where="reload_ratings_if_changed:" + str(412), error=str(exc))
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
    from pvp_core import RATINGS, RATING_FILE, log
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
        log("wide_except", where="save_ratings:" + str(451), error=str(exc))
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
    from pvp_core import RATING_TIME_FAST_S, RATING_TIME_LONG_S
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
    from pvp_core import RATING_LOSS_MAX, RATING_LOSS_MIN, RATING_TIME_WEIGHT, RATING_WIN_MAX, RATING_WIN_MIN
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
    from pvp_core import RATINGS, RATING_MAX, RATING_MIN, log, now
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
    from pvp_core import RATINGS, log
    entry = RATINGS.get(uid)
    if not entry:
        return
    # Ключ RATINGS у авторизованных — «u_<uid>» (так его хранит ratings.json),
    # а строка в player_leaderboard адресована чистым Firebase uid. Без
    # среза префикса в таблицу писались фантомные «u_...» строки, которых
    # не было в общем рейтинге (отсюда чужие 23 очка вместо 287 у лидера).
    raw_uid = str(uid)[2:] if str(uid).startswith("u_") else str(uid)
    if not raw_uid:
        return
    try:
        import chat_store as store
        if store._pg_dsn():
            store._init_db()
        store.leaderboard_upsert(
            raw_uid,
            rating=int(entry.get("r", 0)),
            pvp_wins=int(entry.get("w", 0)),
            pvp_games=int(entry.get("g", 0)),
        )
    except Exception as exc:  # база недоступна — бой от этого не страдает
        log("leaderboard_publish_failed", uid=uid, error=str(exc))



def rating_window(wait: float) -> float:
    """Допустимый разрыв рейтинга: 120 сразу, +80 за каждую секунду ожидания."""
    from pvp_core import MATCH_BASE_WINDOW, MATCH_MAX_WINDOW, MATCH_WINDOW_GROWTH
    return min(float(MATCH_MAX_WINDOW), float(MATCH_BASE_WINDOW) + MATCH_WINDOW_GROWTH * max(0.0, wait))


