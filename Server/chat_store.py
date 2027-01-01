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

MAX_MESSAGE_LEN = 400


def _safe_text(value: Any, limit: int | None = None) -> str:
    """Строка без суррогатов: бинд sqlite/psycopg2 падает UnicodeEncodeError."""
    text = str(value or "")
    text = text.encode("utf-8", "replace").decode("utf-8", "replace")
    return text[:limit] if limit else text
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
# его при чтении. В таблице профиля нет кошелька и экономики; account-progress
# хранится отдельно в player_progress и проходит отдельную серверную проверку.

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
        except Exception:
            taken = None
        if not taken:
            return candidate
    return "#" + str(secrets.randbelow(100_000_000)).zfill(8)


def _ensure_player_profiles() -> None:
    """Минимальная таблица профиля: ник, аватар, рамка. Без рейтинга и экономики."""
    if _schema_ready("player_profiles_min"):
        return
    _init_db()
    if _MODE == "postgres":
        assert _PG_CONN is not None
        with _PG_CONN.cursor() as cur:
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
        _PG_CONN.commit()
    else:
        assert _SQLITE_CONN is not None
        _SQLITE_CONN.execute(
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
        _SQLITE_CONN.commit()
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
    if _MODE == "postgres":
        assert _PG_CONN is not None
        with _PG_CONN.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'player_profiles'"
            )
            existing = {str(row[0]) for row in cur.fetchall()}
            for column, ddl in _PROFILE_COLUMNS:
                if column in existing:
                    continue
                cur.execute(f"ALTER TABLE player_profiles ADD COLUMN {column} {ddl}")
                print(f"[ChatStore] player_profiles: добавлена колонка {column}")
            # Код друга уникален: два игрока не должны получить один номер.
            try:
                cur.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_player_profiles_friend_code "
                    "ON player_profiles (friend_code) WHERE friend_code <> ''"
                )
            except Exception as exc:
                print(f"[ChatStore] индекс friend_code не создан: {exc}")
        _PG_CONN.commit()
    else:
        assert _SQLITE_CONN is not None
        cur = _SQLITE_CONN.execute("PRAGMA table_info(player_profiles)")
        existing = {str(row[1]) for row in cur.fetchall()}
        for column, ddl in _PROFILE_COLUMNS:
            if column in existing:
                continue
            _SQLITE_CONN.execute(f"ALTER TABLE player_profiles ADD COLUMN {column} {ddl}")
        _SQLITE_CONN.commit()


