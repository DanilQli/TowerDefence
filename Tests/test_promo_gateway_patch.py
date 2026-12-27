"""Small isolated gateway tests; these do not connect to any database."""
from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Server"))
import http_gateway  # noqa: E402


class FakeStore:
    def __init__(self, dsn: str = "postgres://test", mode_after_init: str = "postgres"):
        self.dsn = dsn
        self.mode_after_init = mode_after_init
        self._MODE = ""
        self.init_called = 0

    def _pg_dsn(self) -> str:
        return self.dsn

    def _init_db(self) -> None:
        self.init_called += 1
        self._MODE = self.mode_after_init


async def verify(_token: str) -> dict[str, str]:
    return {"uid": "unit-test-uid"}


async def run() -> None:
    fake_rewards = types.ModuleType("server_rewards")
    fake_rewards.redeem = lambda _uid, code: (
        True,
        "ok",
        {
            "code": code,
            "gold": 5000,
            "diamonds": 999,
            "cards": {"Turret_1T1": 20},
            "skins": ["skin:Turret_2T1:promo_star_bunny"],
            "already_redeemed": True,
        },
    )
    sys.modules["server_rewards"] = fake_rewards

    store = FakeStore()
    status, body = await http_gateway.dispatch_post(
        "/api/promo/redeem",
        {"authorization": "Bearer test"},
        json.dumps({"code": "BUNNYHUG2027"}).encode(),
        verify,
        store,
    )
    assert status == 200, (status, body)
    reward = body["reward"]
    assert reward["reward_gold"] == 5000
    assert reward["reward_diamonds"] == 999
    assert reward["reward_cards"]["Turret_1T1"] == 20
    assert reward["reward_cosmetics"][0].startswith("skin:")
    assert reward["already_redeemed"] is True
    assert store.init_called == 1 and store._MODE == "postgres"
    print("PASS: PostgreSQL receipt is normalized for the game client")

    no_db = FakeStore(dsn="")
    status, body = await http_gateway.dispatch_post(
        "/api/promo/redeem",
        {"authorization": "Bearer test"},
        b'{"code":"BUNNYHUG2027"}',
        verify,
        no_db,
    )
    assert status == 503 and body["error"] == "database_not_configured", (status, body)
    assert no_db.init_called == 0
    print("PASS: missing PostgreSQL config fails closed before SQLite fallback")

    broken_pg = FakeStore(mode_after_init="sqlite")
    status, body = await http_gateway.dispatch_post(
        "/api/promo/redeem",
        {"authorization": "Bearer test"},
        b'{"code":"BUNNYHUG2027"}',
        verify,
        broken_pg,
    )
    assert status == 503 and body["error"] == "database_unavailable", (status, body)
    print("PASS: failed PostgreSQL connection is not treated as a successful SQLite backend")

    status, body = await http_gateway.dispatch_post(
        "/api/promo/redeem", {}, b"{}", verify, no_db
    )
    assert status == 401 and body["error"] == "missing_token"
    assert no_db.init_called == 0
    print("PASS: missing auth token is rejected before database access")


if __name__ == "__main__":
    asyncio.run(run())
