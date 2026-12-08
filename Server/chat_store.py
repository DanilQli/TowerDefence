"""
Server/chat_store.py — Постоянное хранилище чатов между друзьями.

Хранит историю переписок НАВСЕГДА (никогда не удаляет сообщения).
Поддерживает:
  - PostgreSQL на AlwaysData (если задана переменная CHAT_DATABASE_URL или DATABASE_URL)
  - SQLite fallback (chat_history.db рядом с сервером) для локальной разработки.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import time
from typing import Any

MAX_MESSAGE_LEN = 400
DEFAULT_MESSAGES_LIMIT = 50
DEFAULT_CONVERSATIONS_LIMIT = 20

_LOCK = threading.RLock()
_CLAN_TX = threading.local()
_PG_CONN: Any = None
_SQLITE_CONN: sqlite3.Connection | None = None
_MODE: str = ""  # "postgres" | "sqlite"
# Схема проверяется один раз на процесс: иначе каждый запрос к API делал бы
# десяток CREATE TABLE IF NOT EXISTS, а это десяток круглых поездок к БД.
_SCHEMA_READY: set[str] = set()


def _schema_ready(name: str) -> bool:
    return name in _SCHEMA_READY


def _mark_schema_ready(name: str) -> None:
    _SCHEMA_READY.add(name)


def make_chat_id(uid_a: str, uid_b: str) -> str:
    a, b = str(uid_a).strip(), str(uid_b).strip()
    return f"{a}__{b}" if a <= b else f"{b}__{a}"


# --------------------------------------------------------------- профиль ----
# Ник — единственный источник правды в player_profiles. В таблицах переписки,
# заявок, подарков и кланов он лежит как быстрый кэш для сортировок и выдачи
# без джойнов, но при смене ника кэш обновляется (см. _propagate_nick), а при
# чтении ник всё равно перекрывается актуальным значением (_current_nicks).
# Поэтому смена ника сразу видна везде, включая старую переписку.

def _ensure_profile_row(uid: str, nick: str = "", now: int | None = None) -> None:
    """Гарантирует строку профиля: на неё ссылаются внешние ключи."""
    uid = str(uid or "").strip()
    if not uid:
        return
    _init_db()
    if _MODE != "postgres":
        # В SQLite (локальная разработка) внешних ключей нет, а лишний INSERT
        # внутри открытой транзакции ломает конкурентные тесты.
        return
    _ensure_progress_tables()
    ts = int(time.time() if now is None else now)
    _exec(
        "INSERT INTO player_profiles(uid, nick, avatar_id, cosmetic_frame, cosmetic_title, "
        "cosmetic_banner, friend_code, rating, created_at, last_online) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (uid) DO NOTHING",
        (uid, str(nick or "")[:64], 1, "frame_default", "", "banner_default", "", 0, ts, ts),
    )
    _commit()


def _ensure_profiles(*uids: str) -> None:
    for uid in uids:
        _ensure_profile_row(str(uid or "").strip())


def _current_nicks(uids) -> dict[str, str]:
    """Актуальные ники для набора uid (пустые/несуществующие пропускаем)."""
    ids = sorted({str(u).strip() for u in uids if str(u or "").strip()})
    if not ids:
        return {}
    _init_db()
    _ensure_progress_tables()
    placeholders = ",".join(["%s"] * len(ids))
    rows = _exec(
        f"SELECT uid, nick FROM player_profiles WHERE uid IN ({placeholders})",
        tuple(ids),
        "all",
    ) or []
    return {str(r[0]): str(r[1] or "") for r in rows if str(r[1] or "").strip()}


def _current_profiles(uids) -> dict[str, dict[str, Any]]:
    """Ник + аватар + рамка: чат и список участников рисуют ту же иконку, что и профиль."""
    ids = sorted({str(u).strip() for u in uids if str(u or "").strip()})
    if not ids:
        return {}
    _init_db()
    _ensure_progress_tables()
    placeholders = ",".join(["%s"] * len(ids))
    out: dict[str, dict[str, Any]] = {}
    try:
        rows = _exec(
            f"SELECT uid, nick, avatar_id, cosmetic_frame FROM player_profiles WHERE uid IN ({placeholders})",
            tuple(ids),
            "all",
        ) or []
    except Exception:
        rows = []
    for r in rows:
        out[str(r[0])] = {
            "nick": str(r[1] or ""),
            "avatar_id": int(r[2] or 1),
            "cosmetic_frame": str(r[3] or "frame_default"),
        }
    return out


def _apply_profiles(items: list[dict[str, Any]], id_key: str = "uid", nick_key: str = "nick") -> list[dict[str, Any]]:
    """Подставляет актуальные ник, аватар и рамку вместо сохранённых в клане."""
    if not items:
        return items
    profiles = _current_profiles([str(i.get(id_key, "")) for i in items])
    for item in items:
        # Поля аватара есть всегда: клиент не должен проверять их наличие.
        item.setdefault("avatar_id", 1)
        item.setdefault("cosmetic_frame", "frame_default")
        prof = profiles.get(str(item.get(id_key, "")))
        if not prof:
            continue
        if prof.get("nick"):
            item[nick_key] = prof["nick"]
        item["avatar_id"] = int(prof.get("avatar_id", 1) or 1)
        item["cosmetic_frame"] = str(prof.get("cosmetic_frame", "frame_default") or "frame_default")
    return items


# Таблицы, где ник хранится кэшем рядом с uid.
NICK_MIRRORS = (
    ("friend_messages", "from_uid", "from_nick"),
    ("friend_requests", "from_uid", "from_nick"),
    ("friend_gifts", "from_uid", "from_nick"),
    ("duel_invites_db", "from_uid", "from_nick"),
    ("clan_messages", "from_uid", "from_nick"),
    ("clan_members", "uid", "nick"),
    ("clan_card_requests", "uid", "nick"),
    ("referral_progress", "uid", "nick"),
    ("referrals", "invitee_uid", "invitee_nick"),
)


def _propagate_nick(uid: str, nick: str) -> None:
    """Смена ника должна сразу отражаться в кэшах: игрок видит свой новый ник
    и в старой переписке, и в заявках, и в списке клана."""
    uid = str(uid or "").strip()
    nick = str(nick or "").strip()[:64]
    if not uid or not nick:
        return
    for table, id_col, nick_col in NICK_MIRRORS:
        try:
            _exec(f"UPDATE {table} SET {nick_col}=%s WHERE {id_col}=%s", (nick, uid))
        except Exception:
            # Таблицы может не быть в старой базе — это не повод падать.
            continue
    _commit()


def _apply_current_nicks(items: list[dict[str, Any]], id_key: str, nick_key: str) -> list[dict[str, Any]]:
    """Перекрыть сохранённый ник актуальным из профиля."""
    if not items:
        return items
    nicks = _current_nicks([str(i.get(id_key, "")) for i in items])
    for item in items:
        current = nicks.get(str(item.get(id_key, "")))
        if current:
            item[nick_key] = current
    return items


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
    # Профили нужны и для внешних ключей, и для актуальных ников.
    _ensure_profile_row(from_uid, clean_nick)
    _ensure_profile_row(to_uid)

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
    # Ник мог измениться после отправки — показываем актуальный.
    items = _apply_current_nicks(items, "from_uid", "from_nick")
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


def _ensure_promo_tables() -> None:
    if _schema_ready("promo"):
        return
    _init_db()
    if _MODE == "postgres":
        with _PG_CONN.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS promo_codes (
                    code TEXT PRIMARY KEY,
                    reward_gold INTEGER NOT NULL DEFAULT 0,
                    reward_diamonds INTEGER NOT NULL DEFAULT 0,
                    reward_cards TEXT NOT NULL DEFAULT '{}',
                    reward_cosmetics TEXT NOT NULL DEFAULT '[]',
                    expires_at BIGINT NOT NULL DEFAULT 0,
                    max_uses INTEGER NOT NULL DEFAULT 0,
                    uses_count INTEGER NOT NULL DEFAULT 0,
                    active BOOLEAN NOT NULL DEFAULT TRUE
                );
                ALTER TABLE promo_codes ADD COLUMN IF NOT EXISTS reward_cosmetics TEXT NOT NULL DEFAULT '[]';
                CREATE TABLE IF NOT EXISTS promo_redemptions (
                    code TEXT NOT NULL,
                    uid TEXT NOT NULL,
                    redeemed_at BIGINT NOT NULL,
                    PRIMARY KEY (code, uid)
                );
                """
            )
        _PG_CONN.commit()
    else:
        assert _SQLITE_CONN is not None
        _SQLITE_CONN.executescript(
            """
            CREATE TABLE IF NOT EXISTS promo_codes (
                code TEXT PRIMARY KEY,
                reward_gold INTEGER NOT NULL DEFAULT 0,
                reward_diamonds INTEGER NOT NULL DEFAULT 0,
                reward_cards TEXT NOT NULL DEFAULT '{}',
                reward_cosmetics TEXT NOT NULL DEFAULT '[]',
                expires_at INTEGER NOT NULL DEFAULT 0,
                max_uses INTEGER NOT NULL DEFAULT 0,
                uses_count INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS promo_redemptions (
                code TEXT NOT NULL,
                uid TEXT NOT NULL,
                redeemed_at INTEGER NOT NULL,
                PRIMARY KEY (code, uid)
            );
            """
        )
        columns = {str(row[1]) for row in _SQLITE_CONN.execute("PRAGMA table_info(promo_codes)").fetchall()}
        if "reward_cosmetics" not in columns:
            _SQLITE_CONN.execute("ALTER TABLE promo_codes ADD COLUMN reward_cosmetics TEXT NOT NULL DEFAULT '[]'")
        _commit()
    _mark_schema_ready("promo")


def redeem_promo_code(uid: str, code: str) -> tuple[bool, str, dict[str, Any]]:
    """Atomically reserve one redemption. Reward delivery still needs a durable outbox."""
    import json
    uid = str(uid or "").strip()
    code = str(code or "").strip().upper()
    if not uid or not code:
        return False, "invalid_request", {}
    now = int(time.time())
    with _LOCK:
        _ensure_promo_tables()
        # На promo_redemptions.uid висит внешний ключ на профиль.
        _ensure_profile_row(uid)
        conn = _PG_CONN if _MODE == "postgres" else _SQLITE_CONN
        assert conn is not None
        is_pg = _MODE == "postgres"
        if is_pg:
            conn.autocommit = False
        else:
            conn.execute("BEGIN IMMEDIATE")
        try:
            sql = "SELECT reward_gold,reward_diamonds,reward_cards,reward_cosmetics,expires_at,max_uses,uses_count,active FROM promo_codes WHERE code = %s" + (" FOR UPDATE" if is_pg else "")
            row = _exec(sql, (code,), "one")
            if not row:
                conn.rollback()
                return False, "not_found", {}
            gold, diamonds, cards_raw, cosmetics_raw, expires_at, max_uses, uses_count, active = row
            if not bool(active):
                conn.rollback()
                return False, "inactive", {}
            if int(expires_at or 0) > 0 and now >= int(expires_at):
                conn.rollback()
                return False, "expired", {}
            if _exec("SELECT 1 FROM promo_redemptions WHERE code = %s AND uid = %s", (code, uid), "one"):
                conn.rollback()
                return False, "already_redeemed", {}
            if int(max_uses or 0) > 0 and int(uses_count) >= int(max_uses):
                conn.rollback()
                return False, "limit_reached", {}
            try:
                cards = json.loads(str(cards_raw or "{}"))
                cosmetics = json.loads(str(cosmetics_raw or "[]"))
            except (ValueError, TypeError):
                conn.rollback()
                return False, "invalid_reward", {}
            if not isinstance(cards, dict) or not isinstance(cosmetics, list):
                conn.rollback()
                return False, "invalid_reward", {}
            _exec("INSERT INTO promo_redemptions (code, uid, redeemed_at) VALUES (%s,%s,%s)", (code, uid, now))
            # uses_count — производное от promo_redemptions: пересчитываем, чтобы
            # счётчик не мог разойтись с историей использования кодов.
            _exec("UPDATE promo_codes SET uses_count=(SELECT COUNT(*) FROM promo_redemptions WHERE code = %s) WHERE code = %s", (code, code))
            conn.commit()
            return True, "ok", {"code": code, "reward_gold": int(gold), "reward_diamonds": int(diamonds), "reward_cards": cards, "reward_cosmetics": cosmetics}
        except Exception:
            conn.rollback()
            raise
        finally:
            if is_pg:
                conn.autocommit = True