def _ensure_profile_row(uid: str, nick: str = "", now: int | None = None) -> None:
    """Гарантирует строку профиля: на неё опирается чтение ника/аватара."""
    uid = _safe_text(uid).strip()
    if not uid:
        return
    _init_db()
    _ensure_player_profiles()
    ts = int(time.time() if now is None else now)
    _exec(
        "INSERT INTO player_profiles(uid, nick, avatar_id, cosmetic_frame, cosmetic_title, "
        "cosmetic_banner, friend_code, created_at, last_online) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (uid) DO NOTHING",
        (uid, _safe_text(nick)[:64], 1, "frame_default", "", "banner_default", "", ts, ts),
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
    nick_n = _safe_text(nick).strip()[:64]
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
        except Exception:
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
    except Exception:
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
    except Exception:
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
    uid = _safe_text(uid).strip()
    if not uid:
        return {}
    row = _profile_rows([uid]).get(uid)
    if row is None:
        # Первый запрос профиля нового игрока: создаём строку, чтобы витрина
        # сразу показывала ник/аватар/код друга, а не пустой словарь.
        try:
            _ensure_profile_row(uid)
        except Exception:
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
        except Exception:
            pass
    return row


def profile_batch(uids) -> list[dict[str, Any]]:
    """Профили пачкой (друзья, участники клана) — в порядке запроса."""
    order = [_safe_text(u).strip() for u in uids if str(u or "").strip()]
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
    except Exception:
        row = None
    if not row:
        return {}
    return profile_get(str(row[0]))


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
    if _MODE == "postgres":
        assert _PG_CONN is not None
        with _PG_CONN.cursor() as cur:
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
        _PG_CONN.commit()
    else:
        assert _SQLITE_CONN is not None
        _SQLITE_CONN.execute(
            "CREATE TABLE IF NOT EXISTS player_sessions ("
            "uid TEXT PRIMARY KEY, device_id TEXT NOT NULL DEFAULT '', "
            "device_name TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT '', "
            "session_id TEXT NOT NULL DEFAULT '', "
            "logged_in_at INTEGER NOT NULL DEFAULT 0, last_seen INTEGER NOT NULL DEFAULT 0)"
        )
        _SQLITE_CONN.commit()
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


def profile_upsert(uid: str, nick: str = "", avatar_id: int = 0,
                   cosmetic_frame: str = "", cosmetic_title: str = "",
                   cosmetic_banner: str = "", friend_code: str = "",
                   rating: int = -1) -> dict[str, Any]:
    """Совместимость со шлюзом (http_gateway.py): один вызов сохраняет витрину.

    rating принимается, но НЕ хранится: рейтинг PvP живёт в ratings.json
    PvP-сервера, а не в профиле (см. комментарий в шапке раздела).
    """
    uid = _safe_text(uid).strip()
    if not uid:
        raise ValueError("invalid_uid")
    _init_db()
    _ensure_player_profiles()
    _ensure_profile_row(uid, nick)
    sets = ["last_online = %s"]
    args: list[Any] = [int(time.time())]
    nick_n = _safe_text(nick).strip()[:64]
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
        clean = _safe_text(value).strip()[:64]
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
    except Exception:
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
    """Смена ника сразу видна везде, включая старые сообщения и заявки."""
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
    from_uid = _safe_text(from_uid).strip()
    to_uid = _safe_text(to_uid).strip()
    clean_text = _safe_text(text).strip()[:MAX_MESSAGE_LEN]
    clean_nick = _safe_text(from_nick).strip()[:64]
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


def redeem_promo_code(uid: str, code: str) -> tuple[bool, str, dict[str, Any]]:
    import json
    uid = str(uid or "").strip()
    code = str(code or "").strip().upper()
    if not uid or not code:
        return False, "invalid_request", {}
    now = int(time.time())
    with _LOCK:
        _ensure_promo_tables()
        if _MODE == "postgres":
            with _PG_CONN.cursor() as cur:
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
            _PG_CONN.commit()
        else:
            assert _SQLITE_CONN is not None
            cur = _SQLITE_CONN.execute(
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
            dup = _SQLITE_CONN.execute(
                "SELECT 1 FROM promo_redemptions WHERE code = ? AND uid = ?",
                (code, uid),
            ).fetchone()
            if dup:
                return False, "already_redeemed", {}
            _SQLITE_CONN.execute(
                "INSERT INTO promo_redemptions (code, uid, redeemed_at) VALUES (?, ?, ?)",
                (code, uid, now),
            )
            _SQLITE_CONN.execute(
                "UPDATE promo_codes SET uses_count = uses_count + 1 WHERE code = ?",
                (code,),
            )
            _SQLITE_CONN.commit()
        try:
            cards = json.loads(str(cards_raw or "{}"))
            if isinstance(cards, list):
                merged_cards: dict[str, Any] = {}
                for item in cards:
                    if isinstance(item, str):
                        merged_cards[item] = merged_cards.get(item, 0) + 1
                    elif isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[0], str) and isinstance(item[1], int) and not isinstance(item[1], bool):
                        merged_cards[item[0]] = merged_cards.get(item[0], 0) + item[1]
                cards = merged_cards
            elif not isinstance(cards, dict):
                cards = {}
        except Exception:
            cards = {}
        try:
            cosmetics = json.loads(str(cosmetics_raw or "[]"))
            if isinstance(cosmetics, str):
                cosmetics = [cosmetics]
            elif not isinstance(cosmetics, list):
                cosmetics = []
        except Exception:
            cosmetics = []
        return True, "ok", {
            "code": code,
            "reward_gold": int(gold or 0),
            "reward_diamonds": int(diamonds or 0),
            "reward_cards": cards,
            "reward_cosmetics": cosmetics,
        }


def referral_bind_reward_granted(uid: str) -> bool:
    """Выдавалась ли уже награда за код друга этому игроку."""
    uid = str(uid or "").strip()
    if not uid:
        return True
    _ensure_referral_reward_table()
    if _MODE == "postgres":
        assert _PG_CONN is not None
        with _PG_CONN.cursor() as cur:
            cur.execute("SELECT 1 FROM referral_bind_rewards WHERE uid = %s", (uid,))
            return cur.fetchone() is not None
    assert _SQLITE_CONN is not None
    return _SQLITE_CONN.execute(
        "SELECT 1 FROM referral_bind_rewards WHERE uid = ?", (uid,)
    ).fetchone() is not None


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
        _SQLITE_CONN.commit()
        _promo_cols = {str(r[1]) for r in _SQLITE_CONN.execute(
            "PRAGMA table_info(promo_codes)").fetchall()}
        if "reward_cosmetics" not in _promo_cols:
            _SQLITE_CONN.execute(
                "ALTER TABLE promo_codes ADD COLUMN "
                "reward_cosmetics TEXT NOT NULL DEFAULT '[]'")
            _SQLITE_CONN.commit()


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
    if _MODE == "postgres":
        assert _PG_CONN is not None
        with _PG_CONN.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS referral_bind_rewards ("
                "uid VARCHAR(80) PRIMARY KEY, "
                "inviter_uid VARCHAR(80) NOT NULL DEFAULT '', "
                "diamonds INTEGER NOT NULL DEFAULT 0, "
                "rare_cards INTEGER NOT NULL DEFAULT 0, "
                "granted_at BIGINT NOT NULL DEFAULT 0)"
            )
        _PG_CONN.commit()
    else:
        assert _SQLITE_CONN is not None
        _SQLITE_CONN.execute(
            "CREATE TABLE IF NOT EXISTS referral_bind_rewards ("
            "uid TEXT PRIMARY KEY, inviter_uid TEXT NOT NULL DEFAULT '', "
            "diamonds INTEGER NOT NULL DEFAULT 0, rare_cards INTEGER NOT NULL DEFAULT 0, "
            "granted_at INTEGER NOT NULL DEFAULT 0)"
        )
        _SQLITE_CONN.commit()
    _mark_schema_ready("referral_bind_rewards")


def referral_register_bind(uid: str, inviter_uid: str = "") -> bool:
    """Первая привязка кода: награда выдаётся один раз и навсегда.

    False — код уже был активирован раньше (награду повторно не выдаём).
    """
    uid = str(uid or "").strip()
    if not uid:
        return False
    _ensure_referral_reward_table()
    if _MODE == "postgres":
        assert _PG_CONN is not None
        with _PG_CONN.cursor() as cur:
            cur.execute(
                "INSERT INTO referral_bind_rewards(uid, inviter_uid, diamonds, rare_cards, granted_at) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (uid) DO NOTHING",
                (uid, str(inviter_uid or ""), REFERRAL_BIND_REWARD["diamonds"],
                 REFERRAL_BIND_REWARD["rare_cards"], int(time.time())),
            )
            granted = cur.rowcount > 0
        _PG_CONN.commit()
        return granted
    assert _SQLITE_CONN is not None
    cur = _SQLITE_CONN.execute(
        "INSERT OR IGNORE INTO referral_bind_rewards(uid, inviter_uid, diamonds, rare_cards, granted_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (uid, str(inviter_uid or ""), REFERRAL_BIND_REWARD["diamonds"],
         REFERRAL_BIND_REWARD["rare_cards"], int(time.time())),
    )
    _SQLITE_CONN.commit()
    return cur.rowcount > 0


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
        if _MODE == "postgres":
            with _PG_CONN.cursor() as cur:
                cur.execute("SELECT 1 FROM referrals WHERE invitee_uid = %s", (invitee_uid,))
                if cur.fetchone():
                    # Код друга вводится один раз: повторно привязать нельзя.
                    return False, "already_bound", {}
                cur.execute(
                    "INSERT INTO referrals (invitee_uid, inviter_uid, invitee_nick, created_at) VALUES (%s, %s, %s, %s)",
                    (invitee_uid, inviter_uid, invitee_nick, now),
                )
            _PG_CONN.commit()
        else:
            assert _SQLITE_CONN is not None
            if _SQLITE_CONN.execute("SELECT 1 FROM referrals WHERE invitee_uid = ?", (invitee_uid,)).fetchone():
                # Код друга вводится один раз: повторно привязать нельзя.
                return False, "already_bound", {}
            _SQLITE_CONN.execute(
                "INSERT INTO referrals (invitee_uid, inviter_uid, invitee_nick, created_at) VALUES (?, ?, ?, ?)",
                (invitee_uid, inviter_uid, invitee_nick, now),
            )
            _SQLITE_CONN.commit()
    return True, "ok", {"reward": referral_bind_reward(), "first_time": True}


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
        "(SELECT COUNT(*) FROM clan_members m WHERE m.clan_id = c.id), "
        "(SELECT COALESCE(SUM(m.trophies), 0) FROM clan_members m WHERE m.clan_id = c.id) "
        "FROM clans c WHERE upper(replace(c.invite_code, '#', '')) = %s",
        (norm.replace("#", ""),),
        "one",
    )
    if not row:
        return None
    return _clan_profile_dict(row[:9], int(row[9] or 0), int(row[10] or 0))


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


