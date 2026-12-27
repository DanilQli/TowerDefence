"""Isolated tests for the expanded cross-device account snapshot.

The SQLite database is temporary and these tests never use production DB URLs.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Server"))

import progress_validation  # noqa: E402
import chat_store  # noqa: E402
import http_gateway  # noqa: E402


def _valid_snapshot() -> dict:
    return {
        "Turrets": {
            "Turret_1T1": {
                "have": True,
                "activity": True,
                "cards": 120,
                "level": 2,
                "mastery_lvl": 0,
                "mastery_xp": 0,
                "ability": [False, False, False],
            }
        },
        "LevelOption": {"level": [True, False], "stars": [3, 0]},
        "Resources": {"money": 870, "diamond": 12, "token": 4, "critical_damage": 120},
        "Skins": {
            "owned": {"Turret_1T1": ["skin_01", "promo_star_bunny"]},
            "selected": {"Turret_1T1": "skin_01"},
        },
        "Cosmetics": {
            "owned_frames": ["frame_default", "frame_steel"],
            "equipped_frame": "frame_steel",
            "owned_titles": ["title_recruit"],
            "equipped_title": "title_recruit",
            "owned_banners": ["banner_default"],
            "equipped_banner": "banner_default",
        },
        # These are still local-only and must be filtered out by the allowlist.
        "Tasks": {"count_end_game": 99},
        "SettingsGame": {"language": "en"},
    }


def _reset_store(path: str) -> None:
    # Explicitly rule out any configured production PostgreSQL connection.
    os.environ.pop("CHAT_DATABASE_URL", None)
    os.environ.pop("DATABASE_URL", None)
    os.environ["CHAT_SQLITE_PATH"] = path
    if chat_store._SQLITE_CONN is not None:
        chat_store._SQLITE_CONN.close()
    chat_store._SQLITE_CONN = None
    chat_store._PG_CONN = None
    chat_store._MODE = ""
    chat_store._SCHEMA_READY.clear()


def _close_store() -> None:
    if chat_store._SQLITE_CONN is not None:
        chat_store._SQLITE_CONN.close()
    chat_store._SQLITE_CONN = None
    chat_store._PG_CONN = None
    chat_store._MODE = ""
    chat_store._SCHEMA_READY.clear()


def test_progress_gateway_reports_stored_keys() -> None:
    env_keys = ("CHAT_DATABASE_URL", "DATABASE_URL", "CHAT_SQLITE_PATH", "CHAT_ALLOW_SQLITE")
    previous_env = {key: os.environ.get(key) for key in env_keys}
    try:
        with tempfile.TemporaryDirectory(prefix="progress-gateway-test-") as directory:
            _reset_store(str(Path(directory) / "temporary.sqlite3"))
            os.environ["CHAT_ALLOW_SQLITE"] = "1"

            async def verify(token: str) -> dict[str, str]:
                assert token == "test-token"
                return {"uid": "progress-gateway-unit-test"}

            body = json.dumps({
                "payload": json.dumps(_valid_snapshot()),
                "revision": 0,
                "device_id": "gateway-test-device",
            }).encode("utf-8")
            status, response = asyncio.run(http_gateway.dispatch_post(
                "/api/progress/save",
                {"authorization": "Bearer test-token"},
                body,
                verify,
                chat_store,
            ))
            assert status == 200 and response.get("ok") is True, (status, response)
            assert {"Resources", "Skins", "Cosmetics"}.issubset(set(response.get("stored_keys", [])))
            print("PASS: progress gateway reports stored sync domains")
    finally:
        _close_store()
        for key, value in previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_validation_includes_resources_skins_and_cosmetics() -> None:
    clean, error = progress_validation.normalize_progress_payload(json.dumps(_valid_snapshot()))
    assert error == "", error
    assert clean is not None
    assert clean["Resources"]["money"] == 870
    assert clean["Skins"]["owned"]["Turret_1T1"] == ["skin_01", "promo_star_bunny"]
    assert clean["Cosmetics"]["equipped_frame"] == "frame_steel"
    assert "Tasks" not in clean and "SettingsGame" not in clean

    invalid = _valid_snapshot()
    invalid["Resources"]["diamond"] = -1
    clean, error = progress_validation.normalize_progress_payload(json.dumps(invalid))
    assert clean is None and error == "out_of_range_resource_diamond"

    invalid = _valid_snapshot()
    invalid["Skins"]["selected"]["Turret_21T1"] = "skin_01"
    clean, error = progress_validation.normalize_progress_payload(json.dumps(invalid))
    assert clean is None and error == "invalid_selected_skin_tower_id"


def test_revision_cas_and_legacy_client_preserve_synced_domains() -> None:
    env_keys = ("CHAT_DATABASE_URL", "DATABASE_URL", "CHAT_SQLITE_PATH")
    previous_env = {key: os.environ.get(key) for key in env_keys}
    try:
        with tempfile.TemporaryDirectory(prefix="progress-sync-test-") as directory:
            _reset_store(str(Path(directory) / "temporary.sqlite3"))
            uid = "progress-sync-unit-test"

            first = chat_store.progress_put(uid, json.dumps(_valid_snapshot()), "device-new", 0)
            assert first["ok"] is True and first["revision"] == 1, first

            # Simulate a previously released client that only knows progression.
            legacy_payload = {"LevelOption": {"level": [True], "stars": [3]}}
            legacy = chat_store.progress_put(uid, json.dumps(legacy_payload), "old-client", 1)
            assert legacy["ok"] is True and legacy["revision"] == 2, legacy
            assert {"Resources", "Skins", "Cosmetics"}.issubset(set(legacy["stored_keys"]))

            state = chat_store.progress_get(uid)
            stored = json.loads(state["payload"])
            assert state["revision"] == 2
            assert stored["Resources"]["money"] == 870
            assert stored["Skins"]["selected"]["Turret_1T1"] == "skin_01"
            assert "frame_steel" in stored["Cosmetics"]["owned_frames"]

            # An out-of-date device cannot replace that newer snapshot.
            stale_payload = {
                "LevelOption": {"level": [False], "stars": [0]},
                "Resources": {"money": 999_999, "diamond": 999_999, "token": 0, "critical_damage": 100},
            }
            stale = chat_store.progress_put(uid, json.dumps(stale_payload), "stale-device", 1)
            assert stale["ok"] is False and stale["error"] == "revision_conflict", stale
            after = chat_store.progress_get(uid)
            after_payload = json.loads(after["payload"])
            assert after["revision"] == 2
            assert after_payload["Resources"]["money"] == 870
            assert after_payload["Cosmetics"]["equipped_frame"] == "frame_steel"

            malformed = {
                "Resources": {"money": -5},
                "LevelOption": {"level": [False], "stars": [0]},
            }
            rejected = chat_store.progress_put(uid, json.dumps(malformed), "bad-device", 2)
            assert rejected["ok"] is False and rejected["error"] == "out_of_range_resource_money", rejected
            assert chat_store.progress_get(uid)["revision"] == 2
            print("PASS: snapshot validation, old-client preservation, and stale-revision CAS")
    finally:
        _close_store()
        for key, value in previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


if __name__ == "__main__":
    test_progress_gateway_reports_stored_keys()
    test_validation_includes_resources_skins_and_cosmetics()
    test_revision_cas_and_legacy_client_preserve_synced_domains()