def _ensure_referral_tables() -> None:
    if _schema_ready("referral"):
        return
    _init_db()
    if _MODE == "postgres":
        with _PG_CONN.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS referrals (
                    invitee_uid TEXT PRIMARY KEY,
                    inviter_uid TEXT NOT NULL,
                    invitee_nick TEXT NOT NULL DEFAULT 'Player',
                    created_at BIGINT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_referrals_inviter ON referrals (inviter_uid);
                CREATE TABLE IF NOT EXISTS referral_progress (
                    uid TEXT PRIMARY KEY,
                    nick TEXT NOT NULL DEFAULT 'Player',
                    campaign_3stars INTEGER NOT NULL DEFAULT 0,
                    glory_level INTEGER NOT NULL DEFAULT 1,
                    pvp_wins INTEGER NOT NULL DEFAULT 0,
                    updated_at BIGINT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS referral_claims (
                    inviter_uid TEXT NOT NULL,
                    invitee_uid TEXT NOT NULL,
                    milestone_id TEXT NOT NULL,
                    claimed_at BIGINT NOT NULL,
                    PRIMARY KEY (inviter_uid, invitee_uid, milestone_id)
                );
                """
            )
        _PG_CONN.commit()
    else:
        assert _SQLITE_CONN is not None
        _SQLITE_CONN.executescript(
            """
            CREATE TABLE IF NOT EXISTS referrals (
                invitee_uid TEXT PRIMARY KEY,
                inviter_uid TEXT NOT NULL,
                invitee_nick TEXT NOT NULL DEFAULT 'Player',
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_referrals_inviter ON referrals (inviter_uid);
            CREATE TABLE IF NOT EXISTS referral_progress (
                uid TEXT PRIMARY KEY,
                nick TEXT NOT NULL DEFAULT 'Player',
                campaign_3stars INTEGER NOT NULL DEFAULT 0,
                glory_level INTEGER NOT NULL DEFAULT 1,
                pvp_wins INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS referral_claims (
                inviter_uid TEXT NOT NULL,
                invitee_uid TEXT NOT NULL,
                milestone_id TEXT NOT NULL,
                claimed_at INTEGER NOT NULL,
                PRIMARY KEY (inviter_uid, invitee_uid, milestone_id)
            );
            """
        )
        _SQLITE_CONN.commit()
    _mark_schema_ready("referral")


def referral_bind(invitee_uid: str, inviter_uid: str, invitee_nick: str = "Player") -> tuple[bool, str]:
    _ensure_profile_row(str(invitee_uid or "").strip(), str(invitee_nick or ""))
    _ensure_profile_row(str(inviter_uid or "").strip())
    invitee_uid = str(invitee_uid or "").strip()
    inviter_uid = str(inviter_uid or "").strip()
    invitee_nick = str(invitee_nick or "Player").strip()[:32] or "Player"
    if not invitee_uid or not inviter_uid:
        return False, "invalid_request"
    if invitee_uid == inviter_uid:
        return False, "self_referral"
    now = int(time.time())
    with _LOCK:
        _ensure_referral_tables()
        if _MODE == "postgres":
            with _PG_CONN.cursor() as cur:
                cur.execute("SELECT 1 FROM referrals WHERE invitee_uid = %s", (invitee_uid,))
                if cur.fetchone():
                    return False, "already_bound"
                cur.execute(
                    "INSERT INTO referrals (invitee_uid, inviter_uid, invitee_nick, created_at) VALUES (%s, %s, %s, %s)",
                    (invitee_uid, inviter_uid, invitee_nick, now),
                )
            _PG_CONN.commit()
        else:
            assert _SQLITE_CONN is not None
            if _SQLITE_CONN.execute("SELECT 1 FROM referrals WHERE invitee_uid = ?", (invitee_uid,)).fetchone():
                return False, "already_bound"
            _SQLITE_CONN.execute(
                "INSERT INTO referrals (invitee_uid, inviter_uid, invitee_nick, created_at) VALUES (?, ?, ?, ?)",
                (invitee_uid, inviter_uid, invitee_nick, now),
            )
            _SQLITE_CONN.commit()
        _pay_referral_starter_bonus(invitee_uid)
    return True, "ok"


def referral_sync(uid: str, nick: str, campaign_3stars: int, glory_level: int, pvp_wins: int) -> None:
    uid = str(uid or "").strip()
    if not uid:
        return
    nick = str(nick or "Player").strip()[:32] or "Player"
    _ensure_profile_row(uid, nick)
    now = int(time.time())
    with _LOCK:
        _ensure_referral_tables()
        if _MODE == "postgres":
            with _PG_CONN.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO referral_progress (uid, nick, campaign_3stars, glory_level, pvp_wins, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (uid) DO UPDATE SET
                        nick = EXCLUDED.nick,
                        campaign_3stars = GREATEST(referral_progress.campaign_3stars, EXCLUDED.campaign_3stars),
                        glory_level = GREATEST(referral_progress.glory_level, EXCLUDED.glory_level),
                        pvp_wins = GREATEST(referral_progress.pvp_wins, EXCLUDED.pvp_wins),
                        updated_at = EXCLUDED.updated_at
                    """,
                    (uid, nick, int(campaign_3stars), int(glory_level), int(pvp_wins), now),
                )
            _PG_CONN.commit()
        else:
            assert _SQLITE_CONN is not None
            _SQLITE_CONN.execute(
                """
                INSERT INTO referral_progress (uid, nick, campaign_3stars, glory_level, pvp_wins, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(uid) DO UPDATE SET
                    nick = excluded.nick,
                    campaign_3stars = MAX(referral_progress.campaign_3stars, excluded.campaign_3stars),
                    glory_level = MAX(referral_progress.glory_level, excluded.glory_level),
                    pvp_wins = MAX(referral_progress.pvp_wins, excluded.pvp_wins),
                    updated_at = excluded.updated_at
                """,
                (uid, nick, int(campaign_3stars), int(glory_level), int(pvp_wins), now),
            )
            _SQLITE_CONN.commit()


def referral_status(uid: str) -> dict[str, Any]:
    uid = str(uid or "").strip()
    if not uid:
        return {"bound_inviter": "", "friends": [], "main_claimed": False, "glory5_count": 0}
    with _LOCK:
        _ensure_referral_tables()
        if _MODE == "postgres":
            with _PG_CONN.cursor() as cur:
                cur.execute("SELECT inviter_uid FROM referrals WHERE invitee_uid = %s", (uid,))
                b_row = cur.fetchone()
                bound_inviter = str(b_row[0]) if b_row else ""
                cur.execute(
                    """
                    SELECT r.invitee_uid, COALESCE(p.nick, r.invitee_nick),
                           COALESCE(p.campaign_3stars, 0), COALESCE(p.glory_level, 1), COALESCE(p.pvp_wins, 0)
                    FROM referrals r
                    LEFT JOIN referral_progress p ON p.uid = r.invitee_uid
                    WHERE r.inviter_uid = %s
                    ORDER BY r.created_at DESC
                    """,
                    (uid,),
                )
                f_rows = cur.fetchall()
                cur.execute("SELECT invitee_uid, milestone_id FROM referral_claims WHERE inviter_uid = %s", (uid,))
                c_rows = cur.fetchall()
        else:
            assert _SQLITE_CONN is not None
            b_row = _SQLITE_CONN.execute("SELECT inviter_uid FROM referrals WHERE invitee_uid = ?", (uid,)).fetchone()
            bound_inviter = str(b_row[0]) if b_row else ""
            f_rows = _SQLITE_CONN.execute(
                """
                SELECT r.invitee_uid, COALESCE(p.nick, r.invitee_nick),
                       COALESCE(p.campaign_3stars, 0), COALESCE(p.glory_level, 1), COALESCE(p.pvp_wins, 0)
                FROM referrals r
                LEFT JOIN referral_progress p ON p.uid = r.invitee_uid
                WHERE r.inviter_uid = ?
                ORDER BY r.created_at DESC
                """,
                (uid,),
            ).fetchall()
            c_rows = _SQLITE_CONN.execute(
                "SELECT invitee_uid, milestone_id FROM referral_claims WHERE inviter_uid = ?", (uid,)
            ).fetchall()

        claimed_map: dict[str, list[str]] = {}
        main_claimed = False
        for inv_id, mid in c_rows:
            if str(inv_id) == "__MAIN__" and str(mid) == "main_10":
                main_claimed = True
            else:
                claimed_map.setdefault(str(inv_id), []).append(str(mid))

        friends = []
        glory5_count = 0
        for fuid, nick, c3, gl, pw in f_rows:
            c3_i, gl_i, pw_i = int(c3 or 0), int(gl or 1), int(pw or 0)
            if gl_i >= 5:
                glory5_count += 1
            friends.append({
                "uid": str(fuid),
                "nick": str(nick or "Player"),
                "campaign_3stars": c3_i,
                "glory_level": gl_i,
                "pvp_wins": pw_i,
                "claimed": claimed_map.get(str(fuid), []),
            })
        return {
            "bound_inviter": bound_inviter,
            "friends": friends,
            "main_claimed": main_claimed,
            "glory5_count": glory5_count,
        }


# Награды за задания друга. Раньше /api/referral/claim только фиксировал факт
# получения, а «награду» рисовал клиент у себя локально — при следующей
# синхронизации кошелька с сервером она исчезала. Теперь платит сервер, и
# выплата идемпотентна: строку в referral_claims вставляет только первый вызов.
REFERRAL_REWARDS: dict[str, dict[str, Any]] = {
    "m1": {"diamonds": 5},
    "m2": {"bank": ("common", 10)},
    "m3": {"diamonds": 5},
    "m4": {"gold": 1000},
    "m5": {"diamonds": 10},
    "main_10": {"bank": ("legendary", 10)},
}


def _ensure_reward_tables() -> None:
    if _schema_ready("reward"):
        return
    _exec("CREATE TABLE IF NOT EXISTS reward_wallets (uid TEXT PRIMARY KEY, gold BIGINT NOT NULL DEFAULT 0, diamonds BIGINT NOT NULL DEFAULT 0, revision BIGINT NOT NULL DEFAULT 0)")
    _exec("CREATE TABLE IF NOT EXISTS economy_card_bank (uid TEXT NOT NULL, rarity TEXT NOT NULL, amount BIGINT NOT NULL DEFAULT 0, PRIMARY KEY (uid,rarity))")
    _commit()
    _mark_schema_ready("reward")


REFERRAL_STARTER_BONUS: dict[str, Any] = {"gold": 500, "diamonds": 10, "common": 5, "rare": 1}


def _pay_referral_starter_bonus(invitee_uid: str) -> None:
    """Бонус приглашённому за ввод кода: монеты, алмазы и карты.

    Раньше это начислял только клиент — и писал в несуществующие ключи, так что
    бонус не приходил вообще. Теперь платит сервер, один раз на привязку.
    """
    _ensure_reward_tables()
    _exec(
        "INSERT INTO reward_wallets(uid,gold,diamonds,revision) VALUES (%s,%s,%s,1) "
        "ON CONFLICT(uid) DO UPDATE SET gold=reward_wallets.gold+excluded.gold, "
        "diamonds=reward_wallets.diamonds+excluded.diamonds, revision=reward_wallets.revision+1",
        (invitee_uid, int(REFERRAL_STARTER_BONUS["gold"]), int(REFERRAL_STARTER_BONUS["diamonds"])),
    )
    for rarity, amount in (("common", int(REFERRAL_STARTER_BONUS["common"])), ("rare", int(REFERRAL_STARTER_BONUS["rare"]))):
        _exec(
            "INSERT INTO economy_card_bank(uid,rarity,amount) VALUES (%s,%s,%s) "
            "ON CONFLICT(uid,rarity) DO UPDATE SET amount=economy_card_bank.amount+excluded.amount",
            (invitee_uid, rarity, amount),
        )
    _commit()


def referral_reward(milestone_id: str) -> dict[str, int]:
    """Что платит сервер за конкретную веху (нули для неизвестных)."""
    r = REFERRAL_REWARDS.get(str(milestone_id or "").strip(), {})
    return {"gold": int(r.get("gold", 0)), "diamonds": int(r.get("diamonds", 0)), "cards": int(r["bank"][1]) if "bank" in r else 0}


def _pay_referral_reward(inviter_uid: str, milestone_id: str) -> dict[str, Any]:
    r = REFERRAL_REWARDS.get(str(milestone_id or "").strip())
    if not r:
        return {"gold": 0, "diamonds": 0, "cards": 0}
    gold = int(r.get("gold", 0))
    diamonds = int(r.get("diamonds", 0))
    if gold or diamonds:
        _exec(
            "INSERT INTO reward_wallets(uid,gold,diamonds,revision) VALUES (%s,%s,%s,1) "
            "ON CONFLICT(uid) DO UPDATE SET gold=reward_wallets.gold+excluded.gold, "
            "diamonds=reward_wallets.diamonds+excluded.diamonds, revision=reward_wallets.revision+1",
            (inviter_uid, gold, diamonds),
        )
    cards = 0
    if "bank" in r:
        rarity, cards = r["bank"][0], int(r["bank"][1])
        _exec(
            "INSERT INTO economy_card_bank(uid,rarity,amount) VALUES (%s,%s,%s) "
            "ON CONFLICT(uid,rarity) DO UPDATE SET amount=economy_card_bank.amount+excluded.amount",
            (inviter_uid, rarity, cards),
        )
    return {"gold": gold, "diamonds": diamonds, "cards": cards}


def referral_claim(inviter_uid: str, invitee_uid: str, milestone_id: str) -> tuple[bool, str]:
    _ensure_profile_row(str(inviter_uid or "").strip())
    inviter_uid = str(inviter_uid or "").strip()
    invitee_uid = str(invitee_uid or "").strip()
    milestone_id = str(milestone_id or "").strip()
    if not inviter_uid or not invitee_uid or not milestone_id:
        return False, "invalid_request"
    st = referral_status(inviter_uid)
    if invitee_uid == "__MAIN__" and milestone_id == "main_10":
        if st["main_claimed"]:
            return False, "already_claimed"
        if int(st["glory5_count"]) < 10:
            return False, "not_ready"
    else:
        target = None
        for f in st["friends"]:
            if f["uid"] == invitee_uid:
                target = f
                break
        if target is None:
            return False, "not_found"
        if milestone_id in target["claimed"]:
            return False, "already_claimed"
        ready = (
            (milestone_id == "m1" and target["campaign_3stars"] >= 3)
            or (milestone_id == "m2" and target["glory_level"] >= 3)
            or (milestone_id == "m3" and target["glory_level"] >= 5)
            or (milestone_id == "m4" and target["pvp_wins"] >= 5)
            or (milestone_id == "m5" and target["glory_level"] >= 10)
        )
        if not ready:
            return False, "not_ready"

    now = int(time.time())
    with _LOCK:
        _ensure_referral_tables()
        _ensure_reward_tables()
        if _MODE == "postgres":
            with _PG_CONN.cursor() as cur:
                cur.execute(
                    "INSERT INTO referral_claims (inviter_uid, invitee_uid, milestone_id, claimed_at) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (inviter_uid, invitee_uid, milestone_id, now),
                )
                granted = cur.rowcount > 0
            _PG_CONN.commit()
        else:
            assert _SQLITE_CONN is not None
            cur = _SQLITE_CONN.execute(
                "INSERT OR IGNORE INTO referral_claims (inviter_uid, invitee_uid, milestone_id, claimed_at) VALUES (?, ?, ?, ?)",
                (inviter_uid, invitee_uid, milestone_id, now),
            )
            granted = cur.rowcount > 0
            _SQLITE_CONN.commit()
        # Платим только за реально новую строку: повторный запрос денег не даёт.
        if granted:
            _pay_referral_reward(inviter_uid, milestone_id)
            _commit()
    return True, "ok"


# ------------------------------------------------------------------ подарки --
# Ежедневные подарки раньше жили только в локальном сейве: переустановка игры
# или второе устройство сбрасывали серию, а «получено сегодня» можно было
# обойти. Теперь сервер хранит состояние серии и сам фиксирует факт получения.
DAILY_GIFT_CYCLE = 91


def _ensure_daily_tables() -> None:
    if _schema_ready("daily"):
        return
    _exec(
        "CREATE TABLE IF NOT EXISTS daily_gifts (uid TEXT PRIMARY KEY, claimed_count INTEGER NOT NULL DEFAULT 0, "
        "last_claim_utc_day BIGINT NOT NULL DEFAULT -1, total_claims INTEGER NOT NULL DEFAULT 0, "
        "cycles_completed INTEGER NOT NULL DEFAULT 0, streak_lost_from INTEGER NOT NULL DEFAULT 0, "
        "updated_at BIGINT NOT NULL DEFAULT 0)"
    )
    _commit()
    _mark_schema_ready("daily")


def _utc_day_now() -> int:
    return int(time.time() // 86400)


def _daily_state_row(uid: str) -> tuple:
    _ensure_daily_tables()
    _ensure_profile_row(uid)
    row = _exec(
        "SELECT claimed_count,last_claim_utc_day,total_claims,cycles_completed,streak_lost_from "
        "FROM daily_gifts WHERE uid=%s", (uid,), "one",
    )
    if not row:
        _exec(
            "INSERT INTO daily_gifts(uid,claimed_count,last_claim_utc_day,total_claims,cycles_completed,streak_lost_from,updated_at) "
            "VALUES (%s,0,-1,0,0,0,%s) ON CONFLICT(uid) DO NOTHING", (uid, int(time.time())),
        )
        _commit()
        row = (0, -1, 0, 0, 0)
    return tuple(int(v) for v in row)


def daily_state(uid: str) -> dict[str, Any]:
    """Состояние серии ежедневных подарков на сервере."""
    uid = str(uid or "").strip()
    if not uid:
        return {}
    with _LOCK:
        claimed, last_day, total, cycles, lost_from = _daily_state_row(uid)
    today = _utc_day_now()
    return {
        "claimed_count": claimed,
        "last_claim_utc_day": last_day,
        "total_claims": total,
        "cycles_completed": cycles,
        "streak_lost_from": lost_from,
        "utc_day": today,
        "can_claim": last_day != today,
        "next_day": (claimed % DAILY_GIFT_CYCLE) + 1,
    }


def daily_claim(uid: str, expect_day: int = -1, now_day: int = -1) -> tuple[bool, str, dict[str, Any]]:
    """Фиксирует получение подарка за сегодня. Ровно один раз в сутки (UTC)."""
    uid = str(uid or "").strip()
    if not uid:
        return False, "invalid_request", {}
    today = _utc_day_now() if now_day < 0 else int(now_day)
    _ensure_profile_row(uid)
    with _LOCK:
        claimed, last_day, total, cycles, _lost = _daily_state_row(uid)
        if last_day == today:
            return False, "already_claimed_today", daily_state(uid)
        next_day = (claimed % DAILY_GIFT_CYCLE) + 1
        if expect_day >= 0 and int(expect_day) != next_day:
            return False, "day_mismatch", daily_state(uid)
        claimed += 1
        total += 1
        if claimed % DAILY_GIFT_CYCLE == 0:
            cycles += 1
        _exec(
            "UPDATE daily_gifts SET claimed_count=%s,last_claim_utc_day=%s,total_claims=%s,"
            "cycles_completed=%s,streak_lost_from=0,updated_at=%s WHERE uid=%s",
            (claimed, today, total, cycles, int(time.time()), uid),
        )
        _commit()
    return True, "ok", daily_state(uid)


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


# ==============================================================================
# КЛАНЫ
#
# Модель повторяет то, что игрок видит в Clash Royale / Rush Royale:
#   clans          — витрина клана: название, символ, описание, тип (открытый /
#                    по заявке / только по приглашению), нужные трофеи, регион;
#   clan_members   — участники: роль (owner/officer/member), трофеи, когда был
#                    в сети в последний раз;
#   clan_requests  — заявки на вступление в клан «по заявке»;
#   clan_invites   — приглашения конкретным игрокам (от офицеров и лидера);
#   clan_messages  — чат клана;
#   clan_card_requests — запросы карт.
#
# Все изменения членства идут через _atomic_clan_mutation: одна транзакция +
# advisory lock, поэтому «лидер вышел и клан остался без лидера» невозможно.
# ==============================================================================

CLAN_TYPES = ("open", "closed", "invite")
CLAN_REGIONS = ("intl", "ru", "eu", "us", "asia")
CLAN_EMBLEMS = (
    "shield", "sword", "crown", "flame", "wolf",
    "dragon", "star", "leaf", "skull", "gem",
    "bear", "lion", "tiger", "boar", "bull",
    "eagle", "raven", "phoenix", "serpent", "kraken",
    "helm", "wizard", "anvil", "bow", "potion",
    "hourglass", "compass", "volcano", "meteor", "mask",
)
CLAN_MAX_MEMBERS = 50
# Пять уровней власти, как в Clash Royale / Rush Royale: чем выше ранг, тем
# больше прав. Хранится строкой в clan_members.role; старые значения
# ('owner'/'officer'/'member') остаются валидными и не требуют миграции.
CLAN_ROLES = ("member", "veteran", "officer", "co_leader", "owner")
CLAN_ROLE_RANK = {role: index for index, role in enumerate(CLAN_ROLES)}
CLAN_ROLE_LABELS = {
    "owner": "Лидер",
    "co_leader": "Заместитель",
    "officer": "Наставник",
    "veteran": "Старший",
    "member": "Участник",
}
# Код приглашения: семь знаков после «#». Алфавит без похожих символов
# (I, O, 0, 1), иначе игроки путают их при вводе с телефона.
CLAN_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CLAN_CODE_LEN = 7
# Сколько карт один участник может отдать в одну заявку. Ограничение серверное:
# клиент присылает только request_id, количество считает база.
CLAN_DONOR_LIMIT_PER_REQUEST = 4
# Сколько последних сообщений клана храним: читаем LIMIT 50, держим запас.
CLAN_MESSAGES_KEEP = 500
# Системные события чата клана: вступления, выходы, повышения.
CLAN_EVENTS = ("join", "leave", "kick", "promote", "demote", "owner", "create")
CLAN_NAME_MIN = 3
CLAN_NAME_MAX = 24
CLAN_DESC_MAX = 200
CLAN_MAX_REQUIRED_TROPHIES = 100000


def _clan_norm_text(value: Any, limit: int) -> str:
    text = str(value if value is not None else "")
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return text[:limit]


def _clan_norm_type(value: Any) -> str:
    text = str(value if value is not None else "").strip().lower()
    return text if text in CLAN_TYPES else "open"


def _clan_norm_region(value: Any) -> str:
    text = str(value if value is not None else "").strip().lower()
    return text if text in CLAN_REGIONS else "intl"


def _clan_norm_emblem(value: Any) -> str:
    text = str(value if value is not None else "").strip().lower()
    return text if text in CLAN_EMBLEMS else "shield"


def _clan_norm_trophies(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(CLAN_MAX_REQUIRED_TROPHIES, number))


def _ensure_clan_tables() -> None:
    if _schema_ready("clan_v2"):
        return
    if getattr(_CLAN_TX, "active", False):
        return
    _init_db()
    if _MODE == "postgres":
        with _PG_CONN.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS clans (
                    id SERIAL PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    owner_uid TEXT NOT NULL,
                    created_at BIGINT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clan_members (
                    clan_id INTEGER NOT NULL,
                    uid TEXT PRIMARY KEY,
                    nick TEXT NOT NULL DEFAULT 'Player',
                    role TEXT NOT NULL DEFAULT 'member',
                    joined_at BIGINT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_clan_members_cid ON clan_members (clan_id);
                CREATE TABLE IF NOT EXISTS clan_messages (
                    id SERIAL PRIMARY KEY,
                    clan_id INTEGER NOT NULL,
                    from_uid TEXT NOT NULL,
                    from_nick TEXT NOT NULL DEFAULT 'Player',
                    text TEXT NOT NULL,
                    created_at BIGINT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_clan_messages_cid ON clan_messages (clan_id, id DESC);
                CREATE TABLE IF NOT EXISTS clan_card_requests (
                    id SERIAL PRIMARY KEY,
                    clan_id INTEGER NOT NULL,
                    uid TEXT NOT NULL,
                    nick TEXT NOT NULL DEFAULT 'Player',
                    card_id TEXT NOT NULL,
                    rarity TEXT NOT NULL DEFAULT 'common',
                    amount_got INTEGER NOT NULL DEFAULT 0,
                    amount_max INTEGER NOT NULL DEFAULT 10,
                    created_at BIGINT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_clan_cards_cid ON clan_card_requests (clan_id, id DESC);
                -- Витрина клана: появилось вместе с вкладкой «Создать».
                ALTER TABLE clans ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';
                ALTER TABLE clans ADD COLUMN IF NOT EXISTS emblem TEXT NOT NULL DEFAULT 'shield';
                ALTER TABLE clans ADD COLUMN IF NOT EXISTS clan_type TEXT NOT NULL DEFAULT 'open';
                ALTER TABLE clans ADD COLUMN IF NOT EXISTS required_trophies INTEGER NOT NULL DEFAULT 0;
                ALTER TABLE clans ADD COLUMN IF NOT EXISTS region TEXT NOT NULL DEFAULT 'intl';
                -- Код приглашения: «#XXXXXXX». Лидер может перегенерировать.
                ALTER TABLE clans ADD COLUMN IF NOT EXISTS invite_code TEXT NOT NULL DEFAULT '';
                CREATE UNIQUE INDEX IF NOT EXISTS idx_clans_code ON clans (upper(replace(invite_code, '#', '')))
                    WHERE invite_code <> '';
                -- Чат клана: обычное сообщение или системная плашка (вступление,
                -- выход, повышение). meta — роль для текста события.
                ALTER TABLE clan_messages ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'chat';
                ALTER TABLE clan_messages ADD COLUMN IF NOT EXISTS event TEXT NOT NULL DEFAULT '';
                ALTER TABLE clan_messages ADD COLUMN IF NOT EXISTS meta TEXT NOT NULL DEFAULT '';
                -- Присутствие и трофеи участника нужны списку участников.
                ALTER TABLE clan_members ADD COLUMN IF NOT EXISTS trophies INTEGER NOT NULL DEFAULT 0;
                ALTER TABLE clan_members ADD COLUMN IF NOT EXISTS last_seen BIGINT NOT NULL DEFAULT 0;
                CREATE TABLE IF NOT EXISTS clan_requests (
                    clan_id INTEGER NOT NULL,
                    uid TEXT NOT NULL,
                    nick TEXT NOT NULL DEFAULT 'Player',
                    created_at BIGINT NOT NULL,
                    PRIMARY KEY (clan_id, uid)
                );
                CREATE INDEX IF NOT EXISTS idx_clan_requests_cid ON clan_requests (clan_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS clan_invites (
                    clan_id INTEGER NOT NULL,
                    uid TEXT NOT NULL,
                    nick TEXT NOT NULL DEFAULT 'Player',
                    invited_by TEXT NOT NULL DEFAULT '',
                    created_at BIGINT NOT NULL,
                    PRIMARY KEY (clan_id, uid)
                );
                CREATE INDEX IF NOT EXISTS idx_clan_invites_uid ON clan_invites (uid, created_at DESC);
                """
            )
        _PG_CONN.commit()
    else:
        assert _SQLITE_CONN is not None
        _SQLITE_CONN.executescript(
            """
            CREATE TABLE IF NOT EXISTS clans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                owner_uid TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS clan_members (
                clan_id INTEGER NOT NULL,
                uid TEXT PRIMARY KEY,
                nick TEXT NOT NULL DEFAULT 'Player',
                role TEXT NOT NULL DEFAULT 'member',
                joined_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS clan_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                clan_id INTEGER NOT NULL,
                from_uid TEXT NOT NULL,
                from_nick TEXT NOT NULL DEFAULT 'Player',
                text TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS clan_card_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                clan_id INTEGER NOT NULL,
                uid TEXT NOT NULL,
                nick TEXT NOT NULL DEFAULT 'Player',
                card_id TEXT NOT NULL,
                rarity TEXT NOT NULL DEFAULT 'common',
                amount_got INTEGER NOT NULL DEFAULT 0,
                amount_max INTEGER NOT NULL DEFAULT 10,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS clan_requests (
                clan_id INTEGER NOT NULL,
                uid TEXT NOT NULL,
                nick TEXT NOT NULL DEFAULT 'Player',
                created_at INTEGER NOT NULL,
                PRIMARY KEY (clan_id, uid)
            );
            CREATE TABLE IF NOT EXISTS clan_invites (
                clan_id INTEGER NOT NULL,
                uid TEXT NOT NULL,
                nick TEXT NOT NULL DEFAULT 'Player',
                invited_by TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                PRIMARY KEY (clan_id, uid)
            );
            """
        )
        # SQLite не умеет ADD COLUMN IF NOT EXISTS, поэтому колонки добавляем
        # только те, которых ещё нет (старые базы на проде тоже проходят здесь).
        _sqlite_add_column("clans", "description", "description TEXT NOT NULL DEFAULT ''")
        _sqlite_add_column("clans", "emblem", "emblem TEXT NOT NULL DEFAULT 'shield'")
        _sqlite_add_column("clans", "clan_type", "clan_type TEXT NOT NULL DEFAULT 'open'")
        _sqlite_add_column("clans", "required_trophies", "required_trophies INTEGER NOT NULL DEFAULT 0")
        _sqlite_add_column("clans", "region", "region TEXT NOT NULL DEFAULT 'intl'")
        _sqlite_add_column("clans", "invite_code", "invite_code TEXT NOT NULL DEFAULT ''")
        _sqlite_add_column("clan_messages", "kind", "kind TEXT NOT NULL DEFAULT 'chat'")
        _sqlite_add_column("clan_messages", "event", "event TEXT NOT NULL DEFAULT ''")
        _sqlite_add_column("clan_messages", "meta", "meta TEXT NOT NULL DEFAULT ''")
        _sqlite_add_column("clan_members", "trophies", "trophies INTEGER NOT NULL DEFAULT 0")
        _sqlite_add_column("clan_members", "last_seen", "last_seen INTEGER NOT NULL DEFAULT 0")
        _SQLITE_CONN.commit()
    _mark_schema_ready("clan_v2")
    _ensure_clan_code_schema()
    _ensure_clan_card_donations_schema()


def _ensure_clan_card_donations_schema() -> None:
    """Миграция clan_v4: учёт карт, отданных каждым участником по заявке."""
    if _schema_ready("clan_v4"):
        return
    ddl_pg = (
        "CREATE TABLE IF NOT EXISTS clan_card_donations ("
        "request_id INTEGER NOT NULL, uid TEXT NOT NULL, amount INTEGER NOT NULL DEFAULT 0, "
        "created_at BIGINT NOT NULL, PRIMARY KEY (request_id, uid))"
    )
    if _MODE == "postgres":
        assert _PG_CONN is not None
        with _PG_CONN.cursor() as cur:
            cur.execute(ddl_pg)
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_clan_donations_req ON clan_card_donations (request_id)"
            )
        _PG_CONN.commit()
    else:
        assert _SQLITE_CONN is not None
        _SQLITE_CONN.execute(ddl_pg)
        _SQLITE_CONN.execute(
            "CREATE INDEX IF NOT EXISTS idx_clan_donations_req ON clan_card_donations (request_id)"
        )
        _SQLITE_CONN.commit()
    _mark_schema_ready("clan_v4")


def _ensure_clan_code_schema() -> None:
    """Миграция clan_v3: код приглашения и системные плашки в чате.

    Отдельный шаг нужен потому, что «clan_v2» на проде уже отмечен как
    применённый — без этого новые колонки там бы не появились.
    """
    if _schema_ready("clan_v3"):
        return
    if _MODE == "postgres":
        assert _PG_CONN is not None
        with _PG_CONN.cursor() as cur:
            cur.execute(
                """
                ALTER TABLE clans ADD COLUMN IF NOT EXISTS invite_code TEXT NOT NULL DEFAULT '';
                CREATE UNIQUE INDEX IF NOT EXISTS idx_clans_code
                    ON clans (upper(replace(invite_code, '#', ''))) WHERE invite_code <> '';
                ALTER TABLE clan_messages ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'chat';
                ALTER TABLE clan_messages ADD COLUMN IF NOT EXISTS event TEXT NOT NULL DEFAULT '';
                ALTER TABLE clan_messages ADD COLUMN IF NOT EXISTS meta TEXT NOT NULL DEFAULT '';
                """
            )
        _PG_CONN.commit()
    else:
        _sqlite_add_column("clans", "invite_code", "invite_code TEXT NOT NULL DEFAULT ''")
        _sqlite_add_column("clan_messages", "kind", "kind TEXT NOT NULL DEFAULT 'chat'")
        _sqlite_add_column("clan_messages", "event", "event TEXT NOT NULL DEFAULT ''")
        _sqlite_add_column("clan_messages", "meta", "meta TEXT NOT NULL DEFAULT ''")
        _SQLITE_CONN.commit()
    _mark_schema_ready("clan_v3")


def _sqlite_add_column(table: str, column: str, ddl: str) -> None:
    assert _SQLITE_CONN is not None
    rows = _SQLITE_CONN.execute("PRAGMA table_info(%s)" % table).fetchall()
    if column not in {str(row[1]) for row in rows}:
        _SQLITE_CONN.execute("ALTER TABLE %s ADD COLUMN %s" % (table, ddl))


def clan_rank(role: Any) -> int:
    return CLAN_ROLE_RANK.get(str(role or "").strip().lower(), 0)


def clan_next_role(role: Any) -> str:
    rank = clan_rank(role)
    return CLAN_ROLES[rank + 1] if rank + 1 < len(CLAN_ROLES) else ""


def clan_prev_role(role: Any) -> str:
    rank = clan_rank(role)
    return CLAN_ROLES[rank - 1] if rank > 0 else ""


# Права уровня доступа — единая таблица для сервера. Клиент рисует те же
# кнопки, но решения принимаются здесь.
#   chat / card requests   — все участники;
#   invite                 — ветеран и выше;
#   approve requests       — офицер и выше;
#   kick                   — офицер и выше, только ниже себя по рангу;
#   promote                — офицер и выше, не выше себя (owner→co_leader и т.д.);
#   edit clan              — соруководитель и выше (имя клана — только лидер);
#   transfer leadership    — только лидер.
def clan_can_invite(role: Any, clan_type: Any = "closed") -> bool:
    """В открытый клан зовут все участники, в закрытый — с «опытного» и выше.

    Смысл: в открытом клане любой и так вступает сам по коду/поиску, поэтому
    приглашение — просто ссылка. А в закрытом приглашение выдаёт доступ,
    значит его дают только тем, кому доверяют.
    """
    if _clan_norm_type(clan_type) == "open":
        return True
    return clan_rank(role) >= 1


def clan_can_manage_requests(role: Any) -> bool:
    return clan_rank(role) >= 2


def clan_can_kick(role: Any, target_role: Any) -> bool:
    return clan_rank(role) >= 2 and clan_rank(role) > clan_rank(target_role)


def clan_can_promote(role: Any, target_role: Any) -> bool:
    next_role = clan_next_role(target_role)
    # Выше соруководителя не повышают: лидерство передаётся отдельным действием.
    if not next_role or next_role == "owner":
        return False
    return clan_rank(role) >= 2 and clan_rank(role) > clan_rank(target_role) and clan_rank(role) >= clan_rank(next_role)


def clan_can_demote(role: Any, target_role: Any) -> bool:
    return clan_rank(role) >= 2 and clan_rank(role) > clan_rank(target_role) and clan_rank(target_role) >= 1


def clan_can_edit(role: Any) -> bool:
    return clan_rank(role) >= 3


# ---------------------------------------------------- коды приглашений ------


def _clan_norm_code(value: Any) -> str:
    """Код приглашения в нормальном виде: «#ABCDEFG» (регистр и решётка не важны)."""
    text = str(value or "").strip().upper().replace("#", "").replace(" ", "").replace("-", "")
    return "#" + text if text else ""


def _clan_code_new() -> str:
    """#XXXXXXX — 7 знаков, минимум одна буква.

    Код друга — «#» + 8 цифр, поэтому числовой код клана легко спутать.
    Гарантия «есть буква» делает форматы непохожими: 7 знаков против 8 и
    буква против чисто цифр.
    """
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    body = [secrets.choice(CLAN_CODE_ALPHABET) for _ in range(CLAN_CODE_LEN)]
    if not any(ch in letters for ch in body):
        body[secrets.randbelow(CLAN_CODE_LEN)] = secrets.choice(letters)
    return "#" + "".join(body)


def _clan_code_is_free(code: str) -> bool:
    return not _exec(
        "SELECT 1 FROM clans WHERE upper(replace(invite_code, '#', '')) = %s",
        (str(code).replace("#", ""),),
        "one",
    )


def _clan_code_store(clan_id: int, code: str) -> None:
    _exec("UPDATE clans SET invite_code = %s WHERE id = %s", (str(code), int(clan_id)))


def _clan_ensure_code(clan_id: int) -> str:
    """Код есть у каждого клана: старым он выдаётся при первом обращении."""
    row = _exec("SELECT invite_code FROM clans WHERE id = %s", (int(clan_id),), "one")
    if not row:
        return ""
    code = _clan_norm_code(row[0])
    if code:
        return code
    for _ in range(8):
        code = _clan_code_new()
        if _clan_code_is_free(code):
            _clan_code_store(int(clan_id), code)
            _commit()
            return code
    return ""


def clan_invite_code(uid: str) -> dict[str, Any]:
    """Код приглашения своего клана. Видят все участники, меняет только лидер."""
    uid = str(uid or "").strip()
    with _LOCK:
        _ensure_clan_tables()
        m = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (uid,), "one")
        if not m:
            return {"ok": False, "error": "not_in_clan", "code": ""}
        cid, role = int(m[0]), str(m[1])
        code = _clan_ensure_code(cid)
        return {
            "ok": bool(code),
            "code": code,
            "error": "" if code else "no_code",
            "can_regenerate": role == "owner",
        }


def clan_regenerate_code(uid: str) -> tuple[bool, str, str]:
    """Лидер перевыпускает код: старый сразу перестаёт работать."""
    uid = str(uid or "").strip()
    with _LOCK:
        _ensure_clan_tables()
        m = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (uid,), "one")
        if not m:
            return False, "not_in_clan", ""
        if str(m[1]) != "owner":
            return False, "forbidden", ""
        cid = int(m[0])
        for _ in range(8):
            code = _clan_code_new()
            if not _clan_code_is_free(code):
                continue
            _clan_code_store(cid, code)
            _commit()
            return True, "ok", code
    return False, "no_code", ""


def clan_find_by_code(code: Any) -> dict[str, Any] | None:
    norm = _clan_norm_code(code)
    if len(norm) < 2:
        return None
    row = _exec(
        "SELECT " + _clan_profile_columns() + ", "
        "(SELECT COUNT(*) FROM clan_members m WHERE m.clan_id = c.id) "
        "FROM clans c WHERE upper(replace(c.invite_code, '#', '')) = %s",
        (norm.replace("#", ""),),
        "one",
    )
    if not row:
        return None
    return _clan_profile_dict(row[:9], int(row[9] or 0))


def clan_join_by_code(uid: str, nick: str, code: Any) -> tuple[bool, str]:
    """Вступление по коду: он и есть приглашение, поэтому тип и трофеи не мешают."""
    uid = str(uid or "").strip()
    _ensure_profile_row(uid, str(nick or ""))
    nick = str(nick or "Player").strip()[:32] or "Player"
    with _LOCK:
        _ensure_clan_tables()
        if _exec("SELECT 1 FROM clan_members WHERE uid = %s", (uid,), "one"):
            return False, "already_in_clan"
        clan = clan_find_by_code(code)
        if not clan:
            return False, "bad_code"
        if _clan_member_count(int(clan["id"])) >= CLAN_MAX_MEMBERS:
            return False, "clan_full"
        return _clan_join_core(uid, nick, int(clan["id"]))


# ---------------------------------------------------- системные события ----


def _clan_profile_exists(uid: str) -> bool:
    uid = str(uid or "").strip()
    if not uid:
        return False
    try:
        return bool(_exec("SELECT 1 FROM player_profiles WHERE uid = %s", (uid,), "one"))
    except Exception:
        return False


def _clan_event(clan_id: int, event: str, nick: str = "", role: str = "", uid: str = "", actor_uid: str = "") -> None:
    """Плашка в чате: «Игрок вступил в клан». Не чаще одного раза на действие."""
    if event not in CLAN_EVENTS:
        return
    text = {
        "join": "%s вступил в клан",
        "leave": "%s покинул клан",
        "kick": "%s исключён из клана",
        "promote": "%s — новая роль: %s",
        "demote": "%s — новая роль: %s",
        "owner": "%s стал лидером клана",
        "create": "Клан создан",
    }.get(event, "%s")
    try:
        body = text % (nick,) if text.count("%s") == 1 else text % (nick, CLAN_ROLE_LABELS.get(role, role))
    except Exception:
        body = text
    # from_uid NOT NULL + внешний ключ на player_profiles: у плашки автором
    # считаем того, кого событие касается, иначе — того, кто действие сделал.
    if _MODE == "postgres":
        from_uid = uid if _clan_profile_exists(uid) else (actor_uid if _clan_profile_exists(actor_uid) else "")
        if not from_uid:
            return
    else:
        # В SQLite внешних ключей нет, а профили там не создаются — пишем как есть.
        from_uid = str(uid or "")
    _exec(
        "INSERT INTO clan_messages (clan_id, from_uid, from_nick, text, created_at, kind, event, meta) "
        "VALUES (%s, %s, %s, %s, %s, 'system', %s, %s)",
        (int(clan_id), from_uid, str(nick or ""), body[:200], int(time.time()), str(event), str(role or "")),
    )
    _clan_messages_trim(clan_id)


def _clan_messages_trim(clan_id: int) -> None:
    """Держим историю клана в пределах CLAN_MESSAGES_KEEP сообщений.

    Без этого таблица растёт вечно: чат читает только последние 50 строк, а
    старые всё равно копятся и тянут за собой индекс.
    """
    try:
        row = _exec("SELECT COUNT(*) FROM clan_messages WHERE clan_id = %s", (int(clan_id),), "one")
        total = int(row[0]) if row else 0
        if total <= CLAN_MESSAGES_KEEP + 100:
            return
        cut = _exec(
            "SELECT id FROM clan_messages WHERE clan_id = %s ORDER BY id DESC LIMIT 1 OFFSET %s",
            (int(clan_id), CLAN_MESSAGES_KEEP),
            "one",
        )
        if cut:
            _exec("DELETE FROM clan_messages WHERE clan_id = %s AND id < %s", (int(clan_id), int(cut[0])))
    except Exception:
        # Уборка не должна ломать отправку сообщения.
        pass


def _clan_member_count(clan_id: int) -> int:
    row = _exec("SELECT COUNT(*) FROM clan_members WHERE clan_id = %s", (int(clan_id),), "one")
    return int(row[0]) if row else 0


def _clan_profile_columns() -> str:
    # Один список колонок для всех выборок витрины: состав полей не должен
    # разъезжаться между поиском, «моим кланом» и карточкой клана.
    return "c.id, c.name, c.owner_uid, c.description, c.emblem, c.clan_type, c.required_trophies, c.region, c.created_at"


def _clan_profile_dict(row, members_count: int = 0) -> dict[str, Any]:
    trophies = 0
    return {
        "id": int(row[0]),
        "name": str(row[1]),
        "owner_uid": str(row[2]),
        "description": str(row[3] or ""),
        "emblem": _clan_norm_emblem(row[4]),
        "type": _clan_norm_type(row[5]),
        "required_trophies": int(row[6] or 0),
        "region": _clan_norm_region(row[7]),
        "created_at": int(row[8] or 0),
        "members_count": int(members_count),
        "max_members": CLAN_MAX_MEMBERS,
        "level": 1 + int(trophies) // 500,
        "is_full": int(members_count) >= CLAN_MAX_MEMBERS,
    }


def _clan_presence(clan_id: int, uid: str = "", now: int | None = None) -> None:
    """Обновляет «был в сети» и трофеи участников из общих таблиц.

    player_sessions/player_profiles есть только на PostgreSQL-сервере; в
    локальной SQLite-базе их нет, поэтому любые ошибки чтения здесь не фатальны
    — список участников просто покажет нули.
    """
    ts = int(time.time() if now is None else now)
    try:
        if _MODE == "postgres":
            _exec(
                "UPDATE clan_members m SET "
                "trophies = COALESCE((SELECT p.rating FROM player_profiles p WHERE p.uid = m.uid), m.trophies) "
                "WHERE m.clan_id = %s",
                (int(clan_id),),
            )
            _exec(
                "UPDATE clan_members m SET "
                "last_seen = COALESCE((SELECT s.last_seen FROM player_sessions s WHERE s.uid = m.uid), m.last_seen) "
                "WHERE m.clan_id = %s",
                (int(clan_id),),
            )
            _commit()
    except Exception:
        pass
    if uid:
        try:
            _exec("UPDATE clan_members SET last_seen = %s WHERE uid = %s", (ts, uid))
            _commit()
        except Exception:
            pass


def clan_my(uid: str) -> dict[str, Any]:
    uid = str(uid or "").strip()
    if not uid:
        return {"clan": None}
    with _LOCK:
        _ensure_clan_tables()
        m = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (uid,), "one")
        if not m:
            return {"clan": None, "invites": _clan_incoming_invites(uid)}
        cid, my_role = int(m[0]), str(m[1])
        c = _exec("SELECT " + _clan_profile_columns() + " FROM clans c WHERE c.id = %s", (cid,), "one")
        if not c:
            return {"clan": None, "invites": _clan_incoming_invites(uid)}
        members_rows = _exec(
            "SELECT uid, nick, role, trophies, last_seen, joined_at FROM clan_members "
            "WHERE clan_id = %s ORDER BY CASE WHEN role = 'owner' THEN 0 WHEN role = 'officer' THEN 1 ELSE 2 END, joined_at ASC",
            (cid,),
            "all",
        )
        msgs_rows = _exec(
            "SELECT id, from_uid, from_nick, text, created_at, kind, event, meta FROM clan_messages "
            "WHERE clan_id = %s ORDER BY id DESC LIMIT 50",
            (cid,),
            "all",
        )
        req_rows = _exec(
            "SELECT id, uid, nick, card_id, rarity, amount_got, amount_max, created_at FROM clan_card_requests "
            "WHERE clan_id = %s AND amount_got < amount_max ORDER BY id DESC LIMIT 20",
            (cid,),
            "all",
        )
        members = [
            {
                "uid": str(r[0]),
                "nick": str(r[1]),
                "role": str(r[2]),
                "trophies": int(r[3] or 0),
                "last_seen": int(r[4] or 0),
                "joined_at": int(r[5] or 0),
            }
            for r in members_rows
        ]
        messages = [
            {
                "id": int(r[0]),
                "from_uid": str(r[1]),
                "from_nick": str(r[2]),
                "text": str(r[3]),
                "ts": int(r[4]),
                "kind": str(r[5] or "chat"),
                "event": str(r[6] or ""),
                "role": str(r[7] or ""),
            }
            for r in reversed(msgs_rows)
        ]
        requests = [
            {
                "id": int(r[0]),
                "uid": str(r[1]),
                "nick": str(r[2]),
                "card_id": str(r[3]),
                "rarity": str(r[4]),
                "got": int(r[5]),
                "max": int(r[6]),
                "ts": int(r[7]),
                "donors": [],
                "my_donated": 0,
                "donor_limit": CLAN_DONOR_LIMIT_PER_REQUEST,
            }
            for r in req_rows
        ]
        if requests:
            # Кто сколько уже отдал: клиенту нужно показать «2 из 4» и погасить
            # кнопку, когда лимит участника исчерпан.
            try:
                ids = [str(int(item["id"])) for item in requests]
                rows_d = _exec(
                    "SELECT request_id, uid, amount FROM clan_card_donations WHERE request_id IN ("
                    + ",".join(ids) + ")",
                    (),
                    "all",
                ) or []
            except Exception:
                rows_d = []
            by_req: dict[int, list[dict[str, Any]]] = {}
            for rd in rows_d:
                by_req.setdefault(int(rd[0]), []).append({"uid": str(rd[1]), "amount": int(rd[2])})
            for item in requests:
                donors = by_req.get(int(item["id"]), [])
                item["donors"] = _apply_profiles(donors, "uid", "nick")
                mine = [d for d in donors if str(d["uid"]) == uid]
                item["my_donated"] = int(mine[0]["amount"]) if mine else 0
        join_requests: list[dict[str, Any]] = []
        outgoing_invites: list[dict[str, Any]] = []
        clan_type_now = _clan_norm_type(c[5])
        if clan_can_manage_requests(my_role):
            join_rows = _exec(
                "SELECT uid, nick, created_at FROM clan_requests WHERE clan_id = %s ORDER BY created_at ASC LIMIT 50",
                (cid,),
                "all",
            )
            join_requests = [
                {"uid": str(r[0]), "nick": str(r[1]), "ts": int(r[2] or 0)} for r in join_rows
            ]
            invite_rows = _exec(
                "SELECT uid, nick, created_at FROM clan_invites WHERE clan_id = %s ORDER BY created_at DESC LIMIT 50",
                (cid,),
                "all",
            )
            outgoing_invites = [
                {"uid": str(r[0]), "nick": str(r[1]), "ts": int(r[2] or 0)} for r in invite_rows
            ]
        members = _apply_profiles(members, "uid", "nick")
        messages = _apply_profiles(messages, "from_uid", "from_nick")
        requests = _apply_current_nicks(requests, "uid", "nick")
        join_requests = _apply_profiles(join_requests, "uid", "nick")
        outgoing_invites = _apply_profiles(outgoing_invites, "uid", "nick")
        profile = _clan_profile_dict(c, len(members))
        profile["my_role"] = my_role
        profile["my_rank"] = clan_rank(my_role)
        profile["my_uid"] = uid
        # Права, которые UI использует для кнопок. Сервер всё равно проверяет
        # каждое действие сам — это подсказка, а не разрешение.
        profile["can"] = {
            "invite": clan_can_invite(my_role, clan_type_now),
            "approve": clan_can_manage_requests(my_role),
            "kick": clan_rank(my_role) >= 2,
            "promote": clan_rank(my_role) >= 2,
            "edit": clan_can_edit(my_role),
            "rename": my_role == "owner",
            "code": my_role == "owner",
        }
        profile["invite_code"] = _clan_ensure_code(cid)
        _clan_presence(cid, uid)
        # Трофеи участников могли обновиться в _clan_presence — отдаём свежие.
        if _MODE == "postgres":
            try:
                fresh = _exec(
                    "SELECT uid, trophies FROM clan_members WHERE clan_id = %s", (cid,), "all"
                )
                by_uid = {str(r[0]): int(r[1] or 0) for r in fresh}
                for member in members:
                    member["trophies"] = by_uid.get(member["uid"], member["trophies"])
            except Exception:
                pass
        profile["trophies"] = sum(int(member.get("trophies", 0)) for member in members)
        profile["level"] = 1 + int(profile["trophies"]) // 500
        return {
            "clan": profile,
            "members": members,
            "messages": messages,
            "requests": requests,
            "join_requests": join_requests,
            "outgoing_invites": outgoing_invites,
            "invites": _clan_incoming_invites(uid),
        }


def _clan_incoming_invites(uid: str) -> list[dict[str, Any]]:
    uid = str(uid or "").strip()
    if not uid:
        return []
    _ensure_clan_tables()
    rows = _exec(
        "SELECT i.clan_id, c.name, c.emblem, c.clan_type, c.required_trophies, i.created_at, "
        "(SELECT COUNT(*) FROM clan_members m WHERE m.clan_id = i.clan_id) "
        "FROM clan_invites i JOIN clans c ON c.id = i.clan_id "
        "WHERE i.uid = %s ORDER BY i.created_at DESC LIMIT 50",
        (uid,),
        "all",
    )
    return [
        {
            "clan_id": int(r[0]),
            "name": str(r[1]),
            "emblem": _clan_norm_emblem(r[2]),
            "type": _clan_norm_type(r[3]),
            "required_trophies": int(r[4] or 0),
            "ts": int(r[5] or 0),
            "members_count": int(r[6] or 0),
        }
        for r in rows
    ]


def clan_invites_for(uid: str) -> list[dict[str, Any]]:
    with _LOCK:
        _ensure_clan_tables()
        return _clan_incoming_invites(uid)


def clan_search(query: str = "", clan_type: str = "", region: str = "", max_required_trophies: int = -1) -> list[dict[str, Any]]:
    q_str = "%" + str(query or "").strip() + "%"
    sql = (
        "SELECT " + _clan_profile_columns() + ", "
        "(SELECT COUNT(*) FROM clan_members m WHERE m.clan_id = c.id) "
        "FROM clans c WHERE LOWER(c.name) LIKE LOWER(%s)"
    )
    args: list[Any] = [q_str]
    want_type = str(clan_type or "").strip().lower()
    if want_type in CLAN_TYPES:
        sql += " AND c.clan_type = %s"
        args.append(want_type)
    want_region = str(region or "").strip().lower()
    if want_region in CLAN_REGIONS:
        sql += " AND c.region = %s"
        args.append(want_region)
    if isinstance(max_required_trophies, int) and max_required_trophies >= 0:
        sql += " AND c.required_trophies <= %s"
        args.append(max_required_trophies)
    tag = str(query or "").strip()
    order = " ORDER BY c.id DESC LIMIT 25"
    if tag.startswith("#") and tag[1:].isdigit():
        sql = sql.replace("LOWER(c.name) LIKE LOWER(%s)", "c.id = %s")
        args[0] = int(tag[1:])
    sql += order
    with _LOCK:
        _ensure_clan_tables()
        rows = _exec(sql, tuple(args), "all")
        return [_clan_profile_dict(row[:9], int(row[9] or 0)) for row in rows]


def clan_create(
    uid: str,
    nick: str,
    name: str,
    description: str = "",
    emblem: str = "shield",
    clan_type: str = "open",
    required_trophies: int = 0,
    region: str = "intl",
) -> tuple[bool, str]:
    uid = str(uid or "").strip()
    nick = str(nick or "Player").strip()[:32] or "Player"
    name = _clan_norm_text(name, CLAN_NAME_MAX)
    if not uid or len(name) < CLAN_NAME_MIN:
        return False, "invalid_name"
    now = int(time.time())
    _ensure_profile_row(uid, nick)
    with _LOCK:
        _ensure_clan_tables()
        if _exec("SELECT 1 FROM clan_members WHERE uid = %s", (uid,), "one"):
            return False, "already_in_clan"
        if _exec("SELECT 1 FROM clans WHERE LOWER(name) = LOWER(%s)", (name,), "one"):
            return False, "name_taken"
        if _MODE == "postgres":
            row = _exec(
                "INSERT INTO clans (name, owner_uid, created_at, description, emblem, clan_type, required_trophies, region) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (name, uid, now, _clan_norm_text(description, CLAN_DESC_MAX), _clan_norm_emblem(emblem),
                 _clan_norm_type(clan_type), _clan_norm_trophies(required_trophies), _clan_norm_region(region)),
                "one",
            )
            cid = int(row[0])
        else:
            _exec(
                "INSERT INTO clans (name, owner_uid, created_at, description, emblem, clan_type, required_trophies, region) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (name, uid, now, _clan_norm_text(description, CLAN_DESC_MAX), _clan_norm_emblem(emblem),
                 _clan_norm_type(clan_type), _clan_norm_trophies(required_trophies), _clan_norm_region(region)),
            )
            cid = int(_exec("SELECT last_insert_rowid()", (), "one")[0])
        _exec(
            "INSERT INTO clan_members (clan_id, uid, nick, role, joined_at, trophies, last_seen) "
            "VALUES (%s, %s, %s, 'owner', %s, 0, %s)",
            (cid, uid, nick, now, now),
        )
        _exec("DELETE FROM clan_invites WHERE uid = %s", (uid,))
        _exec("DELETE FROM clan_requests WHERE uid = %s", (uid,))
        # Код приглашения выдаём сразу — им делятся до первого набора состава.
        for _ in range(8):
            code = _clan_code_new()
            if _clan_code_is_free(code):
                _clan_code_store(cid, code)
                break
        _clan_event(cid, "create", nick, "", uid)
        _commit()
    return True, "ok"


def _clan_join_core(uid: str, nick: str, clan_id: int) -> tuple[bool, str]:
    """Внутренняя часть вступления без проверки типа клана (общая с приглашением)."""
    now = int(time.time())
    if _exec("SELECT 1 FROM clan_members WHERE uid = %s", (uid,), "one"):
        return False, "already_in_clan"
    clan = _exec("SELECT required_trophies FROM clans WHERE id = %s", (int(clan_id),), "one")
    if not clan:
        return False, "not_found"
    if _clan_member_count(int(clan_id)) >= CLAN_MAX_MEMBERS:
        return False, "clan_full"
    _exec(
        "INSERT INTO clan_members (clan_id, uid, nick, role, joined_at, trophies, last_seen) "
        "VALUES (%s, %s, %s, 'member', %s, 0, %s)",
        (int(clan_id), uid, nick, now, now),
    )
    _exec("DELETE FROM clan_requests WHERE uid = %s", (uid,))
    _exec("DELETE FROM clan_invites WHERE uid = %s", (uid,))
    _clan_event(int(clan_id), "join", nick, "", uid)
    _commit()
    return True, "ok"


def _clan_player_trophies(uid: str) -> int:
    """Трофеи игрока: PvP-рейтинг из профиля, иначе 0."""
    try:
        row = _exec("SELECT rating FROM player_profiles WHERE uid = %s", (uid,), "one")
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0


def clan_join(uid: str, nick: str, clan_id: int) -> tuple[bool, str]:
    uid = str(uid or "").strip()
    _ensure_profile_row(uid, str(nick or ""))
    nick = str(nick or "Player").strip()[:32] or "Player"
    now = int(time.time())
    with _LOCK:
        _ensure_clan_tables()
        if _exec("SELECT 1 FROM clan_members WHERE uid = %s", (uid,), "one"):
            return False, "already_in_clan"
        clan = _exec("SELECT clan_type, required_trophies FROM clans WHERE id = %s", (int(clan_id),), "one")
        if not clan:
            return False, "not_found"
        clan_type = _clan_norm_type(clan[0])
        required = int(clan[1] or 0)
        invited = _exec(
            "SELECT 1 FROM clan_invites WHERE clan_id = %s AND uid = %s", (int(clan_id), uid), "one"
        )
        if _clan_member_count(int(clan_id)) >= CLAN_MAX_MEMBERS:
            return False, "clan_full"
        if clan_type == "invite" and not invited:
            return False, "invite_required"
        if required > 0 and not invited and _clan_player_trophies(uid) < required:
            return False, "trophies_required"
        if clan_type == "closed" and not invited:
            _exec(
                "INSERT INTO clan_requests (clan_id, uid, nick, created_at) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (clan_id, uid) DO UPDATE SET nick = EXCLUDED.nick, created_at = EXCLUDED.created_at"
                if _MODE == "postgres"
                else "INSERT INTO clan_requests (clan_id, uid, nick, created_at) VALUES (%s, %s, %s, %s) "
                     "ON CONFLICT (clan_id, uid) DO UPDATE SET nick = excluded.nick, created_at = excluded.created_at",
                (int(clan_id), uid, nick, now),
            )
            _commit()
            return False, "request_sent"
        ok, reason = _clan_join_core(uid, nick, int(clan_id))
        return ok, reason


def clan_kick(actor_uid: str, target_uid: str) -> tuple[bool, str]:
    with _LOCK:
        _ensure_clan_tables()
        a = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (actor_uid,), "one")
        t = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (target_uid,), "one")
        if not a or not t or int(a[0]) != int(t[0]):
            return False, "not_found"
        if actor_uid == target_uid or not clan_can_kick(str(a[1]), str(t[1])):
            return False, "forbidden"
        kicked_nick = str(_exec("SELECT nick FROM clan_members WHERE uid = %s", (target_uid,), "one")[0] or "")
        _exec("DELETE FROM clan_members WHERE uid = %s", (target_uid,))
        _exec("DELETE FROM clan_invites WHERE clan_id = %s AND uid = %s", (int(a[0]), target_uid))
        _exec("DELETE FROM clan_requests WHERE clan_id = %s AND uid = %s", (int(a[0]), target_uid))
        _clan_event(int(a[0]), "kick", kicked_nick, "", target_uid, actor_uid)
        _commit()
    return True, "ok"


def clan_promote(actor_uid: str, target_uid: str) -> tuple[bool, str]:
    """Повышение на одну ступень: участник → ветеран → офицер → соруководитель."""
    with _LOCK:
        _ensure_clan_tables()
        a = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (actor_uid,), "one")
        t = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (target_uid,), "one")
        if not a or not t or int(a[0]) != int(t[0]):
            return False, "not_found"
        if actor_uid == target_uid:
            return False, "forbidden"
        actor_role, target_role = str(a[1]), str(t[1])
        if target_role == "owner":
            return False, "forbidden"
        next_role = clan_next_role(target_role)
        if not next_role or next_role == "owner":
            return False, "max_rank"
        if not clan_can_promote(actor_role, target_role):
            return False, "forbidden"
        _exec("UPDATE clan_members SET role = %s WHERE uid = %s", (next_role, target_uid))
        t_nick = str(_exec("SELECT nick FROM clan_members WHERE uid = %s", (target_uid,), "one")[0] or "")
        _clan_event(int(a[0]), "promote", t_nick, next_role, target_uid, actor_uid)
        _commit()
    return True, "ok"


def clan_demote(actor_uid: str, target_uid: str) -> tuple[bool, str]:
    """Понижение на одну ступень, но не ниже участника."""
    with _LOCK:
        _ensure_clan_tables()
        a = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (actor_uid,), "one")
        t = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (target_uid,), "one")
        if not a or not t or int(a[0]) != int(t[0]):
            return False, "not_found"
        if actor_uid == target_uid:
            return False, "forbidden"
        actor_role, target_role = str(a[1]), str(t[1])
        if target_role in ("owner", "member"):
            return False, "forbidden"
        if not clan_can_demote(actor_role, target_role):
            return False, "forbidden"
        prev_role = clan_prev_role(target_role)
        _exec("UPDATE clan_members SET role = %s WHERE uid = %s", (prev_role, target_uid))
        t_nick = str(_exec("SELECT nick FROM clan_members WHERE uid = %s", (target_uid,), "one")[0] or "")
        _clan_event(int(a[0]), "demote", t_nick, prev_role, target_uid, actor_uid)
        _commit()
    return True, "ok"