def _clan_profile_dict(row, members_count: int = 0, trophies_sum: int = 0) -> dict[str, Any]:
    trophies = int(trophies_sum or 0)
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
        "level": 1 + trophies // 500,
        "is_full": int(members_count) >= CLAN_MAX_MEMBERS,
    }


def _clan_presence(clan_id: int, uid: str = "", now: int | None = None) -> None:
    """«Был в сети» + реальные трофеи участников (PvP ratings.json).

    Участников ≤50 — читаем файл один раз и обновляем только изменившиеся строки.
    """
    ts = int(time.time() if now is None else now)
    try:
        ratings = _ratings()
        rows = _exec(
            "SELECT uid, trophies FROM clan_members WHERE clan_id = %s",
            (int(clan_id),),
            "all",
        ) or []
        changed = False
        for row in rows:
            mu = str(row[0])
            cur = int(row[1] or 0)
            rec = ratings.get("u_" + mu)
            if isinstance(rec, dict):
                newv = int(rec.get("r", 0) or 0)
            elif rec is not None:
                try:
                    newv = int(rec)
                except (TypeError, ValueError):
                    newv = cur
            else:
                # Нет в рейтингах — оставляем то, что было (не обнуляем).
                newv = cur
            if newv != cur:
                _exec(
                    "UPDATE clan_members SET trophies = %s WHERE clan_id = %s AND uid = %s",
                    (newv, int(clan_id), mu),
                )
                changed = True
        if changed:
            _commit()
    except Exception:
        pass
    if uid:
        try:
            _exec("UPDATE clan_members SET last_seen = %s WHERE uid = %s", (ts, str(uid)))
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
        # Самоисцеляемся от заявок уже вышедших игроков: строки могли остаться
        # от версий без чистки при выходе/исключении.
        _exec(
            "DELETE FROM clan_card_donations WHERE request_id IN "
            "(SELECT id FROM clan_card_requests WHERE clan_id = %s AND uid NOT IN "
            "(SELECT uid FROM clan_members WHERE clan_id = %s))",
            (cid, cid),
        )
        _exec(
            "DELETE FROM clan_card_requests WHERE clan_id = %s AND uid NOT IN "
            "(SELECT uid FROM clan_members WHERE clan_id = %s)",
            (cid, cid),
        )
        _commit()
        req_rows = _exec(
            "SELECT id, uid, nick, card_id, rarity, amount_got, amount_max, created_at FROM clan_card_requests "
            "WHERE clan_id = %s ORDER BY id DESC LIMIT 50",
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
        "(SELECT COUNT(*) FROM clan_members m WHERE m.clan_id = c.id), "
        "(SELECT COALESCE(SUM(m.trophies), 0) FROM clan_members m WHERE m.clan_id = c.id) "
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
        return [_clan_profile_dict(row[:9], int(row[9] or 0), int(row[10] or 0)) for row in rows]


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
            "VALUES (%s, %s, %s, 'owner', %s, %s, %s)",
            (cid, uid, nick, now, _clan_player_trophies(uid), now),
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
        "VALUES (%s, %s, %s, 'member', %s, %s, %s)",
        (int(clan_id), uid, nick, now, _clan_player_trophies(uid), now),
    )
    _exec("DELETE FROM clan_requests WHERE uid = %s", (uid,))
    _exec("DELETE FROM clan_invites WHERE uid = %s", (uid,))
    _clan_event(int(clan_id), "join", nick, "", uid)
    _commit()
    return True, "ok"


