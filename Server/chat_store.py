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
from typing import Any

MAX_MESSAGE_LEN = 400
DEFAULT_MESSAGES_LIMIT = 50
DEFAULT_CONVERSATIONS_LIMIT = 20

_LOCK = threading.Lock()
_PG_CONN: Any = None
_SQLITE_CONN: sqlite3.Connection | None = None
_MODE: str = ""  # "postgres" | "sqlite"


def make_chat_id(uid_a: str, uid_b: str) -> str:
    a, b = str(uid_a).strip(), str(uid_b).strip()
    return f"{a}__{b}" if a <= b else f"{b}__{a}"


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
            print(f"[ChatStore] PostgreSQL недоступен ({exc}), переключаемся на SQLite")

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


def send_message(from_uid: str, to_uid: str, text: str, from_nick: str = "") -> dict[str, Any]:
    from_uid = str(from_uid or "").strip()
    to_uid = str(to_uid or "").strip()
    clean_text = str(text or "").strip()[:MAX_MESSAGE_LEN]
    clean_nick = str(from_nick or "").strip()[:64]
    if not from_uid or not to_uid or from_uid == to_uid:
        raise ValueError("invalid_participants")
    if not clean_text:
        raise ValueError("empty_message")

    chat_id = make_chat_id(from_uid, to_uid)
    now = int(time.time())

    with _LOCK:
        _init_db()
        if _MODE == "postgres":
            with _PG_CONN.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO friend_messages (chat_id, from_uid, to_uid, from_nick, text, created_at, is_read)
                    VALUES (%s, %s, %s, %s, %s, %s, FALSE)
                    RETURNING id;
                    """,
                    (chat_id, from_uid, to_uid, clean_nick, clean_text, now),
                )
                msg_id = int(cur.fetchone()[0])
        else:
            assert _SQLITE_CONN is not None
            with _SQLITE_CONN:
                cur = _SQLITE_CONN.execute(
                    """
                    INSERT INTO friend_messages (chat_id, from_uid, to_uid, from_nick, text, created_at, is_read)
                    VALUES (?, ?, ?, ?, ?, ?, 0);
                    """,
                    (chat_id, from_uid, to_uid, clean_nick, clean_text, now),
                )
                msg_id = int(cur.lastrowid or 0)

    return {
        "id": msg_id,
        "chat_id": chat_id,
        "from_uid": from_uid,
        "to_uid": to_uid,
        "from_nick": clean_nick,
        "text": clean_text,
        "created_at": now,
        "is_read": False,
    }


def get_messages(uid: str, peer_uid: str, limit: int = DEFAULT_MESSAGES_LIMIT) -> list[dict[str, Any]]:
    uid = str(uid or "").strip()
    peer_uid = str(peer_uid or "").strip()
    if not uid or not peer_uid:
        return []
    safe_limit = max(1, min(100, int(limit or DEFAULT_MESSAGES_LIMIT)))
    chat_id = make_chat_id(uid, peer_uid)

    with _LOCK:
        _init_db()
        if _MODE == "postgres":
            with _PG_CONN.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, chat_id, from_uid, to_uid, from_nick, text, created_at, is_read
                    FROM friend_messages
                    WHERE chat_id = %s
                    ORDER BY id DESC
                    LIMIT %s;
                    """,
                    (chat_id, safe_limit),
                )
                rows = cur.fetchall()
            items = [
                {
                    "id": int(r[0]),
                    "chat_id": str(r[1]),
                    "from_uid": str(r[2]),
                    "to_uid": str(r[3]),
                    "from_nick": str(r[4]),
                    "text": str(r[5]),
                    "created_at": int(r[6]),
                    "is_read": bool(r[7]),
                }
                for r in rows
            ]
        else:
            assert _SQLITE_CONN is not None
            rows = _SQLITE_CONN.execute(
                """
                SELECT id, chat_id, from_uid, to_uid, from_nick, text, created_at, is_read
                FROM friend_messages
                WHERE chat_id = ?
                ORDER BY id DESC
                LIMIT ?;
                """,
                (chat_id, safe_limit),
            ).fetchall()
            items = [
                {
                    "id": int(r["id"]),
                    "chat_id": str(r["chat_id"]),
                    "from_uid": str(r["from_uid"]),
                    "to_uid": str(r["to_uid"]),
                    "from_nick": str(r["from_nick"]),
                    "text": str(r["text"]),
                    "created_at": int(r["created_at"]),
                    "is_read": bool(r["is_read"]),
                }
                for r in rows
            ]
    items.reverse()
    return items


