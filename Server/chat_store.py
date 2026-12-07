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

_LOCK = threading.RLock()
_CLAN_TX = threading.local()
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


def _ensure_promo_tables() -> None:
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
        _SQLITE_CONN.commit()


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
            _exec("UPDATE promo_codes SET uses_count=uses_count+1 WHERE code = %s", (code,))
            conn.commit()
            return True, "ok", {"code": code, "reward_gold": int(gold), "reward_diamonds": int(diamonds), "reward_cards": cards, "reward_cosmetics": cosmetics}
        except Exception:
            conn.rollback()
            raise
        finally:
            if is_pg:
                conn.autocommit = True


def _ensure_referral_tables() -> None:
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


def referral_bind(invitee_uid: str, inviter_uid: str, invitee_nick: str = "Player") -> tuple[bool, str]:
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
    return True, "ok"


def referral_sync(uid: str, nick: str, campaign_3stars: int, glory_level: int, pvp_wins: int) -> None:
    uid = str(uid or "").strip()
    if not uid:
        return
    nick = str(nick or "Player").strip()[:32] or "Player"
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


def referral_claim(inviter_uid: str, invitee_uid: str, milestone_id: str) -> tuple[bool, str]:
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
        if _MODE == "postgres":
            with _PG_CONN.cursor() as cur:
                cur.execute(
                    "INSERT INTO referral_claims (inviter_uid, invitee_uid, milestone_id, claimed_at) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (inviter_uid, invitee_uid, milestone_id, now),
                )
            _PG_CONN.commit()
        else:
            assert _SQLITE_CONN is not None
            _SQLITE_CONN.execute(
                "INSERT OR IGNORE INTO referral_claims (inviter_uid, invitee_uid, milestone_id, claimed_at) VALUES (?, ?, ?, ?)",
                (inviter_uid, invitee_uid, milestone_id, now),
            )
            _SQLITE_CONN.commit()
    return True, "ok"


