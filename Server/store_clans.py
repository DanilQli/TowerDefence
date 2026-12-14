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
from store_db import _commit, _exec, _init_db, _mark_schema_ready, _schema_ready, _sqlite_add_column
from store_profiles import _apply_current_nicks, _apply_profiles, _ensure_profile_row
from store_db import _LOCK, _CLAN_TX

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
    if store_db._MODE == "postgres":
        with store_db._PG_CONN.cursor() as cur:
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
        store_db._PG_CONN.commit()
    else:
        assert store_db._SQLITE_CONN is not None
        store_db._SQLITE_CONN.executescript(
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
        store_db._SQLITE_CONN.commit()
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
    if store_db._MODE == "postgres":
        assert store_db._PG_CONN is not None
        with store_db._PG_CONN.cursor() as cur:
            cur.execute(ddl_pg)
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_clan_donations_req ON clan_card_donations (request_id)"
            )
        store_db._PG_CONN.commit()
    else:
        assert store_db._SQLITE_CONN is not None
        store_db._SQLITE_CONN.execute(ddl_pg)
        store_db._SQLITE_CONN.execute(
            "CREATE INDEX IF NOT EXISTS idx_clan_donations_req ON clan_card_donations (request_id)"
        )
        store_db._SQLITE_CONN.commit()
    _mark_schema_ready("clan_v4")



def _ensure_clan_code_schema() -> None:
    """Миграция clan_v3: код приглашения и системные плашки в чате.

    Отдельный шаг нужен потому, что «clan_v2» на проде уже отмечен как
    применённый — без этого новые колонки там бы не появились.
    """
    if _schema_ready("clan_v3"):
        return
    if store_db._MODE == "postgres":
        assert store_db._PG_CONN is not None
        with store_db._PG_CONN.cursor() as cur:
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
        store_db._PG_CONN.commit()
    else:
        _sqlite_add_column("clans", "invite_code", "invite_code TEXT NOT NULL DEFAULT ''")
        _sqlite_add_column("clan_messages", "kind", "kind TEXT NOT NULL DEFAULT 'chat'")
        _sqlite_add_column("clan_messages", "event", "event TEXT NOT NULL DEFAULT ''")
        _sqlite_add_column("clan_messages", "meta", "meta TEXT NOT NULL DEFAULT ''")
        store_db._SQLITE_CONN.commit()
    _mark_schema_ready("clan_v3")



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
    except Exception as exc:
        slog("ChatStore", f"_clan_profile_exists L2137: {exc}", "WARNING")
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
        n = text.count("%s")
        if n == 0:
            body = text
        elif n == 1:
            body = text % (nick,)
        else:
            body = text % (nick, CLAN_ROLE_LABELS.get(role, role))
    except Exception as exc:
        slog("ChatStore", f"_clan_event L2156: {exc}", "WARNING")
        body = text
    # from_uid NOT NULL + внешний ключ на player_profiles: у плашки автором
    # считаем того, кого событие касается, иначе — того, кто действие сделал.
    if store_db._MODE == "postgres":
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
    except Exception as exc:
        slog("ChatStore", f"_clan_messages_trim L2193: {exc}", "WARNING")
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
    except Exception as exc:
        slog("ChatStore", f"_clan_presence L2264: {exc}", "WARNING")
        pass
    if uid:
        try:
            _exec("UPDATE clan_members SET last_seen = %s WHERE uid = %s", (ts, str(uid)))
            _commit()
        except Exception as exc:
            slog("ChatStore", f"_clan_presence L2270: {exc}", "WARNING")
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
            except Exception as exc:
                slog("ChatStore", f"clan_my L2356: {exc}", "WARNING")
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
        except Exception as exc:
            slog("ChatStore", f"clan_my L2416: {exc}", "WARNING")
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
        if store_db._MODE == "postgres":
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
        except Exception as exc:
            slog("ChatStore", f"_ratings L2600: {exc}", "WARNING")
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
    except Exception as exc:
        slog("ChatStore", f"_clan_player_trophies L2614: {exc}", "WARNING")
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
                if store_db._MODE == "postgres"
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
            conn = store_db._PG_CONN if store_db._MODE == "postgres" else store_db._SQLITE_CONN
            assert conn is not None
            is_pg = store_db._MODE == "postgres"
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
# и функции этого модуля. ensure_game_tables() создаёт ровно те таблицы, которые
# есть. Маршруты друзей/подарков/дуэлей/ежедневных наград/прогресса в шлюз не
# мигрировали (клиент хранит их в Firestore) — их заглушки not_migrated вырезаны
# вместе с обработчиками http_gateway.py.
# ==============================================================================
