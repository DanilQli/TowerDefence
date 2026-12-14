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
from store_db import _commit, _exec, _init_db, _mark_schema_ready, _schema_ready, generate_friend_code, normalize_friend_code

def _ensure_player_profiles() -> None:
    """Минимальная таблица профиля: ник, аватар, рамка. Без рейтинга и экономики."""
    if _schema_ready("player_profiles_min"):
        return
    _init_db()
    if store_db._MODE == "postgres":
        assert store_db._PG_CONN is not None
        with store_db._PG_CONN.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS player_profiles ("
                "uid VARCHAR(80) PRIMARY KEY, "
                "nick VARCHAR(64) NOT NULL DEFAULT '', "
                "avatar_id INTEGER NOT NULL DEFAULT 1, "
                "cosmetic_frame VARCHAR(64) NOT NULL DEFAULT 'frame_default', "
                "cosmetic_title VARCHAR(64) NOT NULL DEFAULT '', "
                "cosmetic_banner VARCHAR(64) NOT NULL DEFAULT 'banner_default', "
                "friend_code VARCHAR(32) NOT NULL DEFAULT '', "
                "created_at BIGINT NOT NULL DEFAULT 0, "
                "last_online BIGINT NOT NULL DEFAULT 0)"
            )
        store_db._PG_CONN.commit()
    else:
        assert store_db._SQLITE_CONN is not None
        store_db._SQLITE_CONN.execute(
            "CREATE TABLE IF NOT EXISTS player_profiles ("
            "uid TEXT PRIMARY KEY, nick TEXT NOT NULL DEFAULT '', "
            "avatar_id INTEGER NOT NULL DEFAULT 1, "
            "cosmetic_frame TEXT NOT NULL DEFAULT 'frame_default', "
            "cosmetic_title TEXT NOT NULL DEFAULT '', "
            "cosmetic_banner TEXT NOT NULL DEFAULT 'banner_default', "
            "friend_code TEXT NOT NULL DEFAULT '', "
            "created_at INTEGER NOT NULL DEFAULT 0, "
            "last_online INTEGER NOT NULL DEFAULT 0)"
        )
        store_db._SQLITE_CONN.commit()
    _ensure_profile_columns()
    _mark_schema_ready("player_profiles_min")



# Колонки, которые появились позже самой таблицы. CREATE TABLE IF NOT EXISTS
# не добавляет их в уже существующую таблицу — без этой миграции INSERT с
# friend_code падал на старых базах, и в player_profiles не было кода друга.
_PROFILE_COLUMNS = (
    ("avatar_id", "INTEGER NOT NULL DEFAULT 1"),
    ("cosmetic_frame", "VARCHAR(64) NOT NULL DEFAULT 'frame_default'"),
    ("cosmetic_title", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ("cosmetic_banner", "VARCHAR(64) NOT NULL DEFAULT 'banner_default'"),
    ("friend_code", "VARCHAR(32) NOT NULL DEFAULT ''"),
    ("created_at", "BIGINT NOT NULL DEFAULT 0"),
    ("last_online", "BIGINT NOT NULL DEFAULT 0"),
)



def _ensure_profile_columns() -> None:
    """Досоздаёт недостающие колонки player_profiles (миграция без потерь)."""
    if store_db._MODE == "postgres":
        assert store_db._PG_CONN is not None
        with store_db._PG_CONN.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'player_profiles'"
            )
            existing = {str(row[0]) for row in cur.fetchall()}
            for column, ddl in _PROFILE_COLUMNS:
                if column in existing:
                    continue
                cur.execute(f"ALTER TABLE player_profiles ADD COLUMN {column} {ddl}")
                slog("ChatStore", f"player_profiles: добавлена колонка {column}")
            # Код друга уникален: два игрока не должны получить один номер.
            try:
                cur.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_player_profiles_friend_code "
                    "ON player_profiles (friend_code) WHERE friend_code <> ''"
                )
            except Exception as exc:
                slog("ChatStore", f"_ensure_profile_columns L158: {exc}", "WARNING")
                slog("ChatStore", f"индекс friend_code не создан: {exc}", "ERROR")
        store_db._PG_CONN.commit()
    else:
        assert store_db._SQLITE_CONN is not None
        cur = store_db._SQLITE_CONN.execute("PRAGMA table_info(player_profiles)")
        existing = {str(row[1]) for row in cur.fetchall()}
        for column, ddl in _PROFILE_COLUMNS:
            if column in existing:
                continue
            store_db._SQLITE_CONN.execute(f"ALTER TABLE player_profiles ADD COLUMN {column} {ddl}")
        store_db._SQLITE_CONN.commit()



