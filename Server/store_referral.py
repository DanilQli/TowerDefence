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
from store_db import _init_db, _mark_schema_ready, _schema_ready
from store_db import _LOCK

def _ensure_referral_tables() -> None:
    _init_db()
    if store_db._MODE == "postgres":
        with store_db._PG_CONN.cursor() as cur:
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
        store_db._PG_CONN.commit()
    else:
        assert store_db._SQLITE_CONN is not None
        store_db._SQLITE_CONN.executescript(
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
        store_db._SQLITE_CONN.commit()



## Награда за активацию кода друга. Выдаётся ровно один раз: сервер помнит
## факт привязки (referrals), поэтому повторная активация невозможна ни с этого
## устройства, ни с любого другого.
REFERRAL_BIND_REWARD = {"diamonds": 5, "rare_cards": 1}



def referral_bind_reward() -> dict[str, Any]:
    return dict(REFERRAL_BIND_REWARD)



def _ensure_referral_reward_table() -> None:
    """Журнал выдачи награды за код друга: один игрок — максимум одна выдача."""
    if _schema_ready("referral_bind_rewards"):
        return
    _init_db()
    if store_db._MODE == "postgres":
        assert store_db._PG_CONN is not None
        with store_db._PG_CONN.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS referral_bind_rewards ("
                "uid VARCHAR(80) PRIMARY KEY, "
                "inviter_uid VARCHAR(80) NOT NULL DEFAULT '', "
                "diamonds INTEGER NOT NULL DEFAULT 0, "
                "rare_cards INTEGER NOT NULL DEFAULT 0, "
                "granted_at BIGINT NOT NULL DEFAULT 0)"
            )
        store_db._PG_CONN.commit()
    else:
        assert store_db._SQLITE_CONN is not None
        store_db._SQLITE_CONN.execute(
            "CREATE TABLE IF NOT EXISTS referral_bind_rewards ("
            "uid TEXT PRIMARY KEY, inviter_uid TEXT NOT NULL DEFAULT '', "
            "diamonds INTEGER NOT NULL DEFAULT 0, rare_cards INTEGER NOT NULL DEFAULT 0, "
            "granted_at INTEGER NOT NULL DEFAULT 0)"
        )
        store_db._SQLITE_CONN.commit()
    _mark_schema_ready("referral_bind_rewards")



def referral_register_bind(uid: str, inviter_uid: str = "") -> bool:
    """Первая привязка кода: награда выдаётся один раз и навсегда.

    False — код уже был активирован раньше (награду повторно не выдаём).
    """
    uid = str(uid or "").strip()
    if not uid:
        return False
    _ensure_referral_reward_table()
    if store_db._MODE == "postgres":
        assert store_db._PG_CONN is not None
        with store_db._PG_CONN.cursor() as cur:
            cur.execute(
                "INSERT INTO referral_bind_rewards(uid, inviter_uid, diamonds, rare_cards, granted_at) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (uid) DO NOTHING",
                (uid, str(inviter_uid or ""), REFERRAL_BIND_REWARD["diamonds"],
                 REFERRAL_BIND_REWARD["rare_cards"], int(time.time())),
            )
            granted = cur.rowcount > 0
        store_db._PG_CONN.commit()
        return granted
    assert store_db._SQLITE_CONN is not None
    cur = store_db._SQLITE_CONN.execute(
        "INSERT OR IGNORE INTO referral_bind_rewards(uid, inviter_uid, diamonds, rare_cards, granted_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (uid, str(inviter_uid or ""), REFERRAL_BIND_REWARD["diamonds"],
         REFERRAL_BIND_REWARD["rare_cards"], int(time.time())),
    )
    store_db._SQLITE_CONN.commit()
    return cur.rowcount > 0



def referral_bind_reward_granted(uid: str) -> bool:
    """Выдавалась ли уже награда за код друга этому игроку."""
    uid = str(uid or "").strip()
    if not uid:
        return True
    _ensure_referral_reward_table()
    if store_db._MODE == "postgres":
        assert store_db._PG_CONN is not None
        with store_db._PG_CONN.cursor() as cur:
            cur.execute("SELECT 1 FROM referral_bind_rewards WHERE uid = %s", (uid,))
            return cur.fetchone() is not None
    assert store_db._SQLITE_CONN is not None
    return store_db._SQLITE_CONN.execute(
        "SELECT 1 FROM referral_bind_rewards WHERE uid = ?", (uid,)
    ).fetchone() is not None



