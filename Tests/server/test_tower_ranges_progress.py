"""Регресс: прогресс с башнями 21/22 не должен отклоняться валидацией сервера.

Баг из живого лога клиента: «Запись на сервер не удалась» — серверный
_TOWER_KEY в progress_validation.py знал только башни 1..20, поэтому любой
игрок с Заточником (21) или Жрицей (22) получал invalid_tower_id на каждый
сейв облачной копии. Аналогичный потолок был в CARD_KEY_RE/SKIN_KEY_RE
server_rewards (промо-ключи Turret_21/22T1 не проходили).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Server"))

from progress_validation import normalize_progress_payload  # noqa: E402
import server_rewards  # noqa: E402


def _payload(tower: str) -> str:
    return json.dumps({
        "Resources": {"money": 1},
        "Turrets": {tower: {"have": True, "level": 3, "cards": 5}},
        "Spells": {},
        "Skins": {"owned": {tower: ["skin_01"]}, "selected": {tower: "skin_01"}},
    })


def test_tower22_progress_accepted() -> None:
    clean, reason = normalize_progress_payload(_payload("Turret_22T1"))
    assert clean is not None, f"Turret_22T1 отклонён: {reason}"


def test_tower21_progress_accepted() -> None:
    clean, reason = normalize_progress_payload(_payload("Turret_21T1"))
    assert clean is not None, f"Turret_21T1 отклонён: {reason}"


def test_promo_skin_key_tower22() -> None:
    assert server_rewards.SKIN_KEY_RE.match("skin:Turret_22T1:promo_test")


def test_card_key_tower22() -> None:
    assert server_rewards.CARD_KEY_RE.match("Turret_22T1")
