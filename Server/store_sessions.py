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
from store_db import _commit, _exec, _init_db, _mark_schema_ready, _schema_ready

# ---------------------------------------------------------------- сессии ----
# Один активный вход на аккаунт. Клиент при входе присылает device_id; сервер
# запоминает его вместе с временем последней активности. Если аккаунт уже
# активен на ДРУГОМ устройстве (активность была меньше SESSION_ACTIVE_WINDOW
# секунд назад), новый вход считается вытеснением — старое устройство узнаёт
# об этом при следующей проверке и выходит из аккаунта.
SESSION_ACTIVE_WINDOW = int(os.environ.get("PVP_SESSION_ACTIVE_WINDOW", "300"))



def _ensure_session_table() -> None:
    if _schema_ready("player_sessions"):
        return
    _init_db()
    if store_db._MODE == "postgres":
        assert store_db._PG_CONN is not None
        with store_db._PG_CONN.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS player_sessions ("
                "uid VARCHAR(80) PRIMARY KEY, "
                "device_id VARCHAR(120) NOT NULL DEFAULT '', "
                "device_name VARCHAR(120) NOT NULL DEFAULT '', "
                "platform VARCHAR(40) NOT NULL DEFAULT '', "
                "session_id VARCHAR(80) NOT NULL DEFAULT '', "
                "logged_in_at BIGINT NOT NULL DEFAULT 0, "
                "last_seen BIGINT NOT NULL DEFAULT 0)"
            )
            # Миграция старых баз: если таблица уже существовала в более ранней
            # схеме (без session_id/logged_in_at/last_seen), CREATE IF NOT EXISTS
            # её не трогает — колонки добавляем явно, это безопасный аддитив.
            cur.execute(
                "ALTER TABLE player_sessions "
                "ADD COLUMN IF NOT EXISTS session_id VARCHAR(80) NOT NULL DEFAULT ''"
            )
            cur.execute(
                "ALTER TABLE player_sessions "
                "ADD COLUMN IF NOT EXISTS logged_in_at BIGINT NOT NULL DEFAULT 0"
            )
            cur.execute(
                "ALTER TABLE player_sessions "
                "ADD COLUMN IF NOT EXISTS last_seen BIGINT NOT NULL DEFAULT 0"
            )
        store_db._PG_CONN.commit()
    else:
        assert store_db._SQLITE_CONN is not None
        store_db._SQLITE_CONN.execute(
            "CREATE TABLE IF NOT EXISTS player_sessions ("
            "uid TEXT PRIMARY KEY, device_id TEXT NOT NULL DEFAULT '', "
            "device_name TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT '', "
            "session_id TEXT NOT NULL DEFAULT '', "
            "logged_in_at INTEGER NOT NULL DEFAULT 0, last_seen INTEGER NOT NULL DEFAULT 0)"
        )
        # У SQLite нет ADD COLUMN IF NOT EXISTS — сверяем список колонок.
        _existing = {row[1] for row in store_db._SQLITE_CONN.execute("PRAGMA table_info(player_sessions)")}
        for _col, _decl in (
            ("session_id", "TEXT NOT NULL DEFAULT ''"),
            ("logged_in_at", "INTEGER NOT NULL DEFAULT 0"),
            ("last_seen", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if _col not in _existing:
                store_db._SQLITE_CONN.execute(
                    f"ALTER TABLE player_sessions ADD COLUMN {_col} {_decl}"
                )
        store_db._SQLITE_CONN.commit()
    _mark_schema_ready("player_sessions")



def _session_row(uid: str) -> dict[str, Any]:
    _ensure_session_table()
    row = _exec(
        "SELECT device_id, device_name, platform, session_id, logged_in_at, last_seen "
        "FROM player_sessions WHERE uid = %s",
        (uid,),
        "one",
    )
    if not row:
        return {}
    return {
        "device_id": str(row[0] or ""),
        "device_name": str(row[1] or ""),
        "platform": str(row[2] or ""),
        "session_id": str(row[3] or ""),
        "logged_in_at": int(row[4] or 0),
        "last_seen": int(row[5] or 0),
    }



def _session_occupied_by_other(row: dict[str, Any], device: str, now_ts: int) -> tuple[bool, str]:
    """Аккаунт занят другим устройством?

    True, если у аккаунта записан ДРУГОЙ device_id и он был активен не позже
    SESSION_ACTIVE_WINDOW секунд назад. Пустой владелец и тот же device_id
    вытеснением не считаются — иначе игрок выкидывал бы сам себя.
    """
    if not row:
        return False, ""
    owner = str(row.get("device_id", "") or "").strip()
    if not owner or owner == device:
        return False, ""
    if (now_ts - int(row.get("last_seen", 0))) > SESSION_ACTIVE_WINDOW:
        return False, ""
    name = (str(row.get("device_name", "") or "")[:120]
            or str(row.get("platform", "") or "")[:40] or "other device")
    return True, name



def session_login(uid: str, device_id: str = "", device_name: str = "",
                  platform: str = "") -> dict[str, Any]:
    """Вход в аккаунт: делает это устройство активным.

    Возвращает:
      {"active": bool, "replaced": bool, "previous_device": "...", "session_id": "..."}
    replaced = True — аккаунт был активен на другом устройстве прямо сейчас;
    previous_device — человекочитаемое имя того устройства (для сообщения).
    """
    uid = str(uid or "").strip()
    device = str(device_id or "").strip()[:120]
    if not uid:
        raise ValueError("invalid_uid")
    _ensure_session_table()
    now_ts = int(time.time())
    # Пустой device_id (старый клиент, веб-панель) не должен занимать аккаунт:
    # иначе реальное устройство выглядело бы «чужим» и выкидывало само себя.
    device = device or "unknown"
    previous = _session_row(uid)
    occupied, previous_device = _session_occupied_by_other(previous, device, now_ts)
    session_id = "%d-%s" % (now_ts, secrets.token_hex(6))
    if previous:
        _exec(
            "UPDATE player_sessions SET device_id = %s, device_name = %s, platform = %s, "
            "session_id = %s, logged_in_at = %s, last_seen = %s WHERE uid = %s",
            (device, str(device_name or "")[:120], str(platform or "")[:40],
             session_id, now_ts, now_ts, uid),
        )
    else:
        _exec(
            "INSERT INTO player_sessions(uid, device_id, device_name, platform, "
            "session_id, logged_in_at, last_seen) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (uid, device, str(device_name or "")[:120], str(platform or "")[:40],
             session_id, now_ts, now_ts),
        )
    _commit()
    return {
        "active": True,
        "replaced": occupied,
        "previous_device": previous_device,
        "session_id": session_id,
        "server_time": now_ts,
    }



def session_touch(uid: str, device_id: str = "", device_name: str = "",
                  platform: str = "") -> dict[str, Any]:
    """Периодическое «я ещё тут». Если аккаунт уже занят другим устройством,
    возвращает active=False и это устройство обязано выйти из аккаунта."""
    uid = str(uid or "").strip()
    device = str(device_id or "").strip()[:120]
    if not uid:
        raise ValueError("invalid_uid")
    _ensure_session_table()
    now_ts = int(time.time())
    row = _session_row(uid)
    if not row:
        state = session_login(uid, device, device_name, platform)
        state["active"] = True
        return state
    occupied, owner_name = _session_occupied_by_other(row, device or "unknown", now_ts)
    if occupied:
        return {
            "active": False,
            "replaced": True,
            "previous_device": owner_name,
            "session_id": str(row.get("session_id", "")),
            "server_time": now_ts,
        }
    owner = str(row.get("device_id", "") or "").strip()
    _exec("UPDATE player_sessions SET last_seen = %s WHERE uid = %s", (now_ts, uid))
    # Пустой владелец (первый вход без device_id) заполняется текущим устройством.
    if device and (not owner or device == owner):
        _exec("UPDATE player_sessions SET device_id = %s WHERE uid = %s", (device, uid))
    _commit()
    return {"active": True, "replaced": False, "previous_device": "", "server_time": now_ts}



def session_end(uid: str) -> bool:
    """Выход из игры: помечаем сессию пустой, чтобы следующий вход не считался вытеснением."""
    uid = str(uid or "").strip()
    if not uid:
        return False
    _ensure_session_table()
    _exec(
        "UPDATE player_sessions SET device_id = '', session_id = '', last_seen = 0 WHERE uid = %s",
        (uid,),
    )
    _commit()
    return True



def session_state(uid: str) -> dict[str, Any]:
    """Кто сейчас держит аккаунт (для админки и диагностики)."""
    uid = str(uid or "").strip()
    if not uid:
        return {"active": False}
    row = _session_row(uid)
    if not row or not row.get("device_id"):
        return {"active": False, "device_name": "", "last_seen": int(row.get("last_seen", 0)) if row else 0}
    return {
        "active": True,
        "device_name": row.get("device_name", ""),
        "platform": row.get("platform", ""),
        "logged_in_at": int(row.get("logged_in_at", 0)),
        "last_seen": int(row.get("last_seen", 0)),
    }
