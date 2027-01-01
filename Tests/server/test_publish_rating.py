"""Регресс: publish_rating не должен писать «u_...» как uid в player_leaderboard.

Ключ RATINGS у авторизованных игроков — «u_<uid>», а строка общего рейтинга
адресуется чистым Firebase uid. Раньше в таблицу уезжали фантомные строки
`u_...` (23 очка у безымянного игрока), а реальные игроки в топ не попадали.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Server"))


class _FakeStore:
    def __init__(self):
        self.calls = []

    def _pg_dsn(self):
        return ""

    def _init_db(self):
        pass

    def leaderboard_upsert(self, uid, **kwargs):
        self.calls.append((uid, kwargs))
        return {"ok": True}


def test_publish_rating_strips_u_prefix(monkeypatch):
    fake = _FakeStore()
    fake_core = types.ModuleType("pvp_core")
    fake_core.RATINGS = {"u_player123": {"r": 42, "w": 3, "l": 1, "g": 4}}
    fake_core.log = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "pvp_core", fake_core)
    monkeypatch.setitem(sys.modules, "chat_store", fake)

    import pvp_rating

    pvp_rating.publish_rating("u_player123")
    assert fake.calls, "publish_rating ничего не записал"
    uid, kwargs = fake.calls[0]
    assert uid == "player123", f"uid должен быть без префикса u_, получено {uid!r}"
    assert kwargs["rating"] == 42 and kwargs["pvp_wins"] == 3 and kwargs["pvp_games"] == 4


def test_publish_rating_keeps_guest_id_without_prefix(monkeypatch):
    fake = _FakeStore()
    fake_core = types.ModuleType("pvp_core")
    fake_core.RATINGS = {"guest-1": {"r": 7, "w": 1, "l": 0, "g": 1}}
    fake_core.log = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "pvp_core", fake_core)
    monkeypatch.setitem(sys.modules, "chat_store", fake)

    import pvp_rating

    pvp_rating.publish_rating("guest-1")
    assert fake.calls and fake.calls[0][0] == "guest-1"