def clan_transfer(actor_uid: str, target_uid: str) -> tuple[bool, str]:
    """Передача лидерства в один клик (старый лидер остаётся офицером)."""
    with _LOCK:
        _ensure_clan_tables()
        a = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (actor_uid,), "one")
        t = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (target_uid,), "one")
        if not a or not t or int(a[0]) != int(t[0]):
            return False, "not_found"
        if str(a[1]) != "owner" or actor_uid == target_uid:
            return False, "forbidden"
        _exec("UPDATE clan_members SET role = 'officer' WHERE uid = %s", (actor_uid,))
        _exec("UPDATE clan_members SET role = 'owner' WHERE uid = %s", (target_uid,))
        _exec("UPDATE clans SET owner_uid = %s WHERE id = %s", (target_uid, int(a[0])))
        new_nick = str(_exec("SELECT nick FROM clan_members WHERE uid = %s", (target_uid,), "one")[0] or "")
        _clan_event(int(a[0]), "owner", new_nick, "", target_uid, actor_uid)
        _commit()
    return True, "ok"


def clan_request_resolve(actor_uid: str, target_uid: str, accept: bool) -> tuple[bool, str]:
    """Лидер/офицер принимает или отклоняет заявку на вступление."""
    with _LOCK:
        _ensure_clan_tables()
        a = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (actor_uid,), "one")
        if not a or not clan_can_manage_requests(str(a[1])):
            return False, "forbidden"
        cid = int(a[0])
        req = _exec("SELECT nick FROM clan_requests WHERE clan_id = %s AND uid = %s", (cid, target_uid), "one")
        if not req:
            return False, "not_found"
        if not accept:
            _exec("DELETE FROM clan_requests WHERE clan_id = %s AND uid = %s", (cid, target_uid))
            _commit()
            return True, "declined"
        if _exec("SELECT 1 FROM clan_members WHERE uid = %s", (target_uid,), "one"):
            _exec("DELETE FROM clan_requests WHERE clan_id = %s AND uid = %s", (cid, target_uid))
            _commit()
            return False, "already_in_clan"
        ok, reason = _clan_join_core(target_uid, str(req[0] or "Player"), cid)
        return ok, reason


