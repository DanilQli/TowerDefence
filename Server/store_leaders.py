from __future__ import annotations

import os
import sqlite3
import threading
import time
import json
import secrets
from typing import Any

from server_log import slog

import store_db
from store_db import _exec, _init_db, _mark_schema_ready, _schema_ready
from store_db import _LOCK

# --- общий рейтинг игроков (лидерборд) ----------------------------------------
# Раньше таблица жила в Firestore (коллекция `leaderboard`), из-за чего
# рейтинг и всё остальное расходились: PvP-сервер считает Эло в PostgreSQL,
# а экран показывал копию из Firebase. Теперь источник один — эта таблица.

def _ensure_leaderboard_table() -> None:
    if _schema_ready("leaderboard"):
        return
    _init_db()
    if store_db._MODE == "postgres":
        assert store_db._PG_CONN is not None
        with store_db._PG_CONN.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS player_leaderboard ("
                "uid VARCHAR(80) PRIMARY KEY, "
                "nick VARCHAR(64) NOT NULL DEFAULT '', "
                "avatar_id INTEGER NOT NULL DEFAULT 1, "
                "cosmetic_frame VARCHAR(64) NOT NULL DEFAULT 'frame_default', "
                "cosmetic_title VARCHAR(64) NOT NULL DEFAULT '', "
                "rating INTEGER NOT NULL DEFAULT 0, "
                "pvp_wins INTEGER NOT NULL DEFAULT 0, "
                "pvp_games INTEGER NOT NULL DEFAULT 0, "
                "updated_at BIGINT NOT NULL DEFAULT 0)"
            )
            # Топ сортируется по рейтингу, «моя строка» ищется по uid:
            # индекс по рейтингу нужен, чтобы выборка топа не сканировала всё.
            cur.execute(
                "CREATE INDEX IF NOT EXISTS player_leaderboard_rating_idx "
                "ON player_leaderboard (rating DESC, pvp_wins DESC)"
            )
        store_db._PG_CONN.commit()
    else:
        assert store_db._SQLITE_CONN is not None
        store_db._SQLITE_CONN.execute(
            "CREATE TABLE IF NOT EXISTS player_leaderboard ("
            "uid TEXT PRIMARY KEY, nick TEXT NOT NULL DEFAULT '', "
            "avatar_id INTEGER NOT NULL DEFAULT 1, "
            "cosmetic_frame TEXT NOT NULL DEFAULT 'frame_default', "
            "cosmetic_title TEXT NOT NULL DEFAULT '', "
            "rating INTEGER NOT NULL DEFAULT 0, "
            "pvp_wins INTEGER NOT NULL DEFAULT 0, "
            "pvp_games INTEGER NOT NULL DEFAULT 0, "
            "updated_at INTEGER NOT NULL DEFAULT 0)"
        )
        store_db._SQLITE_CONN.commit()
    _mark_schema_ready("leaderboard")



