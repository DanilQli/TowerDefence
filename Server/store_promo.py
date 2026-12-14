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
from store_db import _init_db
from store_db import _LOCK

def _ensure_promo_tables() -> None:
    _init_db()
    if store_db._MODE == "postgres":
        with store_db._PG_CONN.cursor() as cur:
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
        store_db._PG_CONN.commit()
    else:
        assert store_db._SQLITE_CONN is not None
        store_db._SQLITE_CONN.executescript(
            """
            CREATE TABLE IF NOT EXISTS promo_codes (
                code TEXT PRIMARY KEY,
                reward_gold INTEGER NOT NULL DEFAULT 0,
                reward_diamonds INTEGER NOT NULL DEFAULT 0,
                reward_cards TEXT NOT NULL DEFAULT '{}',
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
        store_db._SQLITE_CONN.commit()



def redeem_promo_code(uid: str, code: str) -> tuple[bool, str, dict[str, Any]]:
    import json
    uid = str(uid or "").strip()
    code = str(code or "").strip().upper()
    if not uid or not code:
        return False, "invalid_request", {}
    now = int(time.time())
    with _LOCK:
        _ensure_promo_tables()
        if store_db._MODE == "postgres":
            with store_db._PG_CONN.cursor() as cur:
                cur.execute(
                    "SELECT reward_gold, reward_diamonds, reward_cards, COALESCE(reward_cosmetics, '[]'), expires_at, max_uses, uses_count, active FROM promo_codes WHERE code = %s",
                    (code,),
                )
                row = cur.fetchone()
                if not row:
                    return False, "not_found", {}
                gold, diamonds, cards_raw, cosmetics_raw, expires_at, max_uses, uses_count, active = row
                if not active:
                    return False, "inactive", {}
                if int(expires_at or 0) > 0 and now > int(expires_at):
                    return False, "expired", {}
                if int(max_uses or 0) > 0 and int(uses_count or 0) >= int(max_uses):
                    return False, "limit_reached", {}
                cur.execute(
                    "SELECT 1 FROM promo_redemptions WHERE code = %s AND uid = %s",
                    (code, uid),
                )
                if cur.fetchone():
                    return False, "already_redeemed", {}
                cur.execute(
                    "INSERT INTO promo_redemptions (code, uid, redeemed_at) VALUES (%s, %s, %s)",
                    (code, uid, now),
                )
                cur.execute(
                    "UPDATE promo_codes SET uses_count = uses_count + 1 WHERE code = %s",
                    (code,),
                )
            store_db._PG_CONN.commit()
        else:
            assert store_db._SQLITE_CONN is not None
            cur = store_db._SQLITE_CONN.execute(
                "SELECT reward_gold, reward_diamonds, reward_cards, expires_at, max_uses, uses_count, active FROM promo_codes WHERE code = ?",
                (code,),
            )
            row = cur.fetchone()
            if not row:
                return False, "not_found", {}
            gold, diamonds, cards_raw, expires_at, max_uses, uses_count, active = row
            if not int(active or 0):
                return False, "inactive", {}
            if int(expires_at or 0) > 0 and now > int(expires_at):
                return False, "expired", {}
            if int(max_uses or 0) > 0 and int(uses_count or 0) >= int(max_uses):
                return False, "limit_reached", {}
            dup = store_db._SQLITE_CONN.execute(
                "SELECT 1 FROM promo_redemptions WHERE code = ? AND uid = ?",
                (code, uid),
            ).fetchone()
            if dup:
                return False, "already_redeemed", {}
            store_db._SQLITE_CONN.execute(
                "INSERT INTO promo_redemptions (code, uid, redeemed_at) VALUES (?, ?, ?)",
                (code, uid, now),
            )
            store_db._SQLITE_CONN.execute(
                "UPDATE promo_codes SET uses_count = uses_count + 1 WHERE code = ?",
                (code,),
            )
            store_db._SQLITE_CONN.commit()
        try:
            cards = json.loads(str(cards_raw or "{}"))
            if not isinstance(cards, dict):
                cards = {}
        except Exception as exc:
            slog("ChatStore", f"redeem_promo_code L1229: {exc}", "WARNING")
            cards = {}
        try:
            cosmetics = json.loads(str(cosmetics_raw or "[]"))
            if not isinstance(cosmetics, list):
                cosmetics = []
        except Exception as exc:
            slog("ChatStore", f"redeem_promo_code L1235: {exc}", "WARNING")
            cosmetics = []
        return True, "ok", {
            "code": code,
            "reward_gold": int(gold or 0),
            "reward_diamonds": int(diamonds or 0),
            "reward_cards": cards,
            "reward_cosmetics": cosmetics,
        }