def clan_invite(actor_uid: str, target_uid: str, nick: str = "") -> tuple[bool, str]:
    """Приглашение игрока в клан. Приглашать может лидер и офицер."""
    target_uid = str(target_uid or "").strip()
    if not target_uid or target_uid == actor_uid:
        return False, "invalid_target"
    with _LOCK:
        _ensure_clan_tables()
        a = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (actor_uid,), "one")
        if not a:
            return False, "forbidden"
        cid = int(a[0])
        type_row = _exec("SELECT clan_type FROM clans WHERE id = %s", (cid,), "one")
        if not clan_can_invite(str(a[1]), str(type_row[0]) if type_row else "closed"):
            return False, "forbidden"
        if _exec("SELECT 1 FROM clan_members WHERE uid = %s", (target_uid,), "one"):
            return False, "already_in_clan"
        if _clan_member_count(cid) >= CLAN_MAX_MEMBERS:
            return False, "clan_full"
        pending = _exec(
            "SELECT nick FROM clan_requests WHERE clan_id = %s AND uid = %s", (cid, target_uid), "one"
        )
        if pending:
            # Если игрок уже подал заявку — приглашение её сразу принимает.
            return _clan_join_core(target_uid, str(pending[0] or "Player"), cid)
        clean_nick = _clan_norm_text(nick, 32) or "Player"
        _exec(
            "INSERT INTO clan_invites (clan_id, uid, nick, invited_by, created_at) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (clan_id, uid) DO UPDATE SET invited_by = EXCLUDED.invited_by, created_at = EXCLUDED.created_at",
            (cid, target_uid, clean_nick, actor_uid, int(time.time())),
        )
        _commit()
    return True, "ok"


