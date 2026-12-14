"""
Server/chat_store.py — Постоянное хранилище чатов между друзьями.

Хранит историю переписок НАВСЕГДА (никогда не удаляет сообщения).
Поддерживает:
  - PostgreSQL на AlwaysData (если задана переменная CHAT_DATABASE_URL или DATABASE_URL)
  - SQLite fallback (chat_history.db рядом с сервером) для локальной разработки.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
import json
import secrets
from typing import Any
from server_log import slog

MAX_MESSAGE_LEN = 400
DEFAULT_MESSAGES_LIMIT = 50
DEFAULT_CONVERSATIONS_LIMIT = 20

_LOCK = threading.RLock()
_PG_CONN: Any = None
_SQLITE_CONN: sqlite3.Connection | None = None
_MODE: str = ""  # "postgres" | "sqlite"

_CLAN_TX = threading.local()
_SCHEMA_READY: set[str] = set()



def _schema_ready(name: str) -> bool:
    return name in _SCHEMA_READY



def _mark_schema_ready(name: str) -> None:
    _SCHEMA_READY.add(name)



def make_chat_id(uid_a: str, uid_b: str) -> str:
    a, b = str(uid_a).strip(), str(uid_b).strip()
    return f"{a}__{b}" if a <= b else f"{b}__{a}"



# --------------------------------------------------------------- профиль ----
# Публичная витрина игрока: ник, аватар, рамка. Единственный источник правды
# о нике — player_profiles; клановые таблицы хранят ник как кэш и перекрывают
# его при чтении. Никакой экономики и прогресса на сервере НЕТ и не будет:
# трофеи клана берутся из PvP ratings.json, не из профиля.

## Код друга: восемь цифр с решёткой в начале. Единственный формат, который
## понимают клиенты (Firebase-коллекция friend_codes и ручной ввод в игре).

def normalize_friend_code(value: Any) -> str:
    raw = str(value or "").strip().upper().replace(" ", "")
    if raw.startswith("#"):
        raw = raw[1:]
    if not raw:
        return ""
    if not (len(raw) == 8 and raw.isdigit()):
        return ""
    return "#" + raw



## Случайный свободный код друга. Проверяем занятость по player_profiles,
## чтобы два игрока не получили один и тот же номер.

def generate_friend_code() -> str:
    for _ in range(24):
        candidate = "#" + str(secrets.randbelow(100_000_000)).zfill(8)
        try:
            taken = _exec(
                "SELECT 1 FROM player_profiles WHERE friend_code = %s LIMIT 1",
                (candidate,),
                "one",
            )
        except Exception as exc:
            slog("ChatStore", f"generate_friend_code L77: {exc}", "WARNING")
            taken = None
        if not taken:
            return candidate
    return "#" + str(secrets.randbelow(100_000_000)).zfill(8)



def _pg_dsn() -> str:
    return (os.environ.get("CHAT_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip()



def _init_db() -> None:
    global _PG_CONN, _SQLITE_CONN, _MODE
    if _MODE:
        return
    dsn = _pg_dsn()
    if dsn:
        try:
            import psycopg2  # type: ignore

            _PG_CONN = psycopg2.connect(dsn)
            _PG_CONN.autocommit = True
            with _PG_CONN.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS friend_messages (
                        id BIGSERIAL PRIMARY KEY,
                        chat_id VARCHAR(160) NOT NULL,
                        from_uid VARCHAR(80) NOT NULL,
                        to_uid VARCHAR(80) NOT NULL,
                        from_nick VARCHAR(80) NOT NULL DEFAULT '',
                        text TEXT NOT NULL,
                        created_at BIGINT NOT NULL,
                        is_read BOOLEAN NOT NULL DEFAULT FALSE
                    );
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_fm_chat_id ON friend_messages (chat_id, id DESC);"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_fm_to_read ON friend_messages (to_uid, is_read);"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_fm_from ON friend_messages (from_uid, id DESC);"
                )
            _MODE = "postgres"
            return
        except Exception as exc:
            slog("ChatStore", f"_init_db L840: {exc}", "WARNING")
            slog("ChatStore", f"PostgreSQL недоступен ({exc}), переключаемся на SQLite", "WARNING")

    db_path = os.environ.get(
        "CHAT_SQLITE_PATH",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "chat_history.db"),
    )
    _SQLITE_CONN = sqlite3.connect(db_path, check_same_thread=False)
    _SQLITE_CONN.row_factory = sqlite3.Row
    with _SQLITE_CONN:
        _SQLITE_CONN.execute(
            """
            CREATE TABLE IF NOT EXISTS friend_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                from_uid TEXT NOT NULL,
                to_uid TEXT NOT NULL,
                from_nick TEXT NOT NULL DEFAULT '',
                text TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                is_read INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        _SQLITE_CONN.execute(
            "CREATE INDEX IF NOT EXISTS idx_fm_chat_id ON friend_messages (chat_id, id DESC);"
        )
        _SQLITE_CONN.execute(
            "CREATE INDEX IF NOT EXISTS idx_fm_to_read ON friend_messages (to_uid, is_read);"
        )
        _SQLITE_CONN.execute(
            "CREATE INDEX IF NOT EXISTS idx_fm_from ON friend_messages (from_uid, id DESC);"
        )
    _MODE = "sqlite"



def _q(sql: str) -> str:
    return sql if _MODE == "postgres" else sql.replace("%s", "?")



def _exec(sql: str, params: tuple = (), fetch: str = "none") -> Any:
    q = _q(sql)
    if _MODE == "postgres":
        with _PG_CONN.cursor() as cur:
            cur.execute(q, params)
            if fetch == "one":
                return cur.fetchone()
            if fetch == "all":
                return cur.fetchall()
            return None
    else:
        assert _SQLITE_CONN is not None
        cur = _SQLITE_CONN.execute(q, params)
        if fetch == "one":
            return cur.fetchone()
        if fetch == "all":
            return cur.fetchall()
        return None



def _commit() -> None:
    if getattr(_CLAN_TX, "active", False):
        return
    if _MODE == "postgres":
        _PG_CONN.commit()
    else:
        assert _SQLITE_CONN is not None
        try:
            _SQLITE_CONN.commit()
        except sqlite3.OperationalError:
            # «no transaction is active» — коммитить нечего, это не ошибка.
            pass



def _sqlite_add_column(table: str, column: str, ddl: str) -> None:
    assert _SQLITE_CONN is not None
    rows = _SQLITE_CONN.execute("PRAGMA table_info(%s)" % table).fetchall()
    if column not in {str(row[1]) for row in rows}:
        _SQLITE_CONN.execute("ALTER TABLE %s ADD COLUMN %s" % (table, ddl))



def ensure_game_tables() -> None:
    """Создаёт все таблицы игровых данных, которые обслуживает модуль."""
    _init_db()
    _ensure_player_profiles()
    _ensure_session_table()
    _ensure_promo_tables()
    _ensure_referral_tables()
    _ensure_referral_reward_table()
    _ensure_clan_tables()
    _ensure_leaderboard_table()
    _ensure_analytics_table()
