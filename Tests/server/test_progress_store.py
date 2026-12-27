"""Облачное сохранение прогресса: chat_store.progress_put / progress_get.

Регресс к жалобе «прогресс не сохраняется в облако»:
  * валидация принимает реальный payload клиента;
  * roundtrip пишет и читает строку (Resources/Turrets на месте);
  * повторная запись с тем же revision ловится revision_conflict;
  * мусор отклоняется.
Без CHAT_DATABASE_URL работает sqlite-файл — только во временной папке
(monkeypatch.chdir), чтобы не плодить chat_history.db в репозитории.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Server"))

import chat_store  # noqa: E402
from progress_validation import normalize_progress_payload  # noqa: E402

PAYLOAD = json.dumps({
    "Resources": {"money": 500, "diamond": 3, "token": 0, "critical_damage": 100},
    "Turrets": {"Turret_1T1": {"have": True, "level": 2, "cards": 7}},
    "Spells": {},
    "LevelOption": {"level": [True, False], "stars": [3, 0]},
})


def test_normalize_accepts_real_payload() -> None:
    clean, reason = normalize_progress_payload(PAYLOAD)
    assert clean is not None, f"normalize rejected real payload: {reason}"


def test_normalize_rejects_garbage() -> None:
    clean, _reason = normalize_progress_payload("это не json")
    assert clean is None


def test_progress_roundtrip(tmp_path, monkeypatch) -> None:
    # chat_store по умолчанию пишет chat_history.db рядом с модулем —
    # переводим sqlite во временную папку, иначе строка переживает между
    # прогонами и даёт ложный revision_conflict.
    monkeypatch.setenv("CHAT_SQLITE_PATH", str(tmp_path / "chat_history.db"))
    for var in ("CHAT_DATABASE_URL", "DATABASE_URL"):
        monkeypatch.delenv(var, raising=False)

    put = chat_store.progress_put("uid_ci_probe", PAYLOAD, device_id="ci", revision=0)
    assert put.get("ok") is True, put
    assert put.get("revision") == 1, put
    assert "Resources" in put.get("stored_keys", []), put

    got = chat_store.progress_get("uid_ci_probe")
    restored = json.loads(got["payload"])
    assert restored["Resources"]["money"] == 500
    assert restored["Turrets"]["Turret_1T1"]["cards"] == 7

    conflict = chat_store.progress_put("uid_ci_probe", PAYLOAD, device_id="ci", revision=0)
    assert conflict.get("ok") is False
    assert conflict.get("error") == "revision_conflict"

    bad = chat_store.progress_put("uid_ci_bad", "не-json вовсе", revision=0)
    assert bad.get("ok") is False