def clan_invite_resolve(uid: str, clan_id: int, accept: bool) -> tuple[bool, str]:
    """Игрок принимает или отклоняет приглашение в клан."""
    uid = str(uid or "").strip()
    with _LOCK:
        _ensure_clan_tables()
        inv = _exec(
            "SELECT nick FROM clan_invites WHERE clan_id = %s AND uid = %s", (int(clan_id), uid), "one"
        )
        if not inv:
            return False, "not_found"
        if not accept:
            _exec("DELETE FROM clan_invites WHERE clan_id = %s AND uid = %s", (int(clan_id), uid))
            _commit()
            return True, "declined"
        if _exec("SELECT 1 FROM clan_members WHERE uid = %s", (uid,), "one"):
            return False, "already_in_clan"
        return _clan_join_core(uid, str(inv[0] or "Player"), int(clan_id))


def clan_update(actor_uid: str, fields: dict[str, Any]) -> tuple[bool, str]:
    """Лидер меняет витрину клана: название, символ, описание, тип, трофеи, регион."""
    actor_uid = str(actor_uid or "").strip()
    with _LOCK:
        _ensure_clan_tables()
        a = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (actor_uid,), "one")
        if not a:
            return False, "forbidden"
        actor_role = str(a[1])
        if not clan_can_edit(actor_role) and "name" not in fields:
            return False, "forbidden"
        cid = int(a[0])
        sets: list[str] = []
        args: list[Any] = []
        if "name" in fields:
            if actor_role != "owner":
                return False, "forbidden"
            name = _clan_norm_text(fields.get("name"), CLAN_NAME_MAX)
            if len(name) < CLAN_NAME_MIN:
                return False, "invalid_name"
            other = _exec("SELECT id FROM clans WHERE LOWER(name) = LOWER(%s) AND id != %s", (name, cid), "one")
            if other:
                return False, "name_taken"
            sets.append("name = %s")
            args.append(name)
        if "description" in fields:
            sets.append("description = %s")
            args.append(_clan_norm_text(fields.get("description"), CLAN_DESC_MAX))
        if "emblem" in fields:
            # Неизвестный ключ эмблемы при правке просто игнорируем: подменять
            # текущую эмблему на «щит» из-за мусора в запросе нельзя.
            raw_emblem = str(fields.get("emblem") or "").strip().lower()
            if raw_emblem in CLAN_EMBLEMS:
                sets.append("emblem = %s")
                args.append(raw_emblem)
        if "type" in fields or "clan_type" in fields:
            sets.append("clan_type = %s")
            args.append(_clan_norm_type(fields.get("type", fields.get("clan_type"))))
        if "required_trophies" in fields:
            sets.append("required_trophies = %s")
            args.append(_clan_norm_trophies(fields.get("required_trophies")))
        if "region" in fields:
            sets.append("region = %s")
            args.append(_clan_norm_region(fields.get("region")))
        if not sets:
            return False, "nothing_to_update"
        args.append(cid)
        _exec("UPDATE clans SET " + ", ".join(sets) + " WHERE id = %s", tuple(args))
        _commit()
    return True, "ok"


def clan_leave(uid: str) -> tuple[bool, str]:
    uid = str(uid or "").strip()
    with _LOCK:
        _ensure_clan_tables()
        member = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (uid,), "one")
        if not member:
            _exec("DELETE FROM clan_invites WHERE uid = %s", (uid,))
            _exec("DELETE FROM clan_requests WHERE uid = %s", (uid,))
            _commit()
            return False, "not_in_clan"
        cid = int(member[0])
        leaver_nick = str(_exec("SELECT nick FROM clan_members WHERE uid = %s", (uid,), "one")[0] or "")
        if str(member[1]) == "owner":
            successor = _exec(
                "SELECT uid FROM clan_members WHERE clan_id = %s AND uid != %s "
                "ORDER BY CASE WHEN role = 'officer' THEN 0 ELSE 1 END, joined_at ASC, uid ASC LIMIT 1",
                (cid, uid),
                "one",
            )
            if successor:
                _exec("UPDATE clan_members SET role = 'owner' WHERE uid = %s", (str(successor[0]),))
                _exec("UPDATE clans SET owner_uid = %s WHERE id = %s", (str(successor[0]), cid))
            else:
                # Последний участник: сначала снимаем строку участника, иначе
                # PostgreSQL не даст удалить клан (clan_members.clan_id → clans.id).
                _exec("DELETE FROM clan_members WHERE uid = %s", (uid,))
                _exec("DELETE FROM clan_card_requests WHERE clan_id = %s", (cid,))
                _exec("DELETE FROM clan_messages WHERE clan_id = %s", (cid,))
                _exec("DELETE FROM clan_requests WHERE clan_id = %s", (cid,))
                _exec("DELETE FROM clan_invites WHERE clan_id = %s", (cid,))
                _exec("DELETE FROM clans WHERE id = %s", (cid,))
        _exec("DELETE FROM clan_members WHERE uid = %s", (uid,))
        _exec("DELETE FROM clan_invites WHERE uid = %s", (uid,))
        _exec("DELETE FROM clan_requests WHERE uid = %s", (uid,))
        if _exec("SELECT 1 FROM clans WHERE id = %s", (cid,), "one"):
            _clan_event(cid, "leave", leaver_nick, "", uid)
        _commit()
    return True, "ok"


def clan_chat_send(uid: str, nick: str, text: str) -> tuple[bool, str]:
    _ensure_profile_row(str(uid or "").strip(), str(nick or ""))
    text = str(text or "").strip()[:400]
    if not text:
        return False, "empty"
    now = int(time.time())
    with _LOCK:
        _ensure_clan_tables()
        m = _exec("SELECT clan_id FROM clan_members WHERE uid = %s", (uid,), "one")
        if not m:
            return False, "not_in_clan"
        _exec(
            "INSERT INTO clan_messages (clan_id, from_uid, from_nick, text, created_at) VALUES (%s, %s, %s, %s, %s)",
            (int(m[0]), uid, nick[:32], text, now),
        )
        _exec("UPDATE clan_members SET last_seen = %s WHERE uid = %s", (now, uid))
        _clan_messages_trim(int(m[0]))
        _commit()
    return True, "ok"


def clan_chat_since(uid: str, since_id: int = 0, limit: int = 100) -> dict[str, Any]:
    """Инкрементальная подгрузка чата: только сообщения новее since_id."""
    uid = str(uid or "").strip()
    limit = max(1, min(200, int(limit or 100)))
    with _LOCK:
        _ensure_clan_tables()
        m = _exec("SELECT clan_id FROM clan_members WHERE uid = %s", (uid,), "one")
        if not m:
            return {"ok": False, "error": "not_in_clan", "messages": []}
        cid = int(m[0])
        if int(since_id) > 0:
            rows = _exec(
                "SELECT id, from_uid, from_nick, text, created_at, kind, event, meta FROM clan_messages "
                "WHERE clan_id = %s AND id > %s ORDER BY id ASC LIMIT %s",
                (cid, int(since_id), limit),
                "all",
            )
        else:
            rows = _exec(
                "SELECT id, from_uid, from_nick, text, created_at, kind, event, meta FROM clan_messages "
                "WHERE clan_id = %s ORDER BY id DESC LIMIT %s",
                (cid, limit),
                "all",
            )
            rows = list(reversed(rows))
        messages = [
            {
                "id": int(r[0]),
                "from_uid": str(r[1]),
                "from_nick": str(r[2]),
                "text": str(r[3]),
                "ts": int(r[4]),
                "kind": str(r[5] or "chat"),
                "event": str(r[6] or ""),
                "role": str(r[7] or ""),
            }
            for r in rows
        ]
        messages = _apply_profiles(messages, "from_uid", "from_nick")
        return {"ok": True, "messages": messages}