def _ensure_profile_row(uid: str, nick: str = "", now: int | None = None) -> None:
    """Гарантирует строку профиля: на неё опирается чтение ника/аватара."""
    uid = str(uid or "").strip()
    if not uid:
        return
    _init_db()
    _ensure_player_profiles()
    ts = int(time.time() if now is None else now)
    _exec(
        "INSERT INTO player_profiles(uid, nick, avatar_id, cosmetic_frame, cosmetic_title, "
        "cosmetic_banner, friend_code, created_at, last_online) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (uid) DO NOTHING",
        (uid, str(nick or "")[:64], 1, "frame_default", "", "banner_default", "", ts, ts),
    )
    _commit()



def _ensure_profiles(*uids: str) -> None:
    for uid in uids:
        _ensure_profile_row(str(uid or "").strip())



def profile_touch(uid: str, nick: str = "", avatar_id: Any = None, frame_id: str = "",
                  friend_code: str = "") -> None:
    """Клиент присылает актуальные ник/аватар/рамку/код друга — сохраняем.
    Аватары и рамки в кланах и чате всегда свежие, а код друга нужен, чтобы
    его видели другие игроки (profile_get / profile_find_by_code).
    Тихо игнорирует мусор."""
    uid = str(uid or "").strip()
    if not uid:
        return
    _init_db()
    _ensure_player_profiles()
    try:
        aid: int | None = int(avatar_id) if avatar_id is not None else None
    except (TypeError, ValueError):
        aid = None
    if aid is not None and not (1 <= aid <= 500):
        aid = None
    frame = str(frame_id or "").strip()[:64]
    if frame and any(not (c.isalnum() or c in "_-") for c in frame):
        frame = ""
    code = normalize_friend_code(friend_code)
    now = int(time.time())
    _ensure_profile_row(uid, nick)
    sets = ["last_online = %s"]
    args: list[Any] = [now]
    nick_n = str(nick or "").strip()[:64]
    if nick_n:
        sets.append("nick = %s")
        args.append(nick_n)
    if aid is not None:
        sets.append("avatar_id = %s")
        args.append(aid)
    if frame:
        sets.append("cosmetic_frame = %s")
        args.append(frame)
    if code:
        # Код друга уникален: если этот же номер вдруг занят другим uid
        # (старые данные), не падаем — просто не перезаписываем.
        try:
            busy = _exec(
                "SELECT uid FROM player_profiles WHERE friend_code = %s AND uid <> %s LIMIT 1",
                (code, uid),
                "one",
            )
        except Exception as exc:
            slog("ChatStore", f"profile_touch L238: {exc}", "WARNING")
            busy = None
        if not busy:
            sets.append("friend_code = %s")
            args.append(code)
    args.append(uid)
    _exec(f"UPDATE player_profiles SET {', '.join(sets)} WHERE uid = %s", tuple(args))
    if nick_n:
        _propagate_nick(uid, nick_n)
    else:
        _commit()



def _current_nicks(uids) -> dict[str, str]:
    """Актуальные ники для набора uid (пустые/несуществующие пропускаем)."""
    ids = sorted({str(u).strip() for u in uids if str(u or "").strip()})
    if not ids:
        return {}
    _init_db()
    _ensure_player_profiles()
    placeholders = ",".join(["%s"] * len(ids))
    rows = _exec(
        f"SELECT uid, nick FROM player_profiles WHERE uid IN ({placeholders})",
        tuple(ids),
        "all",
    ) or []
    return {str(r[0]): str(r[1] or "") for r in rows if str(r[1] or "").strip()}