def _ensure_analytics_table() -> None:
    """Таблица событий аналитики (/api/analytics/event).

    Append-only журнал: одна строка = одно событие одного игрока. props —
    JSON-строка (не jsonb): одинаковая схема на PostgreSQL и SQLite, без
    миграций при расширении свойств — они свободные.
    """
    if _schema_ready("analytics"):
        return
    _init_db()
    if store_db._MODE == "postgres":
        assert store_db._PG_CONN is not None
        with store_db._PG_CONN.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS analytics_events ("
                "id BIGSERIAL PRIMARY KEY, "
                "uid VARCHAR(80) NOT NULL, "
                "event VARCHAR(64) NOT NULL, "
                "props TEXT NOT NULL DEFAULT '{}', "
                "platform VARCHAR(32) NOT NULL DEFAULT '', "
                "client_ts BIGINT NOT NULL DEFAULT 0, "
                "received_at BIGINT NOT NULL DEFAULT 0)"
            )
            # Выборки идут «по событию за период» и «по игроку за период».
            cur.execute(
                "CREATE INDEX IF NOT EXISTS analytics_events_event_idx "
                "ON analytics_events (event, id DESC)"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS analytics_events_uid_idx "
                "ON analytics_events (uid, id DESC)"
            )
        store_db._PG_CONN.commit()
    else:
        assert store_db._SQLITE_CONN is not None
        store_db._SQLITE_CONN.execute(
            "CREATE TABLE IF NOT EXISTS analytics_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "uid TEXT NOT NULL, "
            "event TEXT NOT NULL, "
            "props TEXT NOT NULL DEFAULT '{}', "
            "platform TEXT NOT NULL DEFAULT '', "
            "client_ts INTEGER NOT NULL DEFAULT 0, "
            "received_at INTEGER NOT NULL DEFAULT 0)"
        )
        store_db._SQLITE_CONN.execute(
            "CREATE INDEX IF NOT EXISTS analytics_events_event_idx "
            "ON analytics_events (event, id)"
        )
        store_db._SQLITE_CONN.execute(
            "CREATE INDEX IF NOT EXISTS analytics_events_uid_idx "
            "ON analytics_events (uid, id)"
        )
        store_db._SQLITE_CONN.commit()
    _mark_schema_ready("analytics")



def analytics_insert(uid: str, platform: str,
                     events: list[tuple[str, str, int]]) -> int:
    """Пакетная запись событий аналитики. events: [(event, props_json, ts)].

    Возвращает число сохранённых строк. Пустой uid/список — ничего не пишем.
    """
    uid = str(uid or "").strip()
    if not uid or not events:
        return 0
    _ensure_analytics_table()
    now = int(time.time())
    platform_n = str(platform or "")[:32]
    rows = [
        (uid, str(name or "")[:64], str(props or "{}"), platform_n,
         int(ts or 0), now)
        for name, props, ts in events
    ]
    with _LOCK:
        if store_db._MODE == "postgres":
            assert store_db._PG_CONN is not None
            with store_db._PG_CONN.cursor() as cur:
                cur.executemany(
                    "INSERT INTO analytics_events(uid, event, props, platform, "
                    "client_ts, received_at) VALUES (%s,%s,%s,%s,%s,%s)",
                    rows,
                )
            store_db._PG_CONN.commit()
        else:
            assert store_db._SQLITE_CONN is not None
            with store_db._SQLITE_CONN:
                store_db._SQLITE_CONN.executemany(
                    "INSERT INTO analytics_events(uid, event, props, platform, "
                    "client_ts, received_at) VALUES (?,?,?,?,?,?)",
                    rows,
                )
    return len(rows)