def clan_cards_request(uid: str, nick: str, card_id: str, rarity: str) -> tuple[bool, str]:
    rarity = "rare" if str(rarity) == "rare" else "common"
    amt_max = 4 if rarity == "rare" else 10
    now = int(time.time())
    with _LOCK:
        _ensure_clan_tables()
        m = _exec("SELECT clan_id FROM clan_members WHERE uid = %s", (uid,), "one")
        if not m:
            return False, "not_in_clan"
        last = _exec("SELECT created_at FROM clan_card_requests WHERE uid = %s ORDER BY id DESC LIMIT 1", (uid,), "one")
        if last and (now - int(last[0])) < 8 * 3600:
            return False, "cooldown"
        _ensure_profile_row(uid, nick)
        _exec(
            "INSERT INTO clan_card_requests (clan_id, uid, nick, card_id, rarity, amount_got, amount_max, created_at) "
            "VALUES (%s, %s, %s, %s, %s, 0, %s, %s)",
            (int(m[0]), uid, nick[:32], card_id, rarity, amt_max, now),
        )
        _commit()
    return True, "ok"


def clan_cards_donate(uid: str, req_id: int) -> tuple[bool, str, str]:
    # The old implementation only incremented a counter and did not transfer cards.
    # Fail closed until inventory transfers are transactional across cloud saves.
    return False, "card_transfer_unavailable", ""


# All clan mutations share a database transaction and a PostgreSQL advisory
# lock across server processes. This preserves membership/leadership invariants
# even if a statement fails or two workers act at the same time.
def _atomic_clan_mutation(fn):
    import functools
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        with _LOCK:
            _ensure_clan_tables()
            conn = _PG_CONN if _MODE == "postgres" else _SQLITE_CONN
            assert conn is not None
            is_pg = _MODE == "postgres"
            if is_pg:
                conn.autocommit = False
            else:
                conn.execute("BEGIN IMMEDIATE")
            _CLAN_TX.active = True
            try:
                if is_pg:
                    _exec("SELECT pg_advisory_xact_lock(%s)", (0x5444434C414E,), "one")
                result = fn(*args, **kwargs)
                conn.commit()
                return result
            except BaseException:
                conn.rollback()
                raise
            finally:
                _CLAN_TX.active = False
                if is_pg:
                    conn.autocommit = True
    return wrapped


clan_create = _atomic_clan_mutation(clan_create)
clan_join = _atomic_clan_mutation(clan_join)
clan_leave = _atomic_clan_mutation(clan_leave)
clan_kick = _atomic_clan_mutation(clan_kick)
clan_promote = _atomic_clan_mutation(clan_promote)
clan_demote = _atomic_clan_mutation(clan_demote)
clan_transfer = _atomic_clan_mutation(clan_transfer)
clan_update = _atomic_clan_mutation(clan_update)
clan_request_resolve = _atomic_clan_mutation(clan_request_resolve)
clan_invite = _atomic_clan_mutation(clan_invite)
clan_invite_resolve = _atomic_clan_mutation(clan_invite_resolve)
clan_chat_send = _atomic_clan_mutation(clan_chat_send)
clan_cards_request = _atomic_clan_mutation(clan_cards_request)


# ==============================================================================
# Перенос данных игры из Firestore в PostgreSQL.
#
# Что здесь лежит (все таблицы — часть «главного хранилища» на alwaysdata):
#   player_sessions   — кто сейчас играет и с какого устройства (замена
#                       users/{uid}/progress/session из Firestore);
#   player_progress   — снимок прогресса игрока (башни, кампания, задания,
#                       скины, кошелёк) вместо users/{uid}/progress/save;
#   player_profiles   — публичный профиль (ник, рамка, титул, аватар, код);
#   friend_links      — двусторонние связи друзей вместо коллекции friends;
#   friend_requests   — заявки в друзья вместо коллекции friend_requests;
#   friend_gifts      — подарки вместо gifts/{uid}/inbox/{id};
#   duel_invites_db   — приглашения на дуэль вместо duel_invites/{uid}/inbox.
#
# Оставлено в Firebase только: Firebase Auth (вход), users (профиль для
# правил безопасности), friend_codes (поиск по коду без входа).
# ==============================================================================

PROGRESS_MAX_CHARS = 900_000       # один снимок прогресса, запас под 1 МиБ Firestore
DEVICE_NAME_MAX = 80
SESSION_IDLE_SECONDS = 300         # без heartbeat дольше — считаем офлайн
SESSION_HEARTBEAT_MIN = 30         # минимальный интервал записи heartbeat


