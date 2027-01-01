"""Регресс: promo-код с reward_cards списком ('[]', '["Turret_22T1"]') не должен
отклоняться с invalid_reward. Боевой путь (http_gateway -> server_rewards.redeem)
раньше требовал строго объект; нормализация приводит список к объекту:
пустой список — нет карт, строка — одна карта, пара [id, n] — n карт.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Server"))

import pytest  # noqa: E402

import chat_store  # noqa: E402
import server_rewards  # noqa: E402


def test_normalize_dict_passthrough() -> None:
    assert server_rewards._normalize_reward_cards({"Turret_1T1": 5}) == {"Turret_1T1": 5}


def test_normalize_empty_list() -> None:
    assert server_rewards._normalize_reward_cards([]) == {}


def test_normalize_list_of_ids() -> None:
    assert server_rewards._normalize_reward_cards(["Turret_22T1"]) == {"Turret_22T1": 1}
    assert server_rewards._normalize_reward_cards(["Turret_22T1", "Turret_22T1"]) == {"Turret_22T1": 2}


def test_normalize_list_of_pairs() -> None:
    assert server_rewards._normalize_reward_cards([["Turret_22T1", 3]]) == {"Turret_22T1": 3}


def test_normalize_garbage_rejected() -> None:
    with pytest.raises(ValueError):
        server_rewards._normalize_reward_cards("Turret_22T1")
    with pytest.raises(ValueError):
        server_rewards._normalize_reward_cards([42])
    with pytest.raises(ValueError):
        server_rewards._normalize_reward_cards([["Turret_22T1", "много"]])


def _reset_store() -> None:
    if getattr(chat_store, "_SQLITE_CONN", None) is not None:
        try:
            chat_store._SQLITE_CONN.close()
        except Exception:
            pass
    chat_store._SQLITE_CONN = None
    chat_store._MODE = ""
    chat_store._SCHEMA_READY.clear()


def _setup(tmp_path, monkeypatch) -> None:
    _reset_store()
    monkeypatch.setenv("CHAT_SQLITE_PATH", str(tmp_path / "chat_history.db"))
    for var in ("CHAT_DATABASE_URL", "DATABASE_URL"):
        monkeypatch.delenv(var, raising=False)
    chat_store._init_db()
    server_rewards._ensure()


def _insert_code(code: str, cards_raw: str, cosmetics_raw: str = "[]") -> None:
    chat_store._exec(
        "INSERT INTO promo_codes (code, reward_gold, reward_diamonds, reward_cards, reward_cosmetics, expires_at, max_uses, uses_count, active) "
        "VALUES (%s, 5, 0, %s, %s, 0, 100, 0, 1)",
        (code, cards_raw, cosmetics_raw),
    )
    chat_store._commit()


def test_redeem_with_empty_list_cards(tmp_path, monkeypatch) -> None:
    _setup(tmp_path, monkeypatch)
    _insert_code("LISTEMPTY1", "[]", '["skin:Turret_22T1:promo_sakura_pagoda"]')
    ok, reason, receipt = server_rewards.redeem("uid_list_1", "LISTEMPTY1")
    assert ok, reason
    assert receipt["skins"] == ["skin:Turret_22T1:promo_sakura_pagoda"]
    row = chat_store._exec("SELECT skin FROM reward_skins WHERE uid='uid_list_1'", (), "one")
    assert row is not None and row[0] == "skin:Turret_22T1:promo_sakura_pagoda"


def test_redeem_with_list_cards_grants_cards(tmp_path, monkeypatch) -> None:
    _setup(tmp_path, monkeypatch)
    _insert_code("LISTCARDS1", '["Turret_22T1", "Turret_22T1"]')
    ok, reason, receipt = server_rewards.redeem("uid_list_2", "LISTCARDS1")
    assert ok, reason
    assert receipt["cards"] == {"Turret_22T1": 2}
    row = chat_store._exec(
        "SELECT amount FROM economy_cards WHERE uid='uid_list_2' AND card_id='Turret_22T1'", (), "one"
    )
    assert row is not None and int(row[0]) == 2