def leaderboard_upsert(uid: str, nick: str = "", rating: int | None = None,
                       pvp_wins: int | None = None, pvp_games: int | None = None,
                       avatar_id: int | None = None, cosmetic_frame: str | None = None,
                       cosmetic_title: str | None = None, rating_if_empty: int | None = None,
                       now: int | None = None) -> dict[str, Any]:
    """Обновляет строку игрока в общем рейтинге.

    Поля приходят по частям: экран профиля знает ник и косметику, PvP-сервер —
    рейтинг и счётчики побед. Поэтому None означает «не трогать», а не
    «записать ноль»: иначе сохранение ника обнуляло бы рейтинг.
    """
    uid = str(uid or "").strip()
    if not uid:
        return {"ok": False, "error": "invalid_uid"}
    _ensure_leaderboard_table()
    import time as _time
    stamp = int(now if now is not None else _time.time())
    nick_text = str(nick or "")[:64]
    frame_text = str(cosmetic_frame or "")[:64]
    title_text = str(cosmetic_title or "")[:64]

    existing = _exec("SELECT rating, pvp_wins, pvp_games, nick, avatar_id, "
                     "cosmetic_frame, cosmetic_title FROM player_leaderboard WHERE uid=%s",
                     (uid,), "one")
    new_rating = int(existing[0]) if existing else 0
    new_wins = int(existing[1]) if existing else 0
    new_games = int(existing[2]) if existing else 0
    new_nick = str(existing[3]) if existing else ""
    new_avatar = int(existing[4]) if existing else 1
    new_frame = str(existing[5]) if existing else "frame_default"
    new_title = str(existing[6]) if existing else ""

    if rating is not None:
        new_rating = int(rating)
    elif rating_if_empty is not None and new_rating <= 0:
        # Перенос старого рейтинга: у игроков, которые играли до перехода на
        # PostgreSQL, он лежит в профиле. Ставим только если в таблице пусто,
        # иначе затрём значение, которое уже посчитал PvP-сервер.
        new_rating = max(0, int(rating_if_empty))
    if pvp_wins is not None:
        new_wins = max(0, int(pvp_wins))
    if pvp_games is not None:
        new_games = max(0, int(pvp_games))
    if nick_text:
        new_nick = nick_text
    if avatar_id is not None:
        new_avatar = int(avatar_id)
    if frame_text:
        new_frame = frame_text
    if title_text:
        new_title = title_text

    if existing:
        _exec("UPDATE player_leaderboard SET nick=%s, avatar_id=%s, cosmetic_frame=%s, "
              "cosmetic_title=%s, rating=%s, pvp_wins=%s, pvp_games=%s, updated_at=%s "
              "WHERE uid=%s",
              (new_nick, new_avatar, new_frame, new_title, new_rating, new_wins,
               new_games, stamp, uid))
    else:
        _exec("INSERT INTO player_leaderboard(uid, nick, avatar_id, cosmetic_frame, "
              "cosmetic_title, rating, pvp_wins, pvp_games, updated_at) "
              "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              (uid, new_nick, new_avatar, new_frame, new_title, new_rating,
               new_wins, new_games, stamp))
    return {"ok": True, "rating": new_rating, "pvp_wins": new_wins,
            "pvp_games": new_games}



def leaderboard_top(limit: int = 100, uid: str = "") -> dict[str, Any]:
    """Топ по рейтингу плюс строка запросившего.

    Место игрока вне топа считается по числу строк с рейтингом выше: иначе
    за пределами первой сотни своя позиция всегда была бы не видна.
    """
    _ensure_leaderboard_table()
    limit = max(1, min(int(limit or 100), 500))
    rows = _exec("SELECT uid, nick, avatar_id, cosmetic_frame, cosmetic_title, "
                 "rating, pvp_wins, pvp_games FROM player_leaderboard "
                 "ORDER BY rating DESC, pvp_wins DESC, uid ASC LIMIT %s",
                 (limit,), "all") or []
    top = []
    for index, row in enumerate(rows):
        top.append({
            "rank": index + 1,
            "uid": str(row[0]),
            "nick": str(row[1] or ""),
            "avatar_id": int(row[2] or 1),
            "cosmetic_frame": str(row[3] or "frame_default"),
            "cosmetic_title": str(row[4] or ""),
            "rating": int(row[5] or 0),
            "wins": int(row[6] or 0),
            "games": int(row[7] or 0),
        })
    me: dict[str, Any] = {}
    uid = str(uid or "").strip()
    if uid:
        own = _exec("SELECT uid, nick, avatar_id, cosmetic_frame, cosmetic_title, "
                    "rating, pvp_wins, pvp_games FROM player_leaderboard WHERE uid=%s",
                    (uid,), "one")
        if own:
            above = _exec("SELECT COUNT(*) FROM player_leaderboard "
                          "WHERE rating > %s OR (rating = %s AND pvp_wins > %s)",
                          (int(own[5] or 0), int(own[5] or 0), int(own[6] or 0)), "one")
            me = {
                "rank": (int(above[0]) + 1) if above else 0,
                "uid": uid,
                "nick": str(own[1] or ""),
                "avatar_id": int(own[2] or 1),
                "cosmetic_frame": str(own[3] or "frame_default"),
                "cosmetic_title": str(own[4] or ""),
                "rating": int(own[5] or 0),
                "wins": int(own[6] or 0),
                "games": int(own[7] or 0),
            }
    return {"top": top, "total": len(top), "me": me}
