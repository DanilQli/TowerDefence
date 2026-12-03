#!/usr/bin/env python3
"""Тестовый релей PvP: реализует протокол сервера игры для проверки клиента.

Слушает адрес из PVP_RELAY_HOST/PVP_RELAY_PORT (по умолчанию 127.0.0.1:8765);
клиент приходит сюда через PVP_SERVER — резервных адресов в игре нет.
Отвечает так же, как боевой сервер: hello → hello_ok, потом матч и бой.
Все входящие сообщения пишутся в лог-файл для проверки отправки.
"""
import asyncio
import json
import os
import sys

import websockets

LOG_PATH = sys.argv[1] if len(sys.argv) > 1 else "/tmp/relay.log"
HOST = os.environ.get("PVP_RELAY_HOST", "127.0.0.1")
PORT = int(os.environ.get("PVP_RELAY_PORT", "8765"))
PROTOCOL_VERSION = int(os.environ.get("PVP_PROTOCOL_VERSION", "2"))
seen = []


def log(kind, payload):
    seen.append({"kind": kind, "payload": payload})
    with open(LOG_PATH, "w", encoding="utf-8") as fh:
        json.dump(seen, fh, ensure_ascii=False, indent=1)


async def handler(ws):
    print("[relay] клиент подключился", flush=True)
    async for raw in ws:
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            continue
        kind = str(message.get("type", ""))
        log(kind, message)
        print("[relay] <-", kind, flush=True)

        if kind == "hello":
            await ws.send(json.dumps({
                "type": "hello_ok",
                "v": PROTOCOL_VERSION,
                "auth": "guest",
                "my_id": "me_test",
                "grace_seconds": 20.0,
            }))
        elif kind == "find_match":
            await ws.send(json.dumps({
                "type": "match_found",
                "room_id": "room_test_1",
                "player_index": 0,
                "opponent_id": "opponent_test",
                "my_id": "me_test",
                "mode": message.get("mode", "classic"),
            }))
        elif kind == "ready":
            await ws.send(json.dumps({
                "type": "game_start",
                "waves": [[["GUN", 0.5, 1.0, 1.0]]],
            }))
        elif kind == "update_state":
            await ws.send(json.dumps({
                "type": "opponent_state",
                "hp": 93,
                "money": 120.0,
                "wave": 2,
                "p2_state": {"hp": 93, "towers": [], "enemies": []},
                "effects": [],
            }))
            if int(message.get("hp", 100)) <= 0:
                await ws.send(json.dumps({
                    "type": "game_finished",
                    "winner_id": "opponent_test",
                }))
        elif kind == "spell_cast":
            await ws.send(json.dumps({
                "type": "opponent_spell_cast",
                "spell_id": "spell_1",
                "x": 111.0,
                "y": 222.0,
                "radius": 140.0,
                "from_x": -1.0,
                "from_y": -1.0,
            }))


async def main():
    async with websockets.serve(handler, HOST, PORT):
        print(f"[relay] слушаю ws://{HOST}:{PORT}", flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