def _current_profiles(uids) -> dict[str, dict[str, Any]]:
    """Ник + аватар + рамка: чат и состав показывают ту же иконку, что и профиль."""
    ids = sorted({str(u).strip() for u in uids if str(u or "").strip()})
    if not ids:
        return {}
    _init_db()
    _ensure_player_profiles()
    placeholders = ",".join(["%s"] * len(ids))
    out: dict[str, dict[str, Any]] = {}
    try:
        rows = _exec(
            f"SELECT uid, nick, avatar_id, cosmetic_frame FROM player_profiles WHERE uid IN ({placeholders})",
            tuple(ids),
            "all",
        ) or []
    except Exception as exc:
        slog("ChatStore", f"_current_profiles L282: {exc}", "WARNING")
        rows = []
    for r in rows:
        out[str(r[0])] = {
            "nick": str(r[1] or ""),
            "avatar_id": int(r[2] or 1),
            "cosmetic_frame": str(r[3] or "frame_default"),
        }
    return out



## Полная строка профиля для витрины (включая код друга). Код друга — не
## секрет: друзья присылают его друг другу вручную, он же лежит в Firestore
## friend_codes. Нужен, чтобы карточка друга показывала номер, а не «неизвестно».

def _profile_rows(uids) -> dict[str, dict[str, Any]]:
    ids = sorted({str(u).strip() for u in uids if str(u or "").strip()})
    if not ids:
        return {}
    _init_db()
    _ensure_player_profiles()
    placeholders = ",".join(["%s"] * len(ids))
    try:
        rows = _exec(
            "SELECT uid, nick, avatar_id, cosmetic_frame, cosmetic_title, "
            f"cosmetic_banner, friend_code, last_online FROM player_profiles "
            f"WHERE uid IN ({placeholders})",
            tuple(ids),
            "all",
        ) or []
    except Exception as exc:
        slog("ChatStore", f"_profile_rows L311: {exc}", "WARNING")
        rows = []
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        out[str(r[0])] = {
            "uid": str(r[0]),
            "nick": str(r[1] or ""),
            "nickname": str(r[1] or ""),
            "avatar_id": int(r[2] or 1),
            "cosmetic_frame": str(r[3] or "frame_default"),
            "cosmetic_title": str(r[4] or ""),
            "cosmetic_banner": str(r[5] or "banner_default"),
            "friend_code": str(r[6] or ""),
            "last_online": int(r[7] or 0),
        }
    return out



def profile_get(uid: str) -> dict[str, Any]:
    """Один профиль для карточки игрока/друга. Нет строки — пустой словарь."""
    uid = str(uid or "").strip()
    if not uid:
        return {}
    row = _profile_rows([uid]).get(uid)
    if row is None:
        # Первый запрос профиля нового игрока: создаём строку, чтобы витрина
        # сразу показывала ник/аватар/код друга, а не пустой словарь.
        try:
            _ensure_profile_row(uid)
        except Exception as exc:
            slog("ChatStore", f"profile_get L340: {exc}", "WARNING")
            return {}
        row = _profile_rows([uid]).get(uid)
        if row is None:
            return {}
    # Номер друга не должен быть пустым: если игрок ещё ни разу не прислал код,
    # выдаём его один раз здесь — карточка сразу показывает номер.
    if not row.get("friend_code"):
        code = generate_friend_code()
        try:
            _ensure_profile_row(uid)
            _exec("UPDATE player_profiles SET friend_code = %s WHERE uid = %s AND friend_code = ''",
                  (code, uid))
            _commit()
            row["friend_code"] = code
        except Exception as exc:
            slog("ChatStore", f"profile_get L355: {exc}", "WARNING")
            pass
    return row



def profile_batch(uids) -> list[dict[str, Any]]:
    """Профили пачкой (друзья, участники клана) — в порядке запроса."""
    order = [str(u).strip() for u in uids if str(u or "").strip()]
    rows = _profile_rows(order)
    return [rows[u] for u in order if u in rows]



def profile_find_by_code(code: str) -> dict[str, Any]:
    """Поиск игрока по коду друга (#12345678 или 12345678)."""
    clean = normalize_friend_code(code)
    if not clean:
        return {}
    _init_db()
    _ensure_player_profiles()
    try:
        row = _exec("SELECT uid FROM player_profiles WHERE friend_code = %s LIMIT 1",
                    (clean,), "one")
    except Exception as exc:
        slog("ChatStore", f"profile_find_by_code L377: {exc}", "WARNING")
        row = None
    if not row:
        return {}
    return profile_get(str(row[0]))