def referral_bind(invitee_uid: str, inviter_uid: str,
                  invitee_nick: str = "Player") -> tuple[bool, str, dict[str, Any]]:
    invitee_uid = str(invitee_uid or "").strip()
    inviter_uid = str(inviter_uid or "").strip()
    invitee_nick = str(invitee_nick or "Player").strip()[:32] or "Player"
    if not invitee_uid or not inviter_uid:
        return False, "invalid_request", {}
    if invitee_uid == inviter_uid:
        return False, "self_referral", {}
    now = int(time.time())
    with _LOCK:
        _ensure_referral_tables()
        if store_db._MODE == "postgres":
            with store_db._PG_CONN.cursor() as cur:
                cur.execute("SELECT 1 FROM referrals WHERE invitee_uid = %s", (invitee_uid,))
                if cur.fetchone():
                    # Код друга вводится один раз: повторно привязать нельзя.
                    return False, "already_bound", {}
                cur.execute(
                    "INSERT INTO referrals (invitee_uid, inviter_uid, invitee_nick, created_at) VALUES (%s, %s, %s, %s)",
                    (invitee_uid, inviter_uid, invitee_nick, now),
                )
            store_db._PG_CONN.commit()
        else:
            assert store_db._SQLITE_CONN is not None
            if store_db._SQLITE_CONN.execute("SELECT 1 FROM referrals WHERE invitee_uid = ?", (invitee_uid,)).fetchone():
                # Код друга вводится один раз: повторно привязать нельзя.
                return False, "already_bound", {}
            store_db._SQLITE_CONN.execute(
                "INSERT INTO referrals (invitee_uid, inviter_uid, invitee_nick, created_at) VALUES (?, ?, ?, ?)",
                (invitee_uid, inviter_uid, invitee_nick, now),
            )
            store_db._SQLITE_CONN.commit()
    return True, "ok", {"reward": referral_bind_reward(), "first_time": True}



def referral_sync(uid: str, nick: str, campaign_3stars: int, glory_level: int, pvp_wins: int) -> None:
    uid = str(uid or "").strip()
    if not uid:
        return
    nick = str(nick or "Player").strip()[:32] or "Player"
    now = int(time.time())
    with _LOCK:
        _ensure_referral_tables()
        if store_db._MODE == "postgres":
            with store_db._PG_CONN.cursor() as cur:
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
            store_db._PG_CONN.commit()
        else:
            assert store_db._SQLITE_CONN is not None
            store_db._SQLITE_CONN.execute(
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
            store_db._SQLITE_CONN.commit()



def referral_status(uid: str) -> dict[str, Any]:
    uid = str(uid or "").strip()
    if not uid:
        return {"bound_inviter": "", "friends": [], "main_claimed": False, "glory5_count": 0}
    with _LOCK:
        _ensure_referral_tables()
        if store_db._MODE == "postgres":
            with store_db._PG_CONN.cursor() as cur:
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
            assert store_db._SQLITE_CONN is not None
            b_row = store_db._SQLITE_CONN.execute("SELECT inviter_uid FROM referrals WHERE invitee_uid = ?", (uid,)).fetchone()
            bound_inviter = str(b_row[0]) if b_row else ""
            f_rows = store_db._SQLITE_CONN.execute(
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
            c_rows = store_db._SQLITE_CONN.execute(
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
        if store_db._MODE == "postgres":
            with store_db._PG_CONN.cursor() as cur:
                cur.execute(
                    "INSERT INTO referral_claims (inviter_uid, invitee_uid, milestone_id, claimed_at) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (inviter_uid, invitee_uid, milestone_id, now),
                )
            store_db._PG_CONN.commit()
        else:
            assert store_db._SQLITE_CONN is not None
            store_db._SQLITE_CONN.execute(
                "INSERT OR IGNORE INTO referral_claims (inviter_uid, invitee_uid, milestone_id, claimed_at) VALUES (?, ?, ?, ?)",
                (inviter_uid, invitee_uid, milestone_id, now),
            )
            store_db._SQLITE_CONN.commit()
    return True, "ok"