def _ensure_session_table() -> None:
    """Кто в игре и с какого устройства. Одна строка на аккаунт."""
    if _schema_ready("session"):
        return
    if _MODE == "postgres":
        _exec(
            """
            CREATE TABLE IF NOT EXISTS player_sessions (
                uid           VARCHAR(128) PRIMARY KEY,
                device_id     VARCHAR(128) NOT NULL DEFAULT '',
                device_name   VARCHAR(80)  NOT NULL DEFAULT '',
                platform      VARCHAR(40)  NOT NULL DEFAULT '',
                online        BOOLEAN      NOT NULL DEFAULT FALSE,
                last_seen     BIGINT       NOT NULL DEFAULT 0,
                connected_at  BIGINT       NOT NULL DEFAULT 0,
                kicked_at     BIGINT       NOT NULL DEFAULT 0,
                kick_count    INTEGER      NOT NULL DEFAULT 0
            )
            """
        )
        _exec("CREATE INDEX IF NOT EXISTS idx_ps_online ON player_sessions (online, last_seen)")
    else:
        _exec(
            """
            CREATE TABLE IF NOT EXISTS player_sessions (
                uid           TEXT PRIMARY KEY,
                device_id     TEXT NOT NULL DEFAULT '',
                device_name   TEXT NOT NULL DEFAULT '',
                platform      TEXT NOT NULL DEFAULT '',
                online        INTEGER NOT NULL DEFAULT 0,
                last_seen     INTEGER NOT NULL DEFAULT 0,
                connected_at  INTEGER NOT NULL DEFAULT 0,
                kicked_at     INTEGER NOT NULL DEFAULT 0,
                kick_count    INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        _exec("CREATE INDEX IF NOT EXISTS idx_ps_online ON player_sessions (online, last_seen)")
    _commit()
    _mark_schema_ready("session")


def _ensure_progress_tables() -> None:
    """Прогресс, профиль, друзья, заявки, подарки, дуэли."""
    if _schema_ready("progress"):
        return
    if _MODE == "postgres":
        _exec(
            """
            CREATE TABLE IF NOT EXISTS player_progress (
                uid          VARCHAR(128) PRIMARY KEY,
                payload      TEXT         NOT NULL,
                revision     BIGINT       NOT NULL DEFAULT 1,
                updated_at   BIGINT       NOT NULL DEFAULT 0,
                device_id    VARCHAR(128) NOT NULL DEFAULT ''
            )
            """
        )
        _exec(
            """
            CREATE TABLE IF NOT EXISTS player_profiles (
                uid            VARCHAR(128) PRIMARY KEY,
                nick           VARCHAR(64)  NOT NULL DEFAULT '',
                avatar_id      INTEGER      NOT NULL DEFAULT 1,
                cosmetic_frame VARCHAR(64)  NOT NULL DEFAULT 'frame_default',
                cosmetic_title VARCHAR(64)  NOT NULL DEFAULT '',
                cosmetic_banner VARCHAR(64) NOT NULL DEFAULT 'banner_default',
                friend_code    VARCHAR(16)  NOT NULL DEFAULT '',
                rating         INTEGER      NOT NULL DEFAULT 0,
                created_at     BIGINT       NOT NULL DEFAULT 0,
                last_online    BIGINT       NOT NULL DEFAULT 0
            )
            """
        )
        # Нормализованный код — производное значение от friend_code, поэтому
        # храним его не колонкой (это нарушало 3НФ), а индексом по выражению.
        _exec("CREATE INDEX IF NOT EXISTS idx_pp_code ON player_profiles (upper(replace(friend_code, '#', '')))")
        _exec("CREATE INDEX IF NOT EXISTS idx_pp_rating ON player_profiles (rating DESC)")
        _exec(
            """
            CREATE TABLE IF NOT EXISTS friend_links (
                uid_a      VARCHAR(128) NOT NULL,
                uid_b      VARCHAR(128) NOT NULL,
                created_at BIGINT       NOT NULL DEFAULT 0,
                PRIMARY KEY (uid_a, uid_b)
            )
            """
        )
        _exec("CREATE INDEX IF NOT EXISTS idx_fl_b ON friend_links (uid_b)")
        _exec(
            """
            CREATE TABLE IF NOT EXISTS friend_requests (
                from_uid   VARCHAR(128) NOT NULL,
                to_uid     VARCHAR(128) NOT NULL,
                from_nick  VARCHAR(64)  NOT NULL DEFAULT '',
                created_at BIGINT       NOT NULL DEFAULT 0,
                PRIMARY KEY (from_uid, to_uid)
            )
            """
        )
        _exec("CREATE INDEX IF NOT EXISTS idx_fr_to ON friend_requests (to_uid)")
        _exec(
            """
            CREATE TABLE IF NOT EXISTS friend_gifts (
                id         BIGSERIAL    PRIMARY KEY,
                gift_key   VARCHAR(160) NOT NULL UNIQUE,
                from_uid   VARCHAR(128) NOT NULL,
                from_nick  VARCHAR(64)  NOT NULL DEFAULT '',
                to_uid     VARCHAR(128) NOT NULL,
                gift_type  VARCHAR(32)  NOT NULL DEFAULT 'gold',
                gift_amount INTEGER     NOT NULL DEFAULT 0,
                claimed    BOOLEAN      NOT NULL DEFAULT FALSE,
                created_at BIGINT       NOT NULL DEFAULT 0
            )
            """
        )
        _exec("CREATE INDEX IF NOT EXISTS idx_fg_inbox ON friend_gifts (to_uid, claimed, id DESC)")
        _exec("CREATE INDEX IF NOT EXISTS idx_fg_cooldown ON friend_gifts (from_uid, to_uid, created_at DESC)")
        _exec(
            """
            CREATE TABLE IF NOT EXISTS duel_invites_db (
                invite_key VARCHAR(160) PRIMARY KEY,
                from_uid   VARCHAR(128) NOT NULL,
                from_nick  VARCHAR(64)  NOT NULL DEFAULT '',
                to_uid     VARCHAR(128) NOT NULL,
                mode       VARCHAR(40)  NOT NULL DEFAULT '',
                code       VARCHAR(32)  NOT NULL DEFAULT '',
                created_at BIGINT       NOT NULL DEFAULT 0
            )
            """
        )
        _exec("CREATE INDEX IF NOT EXISTS idx_di_inbox ON duel_invites_db (to_uid, created_at DESC)")
    else:
        _exec(
            """
            CREATE TABLE IF NOT EXISTS player_progress (
                uid          TEXT PRIMARY KEY,
                payload      TEXT NOT NULL,
                revision     INTEGER NOT NULL DEFAULT 1,
                updated_at   INTEGER NOT NULL DEFAULT 0,
                device_id    TEXT NOT NULL DEFAULT ''
            )
            """
        )
        _exec(
            """
            CREATE TABLE IF NOT EXISTS player_profiles (
                uid            TEXT PRIMARY KEY,
                nick           TEXT NOT NULL DEFAULT '',
                avatar_id      INTEGER NOT NULL DEFAULT 1,
                cosmetic_frame TEXT NOT NULL DEFAULT 'frame_default',
                cosmetic_title TEXT NOT NULL DEFAULT '',
                cosmetic_banner TEXT NOT NULL DEFAULT 'banner_default',
                friend_code    TEXT NOT NULL DEFAULT '',
                rating         INTEGER NOT NULL DEFAULT 0,
                created_at     INTEGER NOT NULL DEFAULT 0,
                last_online    INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        # Нормализованный код — производное значение от friend_code, поэтому
        # храним его не колонкой (это нарушало 3НФ), а индексом по выражению.
        _exec("CREATE INDEX IF NOT EXISTS idx_pp_code ON player_profiles (upper(replace(friend_code, '#', '')))")
        _exec("CREATE INDEX IF NOT EXISTS idx_pp_rating ON player_profiles (rating DESC)")
        _exec(
            """
            CREATE TABLE IF NOT EXISTS friend_links (
                uid_a TEXT NOT NULL, uid_b TEXT NOT NULL,
                created_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (uid_a, uid_b)
            )
            """
        )
        _exec("CREATE INDEX IF NOT EXISTS idx_fl_b ON friend_links (uid_b)")
        _exec(
            """
            CREATE TABLE IF NOT EXISTS friend_requests (
                from_uid TEXT NOT NULL, to_uid TEXT NOT NULL,
                from_nick TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (from_uid, to_uid)
            )
            """
        )
        _exec("CREATE INDEX IF NOT EXISTS idx_fr_to ON friend_requests (to_uid)")
        _exec(
            """
            CREATE TABLE IF NOT EXISTS friend_gifts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                gift_key TEXT NOT NULL UNIQUE,
                from_uid TEXT NOT NULL,
                from_nick TEXT NOT NULL DEFAULT '',
                to_uid TEXT NOT NULL,
                gift_type TEXT NOT NULL DEFAULT 'gold',
                gift_amount INTEGER NOT NULL DEFAULT 0,
                claimed INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        _exec("CREATE INDEX IF NOT EXISTS idx_fg_inbox ON friend_gifts (to_uid, claimed, id DESC)")
        _exec("CREATE INDEX IF NOT EXISTS idx_fg_cooldown ON friend_gifts (from_uid, to_uid, created_at DESC)")
        _exec(
            """
            CREATE TABLE IF NOT EXISTS duel_invites_db (
                invite_key TEXT PRIMARY KEY,
                from_uid TEXT NOT NULL,
                from_nick TEXT NOT NULL DEFAULT '',
                to_uid TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT '',
                code TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        _exec("CREATE INDEX IF NOT EXISTS idx_di_inbox ON duel_invites_db (to_uid, created_at DESC)")
    _commit()
    _mark_schema_ready("progress")


# ------------------------------------------------------------------ Сессии ----

def session_touch(uid: str, device_id: str = "", device_name: str = "",
                  platform: str = "") -> dict[str, Any]:
    """Отметить, что аккаунт сейчас играет с этого устройства.

    Возвращает {"online": bool, "replaced": bool, "previous_device": str}:
    replaced = True, если до этого аккаунт был активен на ДРУГОМ устройстве —
    вызывающий должен выкинуть старое соединение.
    """
    uid = str(uid or "").strip()
    if not uid:
        return {"online": False, "replaced": False, "previous_device": ""}
    device_id = str(device_id or "").strip()[:128]
    device_name = str(device_name or "").strip()[:DEVICE_NAME_MAX]
    platform = str(platform or "").strip()[:40]
    _ensure_profile_row(uid)
    now = int(time.time())
    with _LOCK:
        row = _exec(
            "SELECT device_id, device_name, online, last_seen FROM player_sessions WHERE uid=%s",
            (uid,),
            "one",
        )
        replaced = False
        previous_device = ""
        if row:
            prev_device, prev_name, was_online, last_seen = row[0], row[1], bool(row[2]), int(row[3] or 0)
            previous_device = str(prev_name or prev_device or "")
            fresh = (now - last_seen) <= SESSION_IDLE_SECONDS
            if was_online and fresh and device_id and prev_device and prev_device != device_id:
                replaced = True
        if row:
            _exec(
                "UPDATE player_sessions SET device_id=%s, device_name=%s, platform=%s, "
                "online=%s, last_seen=%s, connected_at=CASE WHEN online THEN connected_at ELSE %s END, "
                "kicked_at=%s, kick_count=kick_count+%s WHERE uid=%s",
                (device_id, device_name, platform, True, now, now,
                 now if replaced else int(row[3] and 0), 1 if replaced else 0, uid),
            )
        else:
            _exec(
                "INSERT INTO player_sessions(uid, device_id, device_name, platform, online, "
                "last_seen, connected_at, kicked_at, kick_count) VALUES (%s,%s,%s,%s,%s,%s,%s,0,0)",
                (uid, device_id, device_name, platform, True, now, now),
            )
        _commit()
    return {"online": True, "replaced": replaced, "previous_device": previous_device}


def session_heartbeat(uid: str) -> bool:
    """Продлить «онлайн». Дешёвая запись, дергается из hello и при отключении."""
    uid = str(uid or "").strip()
    if not uid:
        return False
    now = int(time.time())
    with _LOCK:
        _exec("UPDATE player_sessions SET online=%s, last_seen=%s WHERE uid=%s", (True, now, uid))
        _commit()
    return True


def session_end(uid: str) -> None:
    """Пометить аккаунт офлайн. Не удаляем строку: device_id нужен для вытеснения."""
    uid = str(uid or "").strip()
    if not uid:
        return
    now = int(time.time())
    with _LOCK:
        _exec("UPDATE player_sessions SET online=%s, last_seen=%s WHERE uid=%s", (False, now, uid))
        _commit()


def session_state(uid: str) -> dict[str, Any]:
    """Текущее состояние: онлайн ли, с какого устройства, когда видели."""
    uid = str(uid or "").strip()
    if not uid:
        return {"online": False}
    now = int(time.time())
    with _LOCK:
        row = _exec(
            "SELECT device_id, device_name, platform, online, last_seen, kick_count "
            "FROM player_sessions WHERE uid=%s",
            (uid,),
            "one",
        )
    if not row:
        return {"online": False, "device_id": "", "device_name": "", "platform": "",
                "last_seen": 0, "kick_count": 0}
    last_seen = int(row[4] or 0)
    online = bool(row[3]) and (now - last_seen) <= SESSION_IDLE_SECONDS
    return {
        "online": online,
        "device_id": str(row[0] or ""),
        "device_name": str(row[1] or ""),
        "platform": str(row[2] or ""),
        "last_seen": last_seen,
        "kick_count": int(row[5] or 0),
        "seconds_ago": max(0, now - last_seen),
    }


# ----------------------------------------------------------------- Прогресс ---

def progress_get(uid: str) -> dict[str, Any]:
    """Снимок прогресса. Пустой payload = у игрока ещё нет сохранения."""
    uid = str(uid or "").strip()
    if not uid:
        return {"payload": "", "revision": 0, "updated_at": 0}
    with _LOCK:
        row = _exec(
            "SELECT payload, revision, updated_at FROM player_progress WHERE uid=%s",
            (uid,),
            "one",
        )
    if not row:
        return {"payload": "", "revision": 0, "updated_at": 0}
    return {"payload": str(row[0] or ""), "revision": int(row[1] or 0), "updated_at": int(row[2] or 0)}


def progress_put(uid: str, payload: str, device_id: str = "", client_revision: int = -1) -> dict[str, Any]:
    """Сохранить прогресс.

    client_revision — ревизия, на которой основывался клиент. Если сервер уже
    ушёл вперёд, возвращаем conflict=True и текущий снимок: молча затирать
    чужое сохранение нельзя, иначе игра на двух устройствах теряет прогресс.
    client_revision = -1 значит «сохранить в любом случае» (первая запись).
    """
    uid = str(uid or "").strip()
    payload = str(payload or "")
    if not uid:
        return {"ok": False, "error": "invalid_uid"}
    if len(payload) > PROGRESS_MAX_CHARS:
        return {"ok": False, "error": "payload_too_large", "max": PROGRESS_MAX_CHARS}
    # На player_progress.uid висит внешний ключ на профиль.
    _ensure_profile_row(uid)
    now = int(time.time())
    with _LOCK:
        row = _exec("SELECT revision FROM player_progress WHERE uid=%s", (uid,), "one")
        current = int(row[0] or 0) if row else 0
        if row and client_revision >= 0 and client_revision != current:
            return {
                "ok": False,
                "conflict": True,
                "error": "revision_conflict",
                "revision": current,
                "payload": str(_exec(
                    "SELECT payload FROM player_progress WHERE uid=%s", (uid,), "one")[0] or ""),
            }
        revision = current + 1
        if row:
            _exec(
                "UPDATE player_progress SET payload=%s, revision=%s, updated_at=%s, device_id=%s WHERE uid=%s",
                (payload, revision, now, str(device_id)[:128], uid),
            )
        else:
            _exec(
                "INSERT INTO player_progress(uid, payload, revision, updated_at, device_id) "
                "VALUES (%s,%s,%s,%s,%s)",
                (uid, payload, revision, now, str(device_id)[:128]),
            )
        _commit()
    return {"ok": True, "revision": revision, "updated_at": now}


# ----------------------------------------------------------------- Профиль ----

def profile_upsert(uid: str, nick: str = "", avatar_id: int = 1, cosmetic_frame: str = "",
                   cosmetic_title: str = "", cosmetic_banner: str = "", friend_code: str = "",
                   rating: int = -1) -> dict[str, Any]:
    """Публичная часть профиля. Обновляем только переданные поля."""
    uid = str(uid or "").strip()
    if not uid:
        return {"ok": False, "error": "invalid_uid"}
    now = int(time.time())
    nick_changed = False
    with _LOCK:
        row = _exec("SELECT uid, created_at, nick FROM player_profiles WHERE uid=%s", (uid,), "one")
        if not row:
            _exec(
                "INSERT INTO player_profiles(uid, nick, avatar_id, cosmetic_frame, cosmetic_title, "
                "cosmetic_banner, friend_code, rating, created_at, last_online) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (uid, str(nick)[:64], int(avatar_id or 1), str(cosmetic_frame or "frame_default")[:64],
                 str(cosmetic_title or "")[:64], str(cosmetic_banner or "banner_default")[:64],
                 str(friend_code or "")[:16], max(0, rating if rating >= 0 else 0), now, now),
            )
        else:
            sets = ["last_online=%s"]
            params: list[Any] = [now]
            if nick:
                sets.append("nick=%s"); params.append(str(nick)[:64])
                nick_changed = str(nick)[:64] != str(row[2] or "")
            if avatar_id:
                sets.append("avatar_id=%s"); params.append(int(avatar_id))
            if cosmetic_frame:
                sets.append("cosmetic_frame=%s"); params.append(str(cosmetic_frame)[:64])
            if cosmetic_title:
                sets.append("cosmetic_title=%s"); params.append(str(cosmetic_title)[:64])
            if cosmetic_banner:
                sets.append("cosmetic_banner=%s"); params.append(str(cosmetic_banner)[:64])
            if friend_code:
                sets.append("friend_code=%s"); params.append(str(friend_code)[:16])
            if rating >= 0:
                sets.append("rating=%s"); params.append(int(rating))
            params.append(uid)
            _exec("UPDATE player_profiles SET " + ", ".join(sets) + " WHERE uid=%s", tuple(params))
        _commit()
        # Игрок сменил ник — обновляем кэши в переписке, заявках, клане.
        if nick_changed:
            _propagate_nick(uid, str(nick)[:64])
        row = _exec(
            "SELECT uid, nick, avatar_id, cosmetic_frame, cosmetic_title, cosmetic_banner, "
            "friend_code, rating, created_at, last_online FROM player_profiles WHERE uid=%s",
            (uid,),
            "one",
        )
    return {"ok": True, "profile": _profile_row(row)}


def _profile_row(row) -> dict[str, Any]:
    if not row:
        return {}
    return {
        "uid": str(row[0]), "nick": str(row[1] or ""), "avatar_id": int(row[2] or 1),
        "cosmetic_frame": str(row[3] or "frame_default"),
        "cosmetic_title": str(row[4] or ""),
        "cosmetic_banner": str(row[5] or "banner_default"),
        "friend_code": str(row[6] or ""), "rating": int(row[7] or 0),
        "created_at": int(row[8] or 0), "last_online": int(row[9] or 0),
    }


def profile_deck_save(uid: str, deck: list, spell: str = "") -> dict[str, Any]:
    """Колода для копирования друзьями: 4 id башен + активное заклинание."""
    uid = str(uid or "").strip()
    if not uid:
        return {"ok": False, "error": "invalid_uid"}
    clean = [str(x)[:64] for x in (deck or [])][:4]
    _ensure_profile_row(uid)
    with _LOCK:
        # Таблицу создаём на месте: раньше колода падала на пустой БД.
        _ensure_deck_table()
        _exec("INSERT INTO player_decks(uid, deck_json, spell, updated_at) VALUES (%s,%s,%s,%s) "
              "ON CONFLICT (uid) DO UPDATE SET deck_json=%s, spell=%s, updated_at=%s"
              if _MODE == "postgres" else
              "INSERT INTO player_decks(uid, deck_json, spell, updated_at) VALUES (%s,%s,%s,%s) "
              "ON CONFLICT(uid) DO UPDATE SET deck_json=%s, spell=%s, updated_at=%s",
              (uid, json.dumps(clean), str(spell or "")[:64], int(time.time()),
               json.dumps(clean), str(spell or "")[:64], int(time.time())))
        _commit()
    return {"ok": True, "deck": clean}


def profile_deck_get(uid: str) -> dict[str, Any]:
    uid = str(uid or "").strip()
    if not uid:
        return {"deck": [], "spell": ""}
    with _LOCK:
        _ensure_deck_table()
        row = _exec("SELECT deck_json, spell FROM player_decks WHERE uid=%s", (uid,), "one")
    if not row:
        return {"deck": [], "spell": ""}
    try:
        deck = json.loads(row[0] or "[]")
    except (TypeError, ValueError):
        deck = []
    return {"deck": deck if isinstance(deck, list) else [], "spell": str(row[1] or "")}


def profile_get(uid: str) -> dict[str, Any]:
    uid = str(uid or "").strip()
    if not uid:
        return {}
    with _LOCK:
        row = _exec(
            "SELECT uid, nick, avatar_id, cosmetic_frame, cosmetic_title, cosmetic_banner, "
            "friend_code, rating, created_at, last_online FROM player_profiles WHERE uid=%s",
            (uid,),
            "one",
        )
    return _profile_row(row)


def profile_batch(uids: list) -> list:
    """Профили пачкой — для списка друзей, чтобы не ходить в базу N раз."""
    clean = [str(u).strip() for u in (uids or []) if str(u).strip()][:200]
    if not clean:
        return []
    placeholders = ",".join(["%s"] * len(clean))
    with _LOCK:
        rows = _exec(
            "SELECT uid, nick, avatar_id, cosmetic_frame, cosmetic_title, cosmetic_banner, "
            "friend_code, rating, created_at, last_online FROM player_profiles "
            f"WHERE uid IN ({placeholders})",
            tuple(clean),
            "all",
        )
    return [_profile_row(r) for r in (rows or [])]


def profile_top(limit: int = 100) -> list[dict[str, Any]]:
    """Общий рейтинг: топ игроков по очкам. Раньше это была коллекция
    leaderboard в Firestore, которую читали целиком на каждом экране."""
    limit = max(1, min(int(limit or 100), 200))
    with _LOCK:
        rows = _exec(
            "SELECT uid, nick, avatar_id, cosmetic_frame, cosmetic_title, cosmetic_banner, "
            "friend_code, rating, created_at, last_online FROM player_profiles "
            "WHERE rating > 0 ORDER BY rating DESC LIMIT %s",
            (limit,), "all",
        )
    return [_profile_row(r) for r in (rows or [])]


def profile_find_by_code(code: str) -> dict[str, Any]:
    norm = str(code or "").replace("#", "").strip()[:16]
    if not norm:
        return {}
    with _LOCK:
        row = _exec(
            "SELECT uid, nick, avatar_id, cosmetic_frame, cosmetic_title, cosmetic_banner, "
            "friend_code, rating, created_at, last_online FROM player_profiles "
            "WHERE upper(replace(friend_code, '#', ''))=%s",
            (norm,),
            "one",
        )
    return _profile_row(row)


# ------------------------------------------------------------------ Друзья ----

def _friend_pair(uid_a: str, uid_b: str) -> tuple[str, str]:
    a, b = str(uid_a).strip(), str(uid_b).strip()
    return (a, b) if a <= b else (b, a)


def friend_request_send(from_uid: str, to_uid: str, from_nick: str = "") -> tuple[bool, str]:
    a, b = str(from_uid or "").strip(), str(to_uid or "").strip()
    if not a or not b or a == b:
        return False, "invalid_target"
    _ensure_profile_row(a, from_nick)
    _ensure_profile_row(b)
    now = int(time.time())
    with _LOCK:
        if _exec("SELECT 1 FROM friend_links WHERE uid_a=%s AND uid_b=%s",
                 _friend_pair(a, b), "one"):
            return False, "already_friends"
        if _exec("SELECT 1 FROM friend_requests WHERE from_uid=%s AND to_uid=%s", (a, b), "one"):
            return False, "already_requested"
        # Встречная заявка = мгновенная дружба, без лишнего шага.
        if _exec("SELECT 1 FROM friend_requests WHERE from_uid=%s AND to_uid=%s", (b, a), "one"):
            _exec("DELETE FROM friend_requests WHERE from_uid=%s AND to_uid=%s", (b, a))
            lo, hi = _friend_pair(a, b)
            _exec("INSERT INTO friend_links(uid_a, uid_b, created_at) VALUES (%s,%s,%s)",
                  (lo, hi, now), )
            _commit()
            return True, "mutual_friends"
        _exec("INSERT INTO friend_requests(from_uid, to_uid, from_nick, created_at) VALUES (%s,%s,%s,%s)",
              (a, b, str(from_nick or "")[:64], now))
        _commit()
    return True, "sent"


def friend_request_list(uid: str) -> dict[str, list]:
    """Входящие и исходящие заявки. Поля названы так, как их ждёт клиент
    (from_uid/to_uid/timestamp/from_nickname), чтобы слой друзей в Godot
    не переводил два разных формата."""
    uid = str(uid or "").strip()
    if not uid:
        return {"incoming": [], "outgoing": []}
    with _LOCK:
        incoming = _exec(
            "SELECT from_uid, from_nick, created_at FROM friend_requests WHERE to_uid=%s ORDER BY created_at DESC",
            (uid,), "all")
        outgoing = _exec(
            "SELECT to_uid, created_at FROM friend_requests WHERE from_uid=%s ORDER BY created_at DESC",
            (uid,), "all")
        nick_rows = _exec(
            "SELECT uid, nick, friend_code, avatar_id, last_online FROM player_profiles WHERE uid IN ("
            "SELECT from_uid FROM friend_requests WHERE to_uid=%s) OR uid IN ("
            "SELECT to_uid FROM friend_requests WHERE from_uid=%s)",
            (uid, uid), "all")
    profiles = {str(r[0]): r for r in (nick_rows or [])}

    def _peer_fields(peer_uid: str) -> dict[str, Any]:
        row = profiles.get(peer_uid)
        if not row:
            return {"nick": "", "friend_code": "", "avatar_id": 1, "last_online": 0}
        return {"nick": str(row[1] or ""), "friend_code": str(row[2] or ""),
                "avatar_id": int(row[3] or 1), "last_online": int(row[4] or 0)}

    in_items = []
    for r in (incoming or []):
        peer = str(r[0])
        extra = _peer_fields(peer)
        in_items.append({
            "from_uid": peer,
            "from_nickname": extra["nick"] or str(r[1] or ""),
            "from_code": extra["friend_code"],
            "from_avatar_id": extra["avatar_id"],
            "to_uid": uid,
            "timestamp": int(r[2] or 0),
        })
    out_items = []
    for r in (outgoing or []):
        peer = str(r[0])
        extra = _peer_fields(peer)
        out_items.append({
            "from_uid": uid,
            "to_uid": peer,
            "to_nickname": extra["nick"],
            "to_code": extra["friend_code"],
            "timestamp": int(r[1] or 0),
        })
    return {"incoming": in_items, "outgoing": out_items}


def friend_request_accept(uid: str, from_uid: str) -> tuple[bool, str]:
    _ensure_profile_row(str(uid or "").strip())
    _ensure_profile_row(str(from_uid or "").strip())
    uid, from_uid = str(uid or "").strip(), str(from_uid or "").strip()
    if not uid or not from_uid:
        return False, "invalid_target"
    now = int(time.time())
    with _LOCK:
        if not _exec("SELECT 1 FROM friend_requests WHERE from_uid=%s AND to_uid=%s", (from_uid, uid), "one"):
            return False, "request_not_found"
        _exec("DELETE FROM friend_requests WHERE from_uid=%s AND to_uid=%s", (from_uid, uid))
        lo, hi = _friend_pair(uid, from_uid)
        _exec("INSERT INTO friend_links(uid_a, uid_b, created_at) VALUES (%s,%s,%s) "
              "ON CONFLICT (uid_a, uid_b) DO NOTHING" if _MODE == "postgres"
              else "INSERT OR IGNORE INTO friend_links(uid_a, uid_b, created_at) VALUES (%s,%s,%s)",
              (lo, hi, now))
        _commit()
    return True, "accepted"


def friend_request_decline(uid: str, from_uid: str) -> tuple[bool, str]:
    uid, from_uid = str(uid or "").strip(), str(from_uid or "").strip()
    with _LOCK:
        _exec("DELETE FROM friend_requests WHERE from_uid=%s AND to_uid=%s", (from_uid, uid))
        _commit()
    return True, "declined"


def friend_remove(uid: str, other_uid: str) -> tuple[bool, str]:
    with _LOCK:
        _exec("DELETE FROM friend_links WHERE uid_a=%s AND uid_b=%s",
              _friend_pair(uid, other_uid))
        _commit()
    return True, "removed"


def friend_list(uid: str) -> list[str]:
    """UID всех друзей одной пачкой."""
    uid = str(uid or "").strip()
    if not uid:
        return []
    with _LOCK:
        rows = _exec(
            "SELECT uid_b FROM friend_links WHERE uid_a=%s "
            "UNION SELECT uid_a FROM friend_links WHERE uid_b=%s",
            (uid, uid), "all")
    return [str(r[0]) for r in (rows or [])]


def friend_are_friends(uid_a: str, uid_b: str) -> bool:
    if not uid_a or not uid_b:
        return False
    with _LOCK:
        return bool(_exec("SELECT 1 FROM friend_links WHERE uid_a=%s AND uid_b=%s",
                          _friend_pair(uid_a, uid_b), "one"))


# ----------------------------------------------------------------- Подарки ----

GIFT_COOLDOWN_SECONDS = 12 * 3600
GIFT_DAILY_LIMIT = 10


def gift_send(from_uid: str, from_nick: str, to_uid: str, gift_type: str = "gold",
              gift_amount: int = 50, gift_key: str = "") -> tuple[bool, str, dict[str, Any]]:
    """Подарок другу. Кулдаун и лимит считаем на сервере, клиенту не верим."""
    from_uid, to_uid = str(from_uid or "").strip(), str(to_uid or "").strip()
    _ensure_profile_row(from_uid, str(from_nick or ""))
    _ensure_profile_row(to_uid)
    if not from_uid or not to_uid or from_uid == to_uid:
        return False, "invalid_target", {}
    if not friend_are_friends(from_uid, to_uid):
        return False, "not_friends", {}
    now = int(time.time())
    key = str(gift_key or "").strip()[:160] or f"{from_uid}:{to_uid}:{now}"
    with _LOCK:
        if _exec("SELECT 1 FROM friend_gifts WHERE gift_key=%s", (key,), "one"):
            return False, "duplicate", {}
        last = _exec("SELECT created_at FROM friend_gifts WHERE from_uid=%s AND to_uid=%s "
                     "ORDER BY created_at DESC", (from_uid, to_uid), "one")
        if last and now - int(last[0] or 0) < GIFT_COOLDOWN_SECONDS:
            return False, "cooldown", {"retry_after": GIFT_COOLDOWN_SECONDS - (now - int(last[0]))}
        today = _exec("SELECT COUNT(*) FROM friend_gifts WHERE from_uid=%s AND created_at>=%s",
                      (from_uid, now - 86400), "one")
        if today and int(today[0] or 0) >= GIFT_DAILY_LIMIT:
            return False, "daily_limit", {}
        _exec(
            "INSERT INTO friend_gifts(gift_key, from_uid, from_nick, to_uid, gift_type, gift_amount, claimed, created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (key, from_uid, str(from_nick or "")[:64], to_uid, str(gift_type)[:32], int(gift_amount), False, now))
        _commit()
    return True, "sent", {"gift_key": key, "created_at": now}


def gift_inbox(uid: str, limit: int = 50) -> list[dict[str, Any]]:
    uid = str(uid or "").strip()
    if not uid:
        return []
    with _LOCK:
        rows = _exec(
            "SELECT id, gift_key, from_uid, from_nick, gift_type, gift_amount, created_at "
            "FROM friend_gifts WHERE to_uid=%s AND claimed=%s ORDER BY id DESC LIMIT %s"
            if _MODE == "postgres" else
            "SELECT id, gift_key, from_uid, from_nick, gift_type, gift_amount, created_at "
            "FROM friend_gifts WHERE to_uid=%s AND claimed=%s ORDER BY id DESC LIMIT %s",
            (uid, False, int(limit)), "all")
    # id отдаём и числом, и строкой: клиент хранит gift_id как String,
    # а claim принимает оба варианта.
    items = [{"id": int(r[0]), "gift_key": str(r[1]), "from_uid": str(r[2]),
              "from_nick": str(r[3] or ""), "gift_type": str(r[4]),
              "gift_amount": int(r[5] or 0), "created_at": int(r[6] or 0),
              "to_uid": uid} for r in (rows or [])]
    return _apply_current_nicks(items, "from_uid", "from_nick")


def gift_claim(uid: str, gift_id: int) -> tuple[bool, str, dict[str, Any]]:
    """Забрать подарок. Повторная выдача невозможна: UPDATE ... WHERE claimed=false."""
    uid = str(uid or "").strip()
    with _LOCK:
        row = _exec("SELECT from_uid, from_nick, gift_type, gift_amount, claimed, gift_key "
                    "FROM friend_gifts WHERE id=%s AND to_uid=%s", (int(gift_id), uid), "one")
        if not row:
            return False, "not_found", {}
        if bool(row[4]):
            return False, "already_claimed", {}
        _exec("UPDATE friend_gifts SET claimed=%s WHERE id=%s AND to_uid=%s AND claimed=%s",
              (True, int(gift_id), uid, False))
        _commit()
    return True, "claimed", {"from_uid": str(row[0]), "from_nick": str(row[1] or ""),
                             "gift_type": str(row[2]), "gift_amount": int(row[3] or 0),
                             "gift_key": str(row[5])}


# ------------------------------------------------------------------- Дуэли ----

DUEL_INVITE_TTL = 600  # 10 минут


def duel_invite_send(from_uid: str, from_nick: str, to_uid: str, mode: str = "",
                     code: str = "", invite_key: str = "") -> tuple[bool, str, dict[str, Any]]:
    from_uid, to_uid = str(from_uid or "").strip(), str(to_uid or "").strip()
    _ensure_profile_row(from_uid, str(from_nick or ""))
    _ensure_profile_row(to_uid)
    if not from_uid or not to_uid or from_uid == to_uid:
        return False, "invalid_target", {}
    now = int(time.time())
    key = str(invite_key or "").strip()[:160] or f"{from_uid}:{to_uid}:{now}"
    with _LOCK:
        _exec("DELETE FROM duel_invites_db WHERE created_at < %s", (now - DUEL_INVITE_TTL,))
        if _exec("SELECT 1 FROM duel_invites_db WHERE invite_key=%s", (key,), "one"):
            return False, "duplicate", {}
        _exec(
            "INSERT INTO duel_invites_db(invite_key, from_uid, from_nick, to_uid, mode, code, created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (key, from_uid, str(from_nick or "")[:64], to_uid, str(mode or "")[:40], str(code or "")[:32], now))
        _commit()
    return True, "sent", {"invite_key": key, "created_at": now}


def duel_invite_inbox(uid: str) -> list[dict[str, Any]]:
    uid = str(uid or "").strip()
    if not uid:
        return []
    now = int(time.time())
    with _LOCK:
        rows = _exec(
            "SELECT invite_key, from_uid, from_nick, mode, code, created_at "
            "FROM duel_invites_db WHERE to_uid=%s AND created_at>=%s ORDER BY created_at DESC",
            (uid, now - DUEL_INVITE_TTL), "all")
    # to_uid в ответе тоже нужен: клиент фильтрует по нему свою очередь.
    items = [{"invite_key": str(r[0]), "from_uid": str(r[1]), "from_nick": str(r[2] or ""),
              "mode": str(r[3] or ""), "code": str(r[4] or ""), "created_at": int(r[5] or 0),
              "timestamp": int(r[5] or 0), "to_uid": uid}
             for r in (rows or [])]
    return _apply_current_nicks(items, "from_uid", "from_nick")


def duel_invite_delete(uid: str, invite_key: str) -> tuple[bool, str]:
    with _LOCK:
        _exec("DELETE FROM duel_invites_db WHERE invite_key=%s AND (to_uid=%s OR from_uid=%s)",
              (str(invite_key or "")[:160], str(uid or ""), str(uid or "")))
        _commit()
    return True, "deleted"


def _ensure_deck_table() -> None:
    if _schema_ready("deck"):
        return
    if _MODE == "postgres":
        _exec("CREATE TABLE IF NOT EXISTS player_decks ("
              "uid TEXT PRIMARY KEY, deck_json TEXT NOT NULL DEFAULT '[]', "
              "spell TEXT NOT NULL DEFAULT '', updated_at BIGINT NOT NULL DEFAULT 0)")
    else:
        _exec("CREATE TABLE IF NOT EXISTS player_decks ("
              "uid TEXT PRIMARY KEY, deck_json TEXT NOT NULL DEFAULT '[]', "
              "spell TEXT NOT NULL DEFAULT '', updated_at INTEGER NOT NULL DEFAULT 0)")
    _commit()
    _mark_schema_ready("deck")


# ------------------------------------------------------- внешние ключи ----
# Ссылочная целостность в базе: без них строка «висела» на несуществующем
# игроке (например, сообщение от удалённого аккаунта или подарок без профиля).
# Перед добавлением ограничений строки-сироты либо получают профиль-заглушку,
# либо удаляются — чтобы миграция не падала на существующих данных.

# Чеки и история активаций — это аудит: если игрока удалили, запись «кто и когда
# получил награду» обязана остаться. Поэтому для этих таблиц каскада нет.
HISTORY_TABLES: frozenset[str] = frozenset({"promo_redemptions", "reward_receipts", "economy_receipts"})


def _fk_on_delete(table: str) -> str:
    return "" if table in HISTORY_TABLES else " ON DELETE CASCADE"


FK_USER_TABLES: tuple[tuple[str, str], ...] = (
    ("friend_messages", "from_uid"), ("friend_messages", "to_uid"),
    ("friend_requests", "from_uid"), ("friend_requests", "to_uid"),
    ("friend_gifts", "from_uid"), ("friend_gifts", "to_uid"),
    ("friend_links", "uid_a"), ("friend_links", "uid_b"),
    ("duel_invites_db", "from_uid"), ("duel_invites_db", "to_uid"),
    ("player_decks", "uid"), ("player_progress", "uid"), ("player_sessions", "uid"),
    ("daily_gifts", "uid"),
    ("referral_progress", "uid"), ("referrals", "invitee_uid"), ("referrals", "inviter_uid"),
    ("referral_claims", "inviter_uid"), ("referral_claims", "invitee_uid"),
    ("reward_wallets", "uid"), ("reward_skins", "uid"), ("reward_receipts", "uid"),
    ("promo_redemptions", "uid"),
    ("economy_players", "uid"), ("economy_cards", "uid"), ("economy_campaign", "uid"),
    ("economy_card_bank", "uid"), ("economy_battles", "uid"), ("economy_receipts", "uid"),
    ("exchange_limits", "uid"),
    ("clans", "owner_uid"), ("clan_members", "uid"), ("clan_messages", "from_uid"),
    ("clan_card_requests", "uid"),
)

FK_OTHER: tuple[tuple[str, str, str, str], ...] = (
    ("clan_members", "clan_id", "clans", "id"),
    ("clan_messages", "clan_id", "clans", "id"),
    ("clan_card_requests", "clan_id", "clans", "id"),
    ("promo_redemptions", "code", "promo_codes", "code"),
    ("reward_receipts", "code", "promo_codes", "code"),
)


def _table_exists(name: str) -> bool:
    if _MODE == "postgres":
        # Без префикса схемы: имя ищется по search_path (прод — public,
        # интеграционные тесты — схема td_test).
        return bool(_exec("SELECT to_regclass(%s)", (name,), "one")[0])
    return bool(_exec("SELECT 1 FROM sqlite_master WHERE type='table' AND name=%s", (name,), "one"))


def _existing_fk_names() -> set[str]:
    if _MODE != "postgres":
        return set()
    # Только текущая схема: в тестовой схеме td_test лежат одноимённые
    # ограничения, и без фильтра миграция считала бы их уже созданными.
    rows = _exec(
        "SELECT conname FROM pg_constraint WHERE contype='f' "
        "AND connamespace = current_schema()::regnamespace", (), "all") or []
    return {str(r[0]) for r in rows}


def _fix_history_cascades() -> int:
    """Убирает ON DELETE CASCADE у ограничений на таблицах-историях."""
    fixed = 0
    if _MODE != "postgres":
        return 0
    for table in HISTORY_TABLES:
        if not _table_exists(table):
            continue
        rows = _exec(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE contype='f' AND conrelid = %s::regclass "
            "AND connamespace = current_schema()::regnamespace",
            (table,), "all",
        ) or []
        for conname, definition in rows:
            if "CASCADE" not in str(definition).upper():
                continue
            try:
                _exec(f"ALTER TABLE {table} DROP CONSTRAINT {conname}")
                _exec(f"ALTER TABLE {table} ADD CONSTRAINT {conname} "
                      f"FOREIGN KEY ({_fk_column(table, str(conname))}) "
                      f"REFERENCES {_fk_target(str(definition))}")
                fixed += 1
                print(f"[ChatStore] {table}.{conname}: CASCADE → NO ACTION (история защищена)")
            except Exception as exc:
                print(f"[ChatStore] не удалось поправить {table}.{conname}: {exc}")
    _commit()
    return fixed


def _fk_column(table: str, conname: str) -> str:
    if conname.startswith(f"fk_{table}_"):
        return conname[len(f"fk_{table}_"):]
    row = _exec(
        "SELECT a.attname FROM pg_constraint c "
        "JOIN unnest(c.conkey) k(attnum) ON TRUE "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum "
        "WHERE c.conname = %s AND c.conrelid = %s::regclass", (conname, table), "one",
    )
    return str(row[0]) if row else ""


def _fk_target(definition: str) -> str:
    """«FOREIGN KEY (uid) REFERENCES player_profiles(uid) ON DELETE CASCADE»
    → «player_profiles(uid)»."""
    text = str(definition)
    idx = text.upper().find("REFERENCES ")
    tail = text[idx + len("REFERENCES "):] if idx >= 0 else ""
    for stop in (" ON DELETE", " ON UPDATE", " NOT DEFERRABLE", " DEFERRABLE"):
        pos = tail.upper().find(stop)
        if pos >= 0:
            tail = tail[:pos]
    return tail.strip()


def ensure_foreign_keys() -> dict[str, Any]:
    """Приводит базу к ссылочной целостности. Идемпотентно, вызывается на старте."""
    _init_db()
    _ensure_progress_tables()
    if _MODE != "postgres":
        # SQLite (только локальная разработка) остаётся без FK: там нужна
        # перестройка таблиц, а данные и так живут в PostgreSQL.
        return {"mode": _MODE, "added": 0, "backfilled": 0, "skipped": True}

    ts = int(time.time())
    backfilled = 0
    for table, col in FK_USER_TABLES:
        if not _table_exists(table):
            continue
        # Заглушка профиля для всех uid, на которые уже кто-то ссылается.
        with _PG_CONN.cursor() as cur:
            cur.execute(
                f"INSERT INTO player_profiles(uid, nick, avatar_id, cosmetic_frame, cosmetic_title, "
                f"cosmetic_banner, friend_code, rating, created_at, last_online) "
                f"SELECT DISTINCT t.{col}, '', 1, 'frame_default', '', 'banner_default', '', 0, %s, %s "
                f"FROM {table} t WHERE COALESCE(t.{col}, '') <> '' "
                f"AND NOT EXISTS (SELECT 1 FROM player_profiles p WHERE p.uid = t.{col}) "
                f"ON CONFLICT (uid) DO NOTHING",
                (ts, ts),
            )
            backfilled += max(0, cur.rowcount or 0)
    _commit()

    added = 0
    known = _existing_fk_names()
    # Раньше все ссылки были ON DELETE CASCADE, в том числе на чеки промокодов:
    # удаление профиля стирало историю «игрок n активировал код m». Исправляем.
    _fix_history_cascades()
    for table, col in FK_USER_TABLES:
        if not _table_exists(table):
            continue
        name = f"fk_{table}_{col}"
        # Строки-сироты удаляем: иначе ALTER TABLE упадёт.
        _exec(f"DELETE FROM {table} t WHERE COALESCE(t.{col}, '') <> '' "
              f"AND NOT EXISTS (SELECT 1 FROM player_profiles p WHERE p.uid = t.{col})")
        if name in known:
            continue
        try:
            _exec(f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({col}) "
                  f"REFERENCES player_profiles(uid){_fk_on_delete(table)}")
            added += 1
            known.add(name)
        except Exception as exc:
            print(f"[ChatStore] FK {name} не добавлен: {exc}")
    for table, col, ref_table, ref_col in FK_OTHER:
        if not (_table_exists(table) and _table_exists(ref_table)):
            continue
        name = f"fk_{table}_{col}"
        _exec(f"DELETE FROM {table} t WHERE t.{col} IS NOT NULL "
              f"AND NOT EXISTS (SELECT 1 FROM {ref_table} r WHERE CAST(r.{ref_col} AS TEXT) = CAST(t.{col} AS TEXT))")
        if name in known:
            continue
        try:
            _exec(f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({col}) "
                  f"REFERENCES {ref_table}({ref_col})")
            added += 1
            known.add(name)
        except Exception as exc:
            print(f"[ChatStore] FK {name} не добавлен: {exc}")
    _commit()
    return {"mode": _MODE, "added": added, "backfilled": backfilled}


def ensure_game_tables() -> None:
    """Создать все таблицы игры разом. Вызывается на старте сервера."""
    _init_db()
    _ensure_session_table()
    _ensure_progress_tables()
    _ensure_deck_table()
    _ensure_daily_tables()
    try:
        # Ссылочная целостность: профили-заглушки + ограничения.
        ensure_foreign_keys()
    except Exception as exc:
        print(f"[ChatStore] Внешние ключи не применены: {exc}")
