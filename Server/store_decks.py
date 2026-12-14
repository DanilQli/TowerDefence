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

# ----------------------------------------------------------------- колода ----
# Облачная колода игрока (/api/profile/deck): одна строка на uid, колода —
# JSON-список, заклинание — строка. Раньше слой хранения отсутствовал вовсе —
# gateway звал profile_deck_get/profile_deck_save, таких функций не было,
# и эндпоинт всегда отвечал server_error.



def _ensure_deck_table() -> None:
    if _schema_ready("player_decks"):
        return
    _init_db()
    if store_db._MODE == "postgres":
        assert store_db._PG_CONN is not None
        with store_db._PG_CONN.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS player_decks ("
                "uid VARCHAR(80) PRIMARY KEY, "
                "deck TEXT NOT NULL DEFAULT '[]', "
                "spell VARCHAR(64) NOT NULL DEFAULT '', "
                "updated_at BIGINT NOT NULL DEFAULT 0)"
            )
        store_db._PG_CONN.commit()
    else:
        assert store_db._SQLITE_CONN is not None
        store_db._SQLITE_CONN.execute(
            "CREATE TABLE IF NOT EXISTS player_decks ("
            "uid TEXT PRIMARY KEY, deck TEXT NOT NULL DEFAULT '[]', "
            "spell TEXT NOT NULL DEFAULT '', updated_at INTEGER NOT NULL DEFAULT 0)"
        )
        store_db._SQLITE_CONN.commit()
    _mark_schema_ready("player_decks")



def profile_deck_get(uid: str) -> dict[str, Any]:
    uid = str(uid or "").strip()
    if not uid:
        return {"deck": [], "spell": "", "updated_at": 0}
    _ensure_deck_table()
    row = _exec(
        "SELECT deck, spell, updated_at FROM player_decks WHERE uid = %s",
        (uid,),
        "one",
    )
    if not row:
        return {"deck": [], "spell": "", "updated_at": 0}
    try:
        deck = json.loads(row[0]) if row[0] else []
    except (TypeError, ValueError):
        deck = []
    if not isinstance(deck, list):
        deck = []
    return {
        "deck": deck,
        "spell": str(row[1] or ""),
        "updated_at": int(row[2] or 0),
    }



def profile_deck_save(uid: str, deck: list, spell: str = "") -> dict[str, Any]:
    uid = str(uid or "").strip()
    if not uid:
        raise ValueError("invalid_uid")
    _ensure_deck_table()
    # Мусор в колоду не кладём: только строки/числа, максимум 40 слотов.
    clean: list[Any] = [x for x in deck if isinstance(x, (int, str))][:40]
    payload = json.dumps(clean, ensure_ascii=False)
    sp = str(spell or "").strip()[:64]
    now = int(time.time())
    _exec(
        "INSERT INTO player_decks (uid, deck, spell, updated_at) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (uid) DO UPDATE SET deck = EXCLUDED.deck, "
        "spell = EXCLUDED.spell, updated_at = EXCLUDED.updated_at",
        (uid, payload, sp, now),
    )
    _commit()
    return {"deck": clean, "spell": sp, "updated_at": now}
