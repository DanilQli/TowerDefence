"""Регресс: заявки карт вышедших/исключённых игроков не должны висеть в клане.

Баг со скриншотов: игрок A2 вышел из клана, а его заявка «Пушка» осталась в
ленте. Чиним в трёх местах: clan_leave и clan_kick удаляют заявки участника
(вместе с донатами), а clan_my перед выдачей чистит «призраков» от старых
версий. Работаем на sqlite во временной папке (как test_progress_store).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Server"))

import chat_store  # noqa: E402


def _reset_store():
    # chat_store держит открытое sqlite-соединение и кэш схем в глобалах:
    # без сброса второй тест переиспользует базу первого.
    if getattr(chat_store, "_SQLITE_CONN", None) is not None:
        try:
            chat_store._SQLITE_CONN.close()
        except Exception:
            pass
    chat_store._SQLITE_CONN = None
    chat_store._MODE = ""
    chat_store._SCHEMA_READY.clear()


def _setup(tmp_path, monkeypatch):
    _reset_store()
    monkeypatch.setenv("CHAT_SQLITE_PATH", str(tmp_path / "chat_history.db"))
    for var in ("CHAT_DATABASE_URL", "DATABASE_URL"):
        monkeypatch.delenv(var, raising=False)
    chat_store._init_db()
    chat_store._ensure_clan_tables()
    for uid, nick in (("owner1", "Владелец"), ("member1", "Участник"), ("ghost1", "Призрак")):
        chat_store._ensure_profile_row(uid, nick)
    chat_store._exec(
        "INSERT INTO clans (name, owner_uid, created_at) VALUES ('ТестКла', 'owner1', 1000)"
    )
    cid = int(chat_store._exec("SELECT id FROM clans WHERE name='ТестКла'", (), "one")[0])
    chat_store._exec(
        "INSERT INTO clan_members (clan_id, uid, nick, role, joined_at, trophies, last_seen) "
        "VALUES (%s, 'owner1', 'Владелец', 'owner', 1000, 0, 1000),"
        "(%s, 'member1', 'Участник', 'member', 1001, 0, 1001)" % (cid, cid)
    )
    chat_store._commit()
    return cid


def _add_request(cid, uid, nick):
    chat_store._exec(
        "INSERT INTO clan_card_requests (clan_id, uid, nick, card_id, rarity, amount_got, amount_max, created_at) "
        "VALUES (%s, %s, %s, 'Turret_1T1', 'common', 0, 10, 2000)" % (cid, _q(uid), _q(nick))
    )
    rid = int(chat_store._exec("SELECT last_insert_rowid()", (), "one")[0]) if chat_store._MODE != "postgres" else None
    chat_store._commit()
    return rid


def _q(v):
    return "'" + str(v).replace("'", "''") + "'"


def _requests_of(cid):
    rows = chat_store._exec(
        "SELECT uid FROM clan_card_requests WHERE clan_id=%s ORDER BY id" % int(cid), (), "all"
    ) or []
    return [str(r[0]) for r in rows]


def test_leave_purges_card_requests(tmp_path, monkeypatch):
    cid = _setup(tmp_path, monkeypatch)
    _add_request(cid, "member1", "Участник")
    _add_request(cid, "owner1", "Владелец")
    assert _requests_of(cid) == ["member1", "owner1"]
    ok, reason = chat_store.clan_leave("member1")
    assert ok, reason
    assert _requests_of(cid) == ["owner1"], "заявка вышедшего должна удалиться"


def test_kick_purges_card_requests(tmp_path, monkeypatch):
    cid = _setup(tmp_path, monkeypatch)
    _add_request(cid, "member1", "Участник")
    ok, reason = chat_store.clan_kick("owner1", "member1")
    assert ok, reason
    assert _requests_of(cid) == [], "заявка исключённого должна удалиться"


def test_clan_my_purges_ghost_requests(tmp_path, monkeypatch):
    cid = _setup(tmp_path, monkeypatch)
    _add_request(cid, "ghost1", "Призрак")  # не участник клана — «призрак» старой версии
    _add_request(cid, "member1", "Участник")
    view = chat_store.clan_my("owner1")
    assert view["clan"] is not None
    assert _requests_of(cid) == ["member1"], "clan_my должен почистить призрачные заявки"