def _ensure_clan_tables() -> None:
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
            """
        )
        _SQLITE_CONN.commit()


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
        _SQLITE_CONN.commit()


def clan_my(uid: str) -> dict[str, Any]:
    uid = str(uid or "").strip()
    if not uid:
        return {"clan": None}
    with _LOCK:
        _ensure_clan_tables()
        m = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (uid,), "one")
        if not m:
            return {"clan": None}
        cid, my_role = int(m[0]), str(m[1])
        c = _exec("SELECT id, name, owner_uid FROM clans WHERE id = %s", (cid,), "one")
        if not c:
            return {"clan": None}
        members_rows = _exec("SELECT uid, nick, role FROM clan_members WHERE clan_id = %s ORDER BY role DESC, joined_at ASC", (cid,), "all")
        msgs_rows = _exec("SELECT from_uid, from_nick, text, created_at FROM clan_messages WHERE clan_id = %s ORDER BY id DESC LIMIT 50", (cid,), "all")
        req_rows = _exec("SELECT id, uid, nick, card_id, rarity, amount_got, amount_max, created_at FROM clan_card_requests WHERE clan_id = %s AND amount_got < amount_max ORDER BY id DESC LIMIT 20", (cid,), "all")
        return {
            "clan": {"id": int(c[0]), "name": str(c[1]), "owner_uid": str(c[2]), "my_role": my_role},
            "members": [{"uid": str(r[0]), "nick": str(r[1]), "role": str(r[2])} for r in members_rows],
            "messages": [{"from_uid": str(r[0]), "from_nick": str(r[1]), "text": str(r[2]), "ts": int(r[3])} for r in reversed(msgs_rows)],
            "requests": [{"id": int(r[0]), "uid": str(r[1]), "nick": str(r[2]), "card_id": str(r[3]), "rarity": str(r[4]), "got": int(r[5]), "max": int(r[6]), "ts": int(r[7])} for r in req_rows],
        }


def clan_search(query: str) -> list[dict[str, Any]]:
    q_str = "%" + str(query or "").strip() + "%"
    with _LOCK:
        _ensure_clan_tables()
        rows = _exec(
            "SELECT c.id, c.name, (SELECT COUNT(*) FROM clan_members m WHERE m.clan_id = c.id) FROM clans c WHERE LOWER(c.name) LIKE LOWER(%s) ORDER BY c.id DESC LIMIT 25",
            (q_str,),
            "all",
        )
        return [{"id": int(r[0]), "name": str(r[1]), "members_count": int(r[2])} for r in rows]


def clan_create(uid: str, nick: str, name: str) -> tuple[bool, str]:
    uid = str(uid or "").strip()
    nick = str(nick or "Player").strip()[:32] or "Player"
    name = str(name or "").strip()[:32]
    if not uid or len(name) < 3:
        return False, "invalid_name"
    now = int(time.time())
    with _LOCK:
        _ensure_clan_tables()
        if _exec("SELECT 1 FROM clan_members WHERE uid = %s", (uid,), "one"):
            return False, "already_in_clan"
        if _exec("SELECT 1 FROM clans WHERE LOWER(name) = LOWER(%s)", (name,), "one"):
            return False, "name_taken"
        if _MODE == "postgres":
            row = _exec("INSERT INTO clans (name, owner_uid, created_at) VALUES (%s, %s, %s) RETURNING id", (name, uid, now), "one")
            cid = int(row[0])
        else:
            _exec("INSERT INTO clans (name, owner_uid, created_at) VALUES (?, ?, ?)", (name, uid, now))
            cid = int(_exec("SELECT last_insert_rowid()", (), "one")[0])
        _exec("INSERT INTO clan_members (clan_id, uid, nick, role, joined_at) VALUES (%s, %s, %s, 'owner', %s)", (cid, uid, nick, now))
        _commit()
    return True, "ok"


def clan_join(uid: str, nick: str, clan_id: int) -> tuple[bool, str]:
    uid = str(uid or "").strip()
    nick = str(nick or "Player").strip()[:32] or "Player"
    now = int(time.time())
    with _LOCK:
        _ensure_clan_tables()
        if _exec("SELECT 1 FROM clan_members WHERE uid = %s", (uid,), "one"):
            return False, "already_in_clan"
        if not _exec("SELECT 1 FROM clans WHERE id = %s", (int(clan_id),), "one"):
            return False, "not_found"
        _exec("INSERT INTO clan_members (clan_id, uid, nick, role, joined_at) VALUES (%s, %s, %s, 'member', %s)", (int(clan_id), uid, nick, now))
        _commit()
    return True, "ok"


def clan_leave(uid: str) -> tuple[bool, str]:
    uid = str(uid or "").strip()
    with _LOCK:
        _ensure_clan_tables()
        member = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (uid,), "one")
        if not member:
            return False, "not_in_clan"
        cid = int(member[0])
        if str(member[1]) == "owner":
            successor = _exec("SELECT uid FROM clan_members WHERE clan_id = %s AND uid != %s ORDER BY CASE WHEN role = 'officer' THEN 0 ELSE 1 END, joined_at ASC, uid ASC LIMIT 1", (cid, uid), "one")
            if successor:
                _exec("UPDATE clan_members SET role = 'owner' WHERE uid = %s", (str(successor[0]),))
                _exec("UPDATE clans SET owner_uid = %s WHERE id = %s", (str(successor[0]), cid))
            else:
                _exec("DELETE FROM clan_card_requests WHERE clan_id = %s", (cid,))
                _exec("DELETE FROM clan_messages WHERE clan_id = %s", (cid,))
                _exec("DELETE FROM clans WHERE id = %s", (cid,))
        _exec("DELETE FROM clan_members WHERE uid = %s", (uid,))
        _commit()
    return True, "ok"


def clan_kick(actor_uid: str, target_uid: str) -> tuple[bool, str]:
    with _LOCK:
        _ensure_clan_tables()
        a = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (actor_uid,), "one")
        t = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (target_uid,), "one")
        if not a or not t or int(a[0]) != int(t[0]):
            return False, "not_found"
        if actor_uid == target_uid or str(a[1]) not in ("owner", "officer") or str(t[1]) == "owner" or (str(a[1]) == "officer" and str(t[1]) != "member"):
            return False, "forbidden"
        _exec("DELETE FROM clan_members WHERE uid = %s", (target_uid,))
        _commit()
    return True, "ok"


def clan_promote(actor_uid: str, target_uid: str) -> tuple[bool, str]:
    with _LOCK:
        _ensure_clan_tables()
        a = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (actor_uid,), "one")
        t = _exec("SELECT clan_id, role FROM clan_members WHERE uid = %s", (target_uid,), "one")
        if not a or not t or int(a[0]) != int(t[0]):
            return False, "not_found"
        if str(a[1]) != "owner" or str(t[1]) != "member" or actor_uid == target_uid:
            return False, "forbidden"
        _exec("UPDATE clan_members SET role = 'officer' WHERE uid = %s", (target_uid,))
        _commit()
    return True, "ok"


def clan_chat_send(uid: str, nick: str, text: str) -> tuple[bool, str]:
    text = str(text or "").strip()[:400]
    if not text:
        return False, "empty"
    now = int(time.time())
    with _LOCK:
        _ensure_clan_tables()
        m = _exec("SELECT clan_id FROM clan_members WHERE uid = %s", (uid,), "one")
        if not m:
            return False, "not_in_clan"
        _exec("INSERT INTO clan_messages (clan_id, from_uid, from_nick, text, created_at) VALUES (%s, %s, %s, %s, %s)", (int(m[0]), uid, nick[:32], text, now))
        _commit()
    return True, "ok"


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
        _exec("INSERT INTO clan_card_requests (clan_id, uid, nick, card_id, rarity, amount_got, amount_max, created_at) VALUES (%s, %s, %s, %s, %s, 0, %s, %s)", (int(m[0]), uid, nick[:32], card_id, rarity, amt_max, now))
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
clan_chat_send = _atomic_clan_mutation(clan_chat_send)
clan_cards_request = _atomic_clan_mutation(clan_cards_request)