def profile_upsert(uid: str, nick: str = "", avatar_id: int = 0,
                   cosmetic_frame: str = "", cosmetic_title: str = "",
                   cosmetic_banner: str = "", friend_code: str = "",
                   rating: int = -1) -> dict[str, Any]:
    """Совместимость со шлюзом (http_gateway.py): один вызов сохраняет витрину.

    rating принимается, но НЕ хранится: рейтинг PvP живёт в ratings.json
    PvP-сервера, а не в профиле (см. комментарий в шапке раздела).
    """
    uid = str(uid or "").strip()
    if not uid:
        raise ValueError("invalid_uid")
    _init_db()
    _ensure_player_profiles()
    _ensure_profile_row(uid, nick)
    sets = ["last_online = %s"]
    args: list[Any] = [int(time.time())]
    nick_n = str(nick or "").strip()[:64]
    if nick_n:
        sets.append("nick = %s")
        args.append(nick_n)
    try:
        aid = int(avatar_id) if avatar_id else 0
    except (TypeError, ValueError):
        aid = 0
    if 1 <= aid <= 500:
        sets.append("avatar_id = %s")
        args.append(aid)
    for column, value in (("cosmetic_frame", cosmetic_frame),
                          ("cosmetic_title", cosmetic_title),
                          ("cosmetic_banner", cosmetic_banner)):
        clean = str(value or "").strip()[:64]
        if clean and all(c.isalnum() or c in "_-" for c in clean):
            sets.append(f"{column} = %s")
            args.append(clean)
    code = normalize_friend_code(friend_code)
    if code:
        busy = _exec("SELECT uid FROM player_profiles WHERE friend_code = %s AND uid <> %s LIMIT 1",
                     (code, uid), "one")
        if not busy:
            sets.append("friend_code = %s")
            args.append(code)
    args.append(uid)
    _exec(f"UPDATE player_profiles SET {', '.join(sets)} WHERE uid = %s", tuple(args))
    if nick_n:
        _propagate_nick(uid, nick_n)
    else:
        _commit()
    return {"ok": True, "profile": profile_get(uid)}



def profile_top(limit: int = 100) -> list[dict[str, Any]]:
    """Витрина «кто играл»: последние заходившие игроки (без экономики)."""
    _init_db()
    _ensure_player_profiles()
    try:
        rows = _exec(
            "SELECT uid FROM player_profiles WHERE nick <> '' "
            "ORDER BY last_online DESC LIMIT %s",
            (max(1, min(int(limit or 100), 500)),),
            "all",
        ) or []
    except Exception as exc:
        slog("ChatStore", f"profile_top L738: {exc}", "WARNING")
        rows = []
    return profile_batch([str(r[0]) for r in rows])



def _apply_profiles(items, id_key: str = "uid", nick_key: str = "nick"):
    """Подставляет актуальные ник, аватар и рамку вместо сохранённых в клане."""
    if not items:
        return items
    profiles = _current_profiles([str(i.get(id_key, "")) for i in items])
    for item in items:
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
    ("clan_messages", "from_uid", "from_nick"),
    ("clan_members", "uid", "nick"),
    ("clan_card_requests", "uid", "nick"),
    ("referral_progress", "uid", "nick"),
    ("referrals", "invitee_uid", "invitee_nick"),
)



def _propagate_nick(uid: str, nick: str) -> None:
    """Смена ника сразу видна везде, включая старые сообщения и заявки."""
    uid = str(uid or "").strip()
    nick = str(nick or "").strip()[:64]
    if not uid or not nick:
        return
    for table, id_col, nick_col in NICK_MIRRORS:
        try:
            _exec(f"UPDATE {table} SET {nick_col}=%s WHERE {id_col}=%s", (nick, uid))
        except Exception as exc:
            slog("ChatStore", f"_propagate_nick L781: {exc}", "WARNING")
            # Таблицы может не быть в старой базе — это не повод падать.
            continue
    _commit()



def _apply_current_nicks(items, id_key: str, nick_key: str):
    """Перекрыть сохранённый ник актуальным из профиля."""
    if not items:
        return items
    nicks = _current_nicks([str(i.get(id_key, "")) for i in items])
    for item in items:
        current = nicks.get(str(item.get(id_key, "")))
        if current:
            item[nick_key] = current
    return items