_RATINGS_CACHE: dict[str, Any] = {"mtime": 0.0, "data": {}}


def _ratings() -> dict[str, Any]:
    """Рейтинги PvP из ratings.json (env PVP_RATING_FILE), ключ u_<uid>, поле r.

    Файл перезаписывается PvP-сервером на каждом матче — читаем с mtime-кэшем.
    """
    path = os.path.expanduser(os.environ.get("PVP_RATING_FILE", "~/pvp_stats/ratings.json") or "~/pvp_stats/ratings.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return dict(_RATINGS_CACHE["data"] or {})
    cache = _RATINGS_CACHE
    if cache.get("mtime") != mtime or not cache.get("data"):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            # PvP-сервер пишет {"updated":..., "players": {"u_<uid>": {...}}};
            # поддерживаем и плоский формат {"u_<uid>": {...}} для совместимости.
            if isinstance(data, dict) and isinstance(data.get("players"), dict):
                data = data["players"]
            cache["data"] = data if isinstance(data, dict) else {}
            cache["mtime"] = mtime
        except Exception:
            pass
    return dict(cache.get("data") or {})


def _clan_player_trophies(uid: str) -> int:
    """Трофеи игрока = рейтинг Elo из PvP (ratings.json), иначе 0."""
    try:
        rec = _ratings().get("u_" + str(uid or "").strip())
        if isinstance(rec, dict):
            return int(rec.get("r", 0) or 0)
        if rec is not None:
            return int(rec)
        return 0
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


def _clan_purge_card_requests(cid: int, uid: str) -> None:
    """Заявки карт участника удаляются вместе с ним: иначе в клане висят
    «призраки» вышедших/исключённых игроков (как заявка A2 на скриншоте)."""
    _exec(
        "DELETE FROM clan_card_donations WHERE request_id IN "
        "(SELECT id FROM clan_card_requests WHERE clan_id = %s AND uid = %s)",
        (int(cid), str(uid)),
    )
    _exec("DELETE FROM clan_card_requests WHERE clan_id = %s AND uid = %s", (int(cid), str(uid)))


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
        _clan_purge_card_requests(int(a[0]), target_uid)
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
                _exec("DELETE FROM clan_card_donations WHERE request_id IN (SELECT id FROM clan_card_requests WHERE clan_id = %s)", (cid,))
                _exec("DELETE FROM clan_card_requests WHERE clan_id = %s", (cid,))
                _exec("DELETE FROM clan_messages WHERE clan_id = %s", (cid,))
                _exec("DELETE FROM clan_requests WHERE clan_id = %s", (cid,))
                _exec("DELETE FROM clan_invites WHERE clan_id = %s", (cid,))
                _exec("DELETE FROM clans WHERE id = %s", (cid,))
        _exec("DELETE FROM clan_members WHERE uid = %s", (uid,))
        _exec("DELETE FROM clan_invites WHERE uid = %s", (uid,))
        _exec("DELETE FROM clan_requests WHERE uid = %s", (uid,))
        _clan_purge_card_requests(cid, uid)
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
    """Помочь заявке: +1 карта в заявку, учёт донатов донора на сервере.

    Сама карта списывается на клиенте (локальное сохранение, как вся экономика
    старого проекта) — сервер гарантирует только: свой клан, не своя заявка,
    заявка не заполнена, и лимит не больше 4 карт на донора; списание и донора
    инкрементируем атомарно под advisory lock (_atomic_clan_mutation).
    """
    uid = str(uid or "").strip()
    try:
        req_id = int(req_id)
    except (TypeError, ValueError):
        return False, "invalid_request", ""
    if not uid or req_id <= 0:
        return False, "invalid_request", ""
    with _LOCK:
        _ensure_clan_tables()
        m = _exec("SELECT clan_id FROM clan_members WHERE uid = %s", (uid,), "one")
        if not m:
            return False, "not_in_clan", ""
        clan_id = int(m[0])
        r = _exec(
            "SELECT uid, card_id, amount_got, amount_max FROM clan_card_requests WHERE id = %s AND clan_id = %s",
            (req_id, clan_id),
            "one",
        )
        if not r:
            return False, "not_found", ""
        requester, card_id = str(r[0]), str(r[1])
        got, cap = int(r[2]), int(r[3])
        if requester == uid:
            return False, "self_donate", ""
        if got >= cap:
            return False, "full", ""
        if not _exec(
            "SELECT 1 FROM clan_members WHERE uid = %s AND clan_id = %s",
            (requester, clan_id),
            "one",
        ):
            return False, "recipient_not_in_clan", ""
        d = _exec(
            "SELECT amount FROM clan_card_donations WHERE request_id = %s AND uid = %s",
            (req_id, uid),
            "one",
        )
        donated = int(d[0]) if d else 0
        if donated >= CLAN_DONOR_LIMIT_PER_REQUEST:
            return False, "donor_limit", ""
        _exec(
            "UPDATE clan_card_requests SET amount_got = amount_got + 1 "
            "WHERE id = %s AND amount_got < amount_max",
            (req_id,),
        )
        check = _exec("SELECT amount_got FROM clan_card_requests WHERE id = %s", (req_id,), "one")
        if check is None or int(check[0]) != got + 1:
            # Под advisory lock невозможно — значит сломана инварианта: откатываемся.
            raise RuntimeError("clan_card_donate: счётчик заявки изменился во время доната")
        if d:
            _exec(
                "UPDATE clan_card_donations SET amount = amount + 1 WHERE request_id = %s AND uid = %s",
                (req_id, uid),
            )
        else:
            _exec(
                "INSERT INTO clan_card_donations (request_id, uid, amount, created_at) VALUES (%s, %s, 1, %s)",
                (req_id, uid, int(time.time())),
            )
        _commit()
        return True, "ok", card_id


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
clan_cards_donate = _atomic_clan_mutation(clan_cards_donate)


# ==============================================================================
# Совместимость со шлюзом (http_gateway.py)
# ------------------------------------------------------------------------------
# Шлюз — единая точка входа для POST /api/*. Он вызывает store.ensure_game_tables()
# и ряд функций, которых в этом модуле пока нет (друзья, подарки, дуэли,
# ежедневные награды, прогресс). Раньше отсутствие атрибута роняло обработчик
# и клиент получал 500 server_error. Теперь:
#   * ensure_game_tables() создаёт ровно те таблицы, которые есть;
#   * нереализованные функции отвечают понятной ошибкой not_migrated, а не 500.
# ==============================================================================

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


NOT_MIGRATED = "not_migrated"


# --- друзья ------------------------------------------------------------------
def friend_list(uid: str) -> list[str]:
    _ensure_profiles(uid)
    return []


def friend_request_list(uid: str) -> dict[str, Any]:
    _ensure_profiles(uid)
    return {"incoming": [], "outgoing": []}


def friend_request_send(uid: str, to_uid: str, nick: str = "") -> tuple[bool, str]:
    raise ValueError(NOT_MIGRATED)


def friend_request_accept(uid: str, from_uid: str) -> tuple[bool, str]:
    raise ValueError(NOT_MIGRATED)


def friend_request_decline(uid: str, from_uid: str) -> tuple[bool, str]:
    raise ValueError(NOT_MIGRATED)


def friend_remove(uid: str, other_uid: str) -> tuple[bool, str]:
    raise ValueError(NOT_MIGRATED)


# --- подарки -----------------------------------------------------------------
def gift_send(uid: str, nick: str, to_uid: str, gift_type: str = "gold",
              gift_amount: int = 50, gift_key: str = "") -> tuple[bool, str, dict]:
    raise ValueError(NOT_MIGRATED)


def gift_inbox(uid: str, limit: int = 50) -> list[dict[str, Any]]:
    return []


def gift_claim(uid: str, gift_id: int = 0) -> tuple[bool, str, dict]:
    raise ValueError(NOT_MIGRATED)


# --- дуэли -------------------------------------------------------------------
def duel_invite_send(uid: str, nick: str, to_uid: str, mode: str = "",
                     code: str = "", invite_key: str = "") -> tuple[bool, str, dict]:
    raise ValueError(NOT_MIGRATED)


def duel_invite_inbox(uid: str) -> list[dict[str, Any]]:
    return []


def duel_invite_delete(uid: str, invite_key: str) -> tuple[bool, str]:
    raise ValueError(NOT_MIGRATED)


# --- общий рейтинг игроков (лидерборд) ----------------------------------------
# Раньше таблица жила в Firestore (коллекция `leaderboard`), из-за чего
# рейтинг и всё остальное расходились: PvP-сервер считает Эло в PostgreSQL,
# а экран показывал копию из Firebase. Теперь источник один — эта таблица.
def _ensure_leaderboard_table() -> None:
    if _schema_ready("leaderboard"):
        return
    _init_db()
    if _MODE == "postgres":
        assert _PG_CONN is not None
        with _PG_CONN.cursor() as cur:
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
        _PG_CONN.commit()
    else:
        assert _SQLITE_CONN is not None
        _SQLITE_CONN.execute(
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
        _SQLITE_CONN.commit()
    _mark_schema_ready("leaderboard")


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



# --- ежедневные награды ------------------------------------------------------
def daily_state(uid: str, migrate: dict | None = None) -> dict[str, Any]:
    _ensure_profiles(uid)
    return {"day": 0, "claimed_today": False, "available": False, NOT_MIGRATED: True}


def daily_claim(uid: str, expect_day: int = -1,
                migrate: dict | None = None) -> tuple[bool, str, dict]:
    raise ValueError(NOT_MIGRATED)


# --- account progression ------------------------------------------------------
def _ensure_player_progress() -> None:
    """Versioned account snapshot storage; no reward ledger, tasks, or VIP."""
    if _schema_ready("player_progress"):
        return
    _init_db()
    if _MODE == "postgres":
        assert _PG_CONN is not None
        with _PG_CONN.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS player_progress ("
                "uid VARCHAR(80) PRIMARY KEY, payload TEXT NOT NULL, "
                "revision BIGINT NOT NULL DEFAULT 0, "
                "updated_at BIGINT NOT NULL DEFAULT 0, "
                "device_id VARCHAR(96) NOT NULL DEFAULT '')"
            )
        _PG_CONN.commit()
    else:
        assert _SQLITE_CONN is not None
        _SQLITE_CONN.execute(
            "CREATE TABLE IF NOT EXISTS player_progress ("
            "uid TEXT PRIMARY KEY, payload TEXT NOT NULL, "
            "revision INTEGER NOT NULL DEFAULT 0, "
            "updated_at INTEGER NOT NULL DEFAULT 0, "
            "device_id TEXT NOT NULL DEFAULT '')"
        )
        _SQLITE_CONN.commit()
    _mark_schema_ready("player_progress")


def progress_put(uid: str, payload: str, device_id: str = "",
                 revision: int = 0) -> dict[str, Any]:
    """Validate and store an account snapshot with optimistic revisions.

    Older clients do not know Resources/Skins/Cosmetics are cloud-synced. If
    such a client writes against the current revision, preserve those three
    domains when omitted rather than silently deleting newer-client data. The
    final write remains a compare-and-swap, so a competing device cannot be
    overwritten by this read/merge step.
    """
    uid = _safe_text(uid).strip()
    if not uid or len(uid) > 80:
        return {"ok": False, "error": "invalid_uid"}
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        return {"ok": False, "error": "invalid_revision"}
    try:
        from progress_validation import normalize_progress_payload
    except ImportError:
        from .progress_validation import normalize_progress_payload
    clean, reason = normalize_progress_payload(payload)
    if clean is None:
        return {"ok": False, "error": reason or "invalid_progress"}
    device = _safe_text(device_id).strip()[:96]
    stamp = int(time.time())
    with _LOCK:
        _ensure_player_progress()
        current_row = _exec(
            "SELECT payload,revision FROM player_progress WHERE uid=%s", (uid,), "one"
        )
        if current_row and int(current_row[1]) == revision:
            try:
                previous = json.loads(str(current_row[0] or "{}"))
            except (TypeError, ValueError, RecursionError):
                previous = {}
            if isinstance(previous, dict):
                merged_candidate = dict(clean)
                for key in ("Resources", "Skins", "Cosmetics"):
                    if key not in merged_candidate and key in previous:
                        merged_candidate[key] = previous[key]
                # Re-validate copied data too: a legacy/corrupt row must not
                # bypass the same whitelist and bounds applied to client input.
                try:
                    merged_encoded = json.dumps(
                        merged_candidate, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                    )
                    preserved, preserve_error = normalize_progress_payload(merged_encoded)
                except (TypeError, ValueError, RecursionError):
                    preserved = None
                if preserved is not None:
                    clean = preserved
        encoded = json.dumps(clean, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        # One atomic compare-and-swap works across workers/processes as well as
        # within this process. The write is allowed only at the requested
        # revision (or as the first revision-zero save). If another device wins
        # after the read above, this statement returns no row and does not write.
        row = _exec(
            "INSERT INTO player_progress(uid,payload,revision,updated_at,device_id) "
            "SELECT %s,%s,1,%s,%s WHERE %s=0 OR EXISTS "
            "(SELECT 1 FROM player_progress WHERE uid=%s) "
            "ON CONFLICT(uid) DO UPDATE SET payload=excluded.payload, "
            "revision=player_progress.revision+1, updated_at=excluded.updated_at, "
            "device_id=excluded.device_id WHERE player_progress.revision=%s "
            "RETURNING revision",
            (uid, encoded, stamp, device, revision, uid, revision),
            "one",
        )
        if not row:
            current_row = _exec("SELECT revision FROM player_progress WHERE uid=%s", (uid,), "one")
            current = int(current_row[0]) if current_row else 0
            _commit()
            return {"ok": False, "error": "revision_conflict", "conflict": True,
                    "current_revision": current}
        next_revision = int(row[0])
        _commit()
    return {"ok": True, "revision": next_revision, "updated_at": stamp,
            "stored_keys": sorted(clean.keys()), "filtered_local_only": True}


def progress_get(uid: str) -> dict[str, Any]:
    """Return one authenticated player's validated snapshot and revision."""
    uid = _safe_text(uid).strip()
    if not uid or len(uid) > 80:
        return {"payload": "", "revision": 0, "updated_at": 0}
    with _LOCK:
        _ensure_player_progress()
        row = _exec("SELECT payload,revision,updated_at FROM player_progress WHERE uid=%s",
                    (uid,), "one")
    if not row:
        return {"payload": "", "revision": 0, "updated_at": 0}
    return {"payload": str(row[0] or ""), "revision": int(row[1] or 0),
            "updated_at": int(row[2] or 0)}


# --- аналитика ---------------------------------------------------------------
def _ensure_analytics_table() -> None:
    """Таблица событий аналитики (/api/analytics/event).

    Append-only журнал: одна строка = одно событие одного игрока. props —
    JSON-строка (не jsonb): одинаковая схема на PostgreSQL и SQLite, без
    миграций при расширении свойств — они свободные.
    """
    if _schema_ready("analytics"):
        return
    _init_db()
    if _MODE == "postgres":
        assert _PG_CONN is not None
        with _PG_CONN.cursor() as cur:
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
    else:
        assert _SQLITE_CONN is not None
        _SQLITE_CONN.execute(
            "CREATE TABLE IF NOT EXISTS analytics_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "uid TEXT NOT NULL, "
            "event TEXT NOT NULL, "
            "props TEXT NOT NULL DEFAULT '{}', "
            "platform TEXT NOT NULL DEFAULT '', "
            "client_ts INTEGER NOT NULL DEFAULT 0, "
            "received_at INTEGER NOT NULL DEFAULT 0)"
        )
        _SQLITE_CONN.execute(
            "CREATE INDEX IF NOT EXISTS analytics_events_event_idx "
            "ON analytics_events (event, id)"
        )
        _SQLITE_CONN.execute(
            "CREATE INDEX IF NOT EXISTS analytics_events_uid_idx "
            "ON analytics_events (uid, id)"
        )
        _SQLITE_CONN.commit()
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
        if _MODE == "postgres":
            assert _PG_CONN is not None
            # autocommit=True — коммит не нужен.
            with _PG_CONN.cursor() as cur:
                cur.executemany(
                    "INSERT INTO analytics_events(uid, event, props, platform, "
                    "client_ts, received_at) VALUES (%s,%s,%s,%s,%s,%s)",
                    rows,
                )
        else:
            assert _SQLITE_CONN is not None
            with _SQLITE_CONN:
                _SQLITE_CONN.executemany(
                    "INSERT INTO analytics_events(uid, event, props, platform, "
                    "client_ts, received_at) VALUES (?,?,?,?,?,?)",
                    rows,
                )
    return len(rows)