def mark_read(uid: str, peer_uid: str) -> int:
    uid = str(uid or "").strip()
    peer_uid = str(peer_uid or "").strip()
    if not uid or not peer_uid:
        return 0
    chat_id = make_chat_id(uid, peer_uid)
    with _LOCK:
        _init_db()
        if _MODE == "postgres":
            with _PG_CONN.cursor() as cur:
                cur.execute(
                    """
                    UPDATE friend_messages
                    SET is_read = TRUE
                    WHERE chat_id = %s AND to_uid = %s AND is_read = FALSE;
                    """,
                    (chat_id, uid),
                )
                return int(cur.rowcount or 0)
        else:
            assert _SQLITE_CONN is not None
            with _SQLITE_CONN:
                cur = _SQLITE_CONN.execute(
                    """
                    UPDATE friend_messages
                    SET is_read = 1
                    WHERE chat_id = ? AND to_uid = ? AND is_read = 0;
                    """,
                    (chat_id, uid),
                )
                return int(cur.rowcount or 0)


def get_conversations(uid: str, limit: int = DEFAULT_CONVERSATIONS_LIMIT) -> list[dict[str, Any]]:
    uid = str(uid or "").strip()
    if not uid:
        return []
    safe_limit = max(1, min(50, int(limit or DEFAULT_CONVERSATIONS_LIMIT)))
    with _LOCK:
        _init_db()
        if _MODE == "postgres":
            with _PG_CONN.cursor() as cur:
                cur.execute(
                    """
                    SELECT m.chat_id,
                           CASE WHEN m.from_uid = %s THEN m.to_uid ELSE m.from_uid END AS peer_uid,
                           m.text,
                           m.created_at,
                           m.from_uid,
                           (SELECT COUNT(*) FROM friend_messages u
                            WHERE u.chat_id = m.chat_id AND u.to_uid = %s AND u.is_read = FALSE) AS unread
                    FROM friend_messages m
                    INNER JOIN (
                        SELECT chat_id, MAX(id) AS max_id
                        FROM friend_messages
                        WHERE from_uid = %s OR to_uid = %s
                        GROUP BY chat_id
                    ) latest ON m.id = latest.max_id
                    ORDER BY m.id DESC
                    LIMIT %s;
                    """,
                    (uid, uid, uid, uid, safe_limit),
                )
                rows = cur.fetchall()
            return [
                {
                    "chat_id": str(r[0]),
                    "peer_uid": str(r[1]),
                    "last_text": str(r[2]),
                    "last_ts": int(r[3]),
                    "last_from_uid": str(r[4]),
                    "unread": int(r[5]),
                }
                for r in rows
            ]
        else:
            assert _SQLITE_CONN is not None
            rows = _SQLITE_CONN.execute(
                """
                SELECT m.chat_id,
                       CASE WHEN m.from_uid = ? THEN m.to_uid ELSE m.from_uid END AS peer_uid,
                       m.text,
                       m.created_at,
                       m.from_uid,
                       (SELECT COUNT(*) FROM friend_messages u
                        WHERE u.chat_id = m.chat_id AND u.to_uid = ? AND u.is_read = 0) AS unread
                FROM friend_messages m
                INNER JOIN (
                    SELECT chat_id, MAX(id) AS max_id
                    FROM friend_messages
                    WHERE from_uid = ? OR to_uid = ?
                    GROUP BY chat_id
                ) latest ON m.id = latest.max_id
                ORDER BY m.id DESC
                LIMIT ?;
                """,
                (uid, uid, uid, uid, safe_limit),
            ).fetchall()
            return [
                {
                    "chat_id": str(r["chat_id"]),
                    "peer_uid": str(r["peer_uid"]),
                    "last_text": str(r["text"]),
                    "last_ts": int(r["created_at"]),
                    "last_from_uid": str(r["from_uid"]),
                    "unread": int(r["unread"]),
                }
                for r in rows
            ]
