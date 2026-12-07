"""Gateway-level checks for tower purchase and campaign result verification."""
import asyncio, importlib, json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch
import websockets
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Server'))
import chat_store, http_gateway, clan_transactions as econ

class EconomyFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = {k: os.environ.get(k) for k in ('CHAT_DATABASE_URL', 'DATABASE_URL', 'CHAT_SQLITE_PATH')}
        for k in ('CHAT_DATABASE_URL', 'DATABASE_URL'):
            os.environ.pop(k, None)
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['CHAT_SQLITE_PATH'] = str(Path(self.tmp.name) / 'db.sqlite')
        importlib.reload(chat_store)
        async def verify(token):
            return {'uid': token} if token in ('owner', 'other') else {'error': 'bad'}
        async def echo(ws):
            async for item in ws:
                await ws.send(item)
        self.up = await websockets.serve(echo, '127.0.0.1', 0)
        self.gw = await asyncio.start_server(
            lambda r, w: http_gateway.handle(r, w, self.up.sockets[0].getsockname()[1], verify, chat_store),
            '127.0.0.1', 0, limit=http_gateway.MAX_HEADER + 1)
        self.port = self.gw.sockets[0].getsockname()[1]
        self.env = patch.dict(os.environ, {'EXPERIMENTAL_SERVER_ECONOMY': '1'})
        self.env.start()

    async def asyncTearDown(self):
        self.env.stop()
        self.gw.close(); await self.gw.wait_closed()
        self.up.close(); await self.up.wait_closed()
        chat_store._SQLITE_CONN.close(); chat_store._SQLITE_CONN = None; chat_store._MODE = ''
        self.tmp.cleanup()
        for k, v in self.old.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v

    async def post(self, path, token, data):
        body = json.dumps(data).encode()
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        writer.write((f'POST {path} HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n'
                      f'Authorization: Bearer {token}\r\nContent-Length: {len(body)}\r\n\r\n').encode() + body)
        await writer.drain()
        head = await reader.readuntil(b'\r\n\r\n')
        length = int(dict(line.split(b': ', 1) for line in head[:-4].split(b'\r\n')[1:])[b'Content-Length'])
        payload = await reader.readexactly(length)
        writer.close()
        return int(head.split()[1]), json.loads(payload)

    async def test_tower_and_battle_over_http(self):
        code, reg = await self.post('/api/economy/register', 'owner', {})
        self.assertEqual(code, 200)
        self.assertEqual(reg['wallet']['gold'], 500)
        # Turret_2T1 is one of the four starter towers, so upgrading needs cards
        # the fresh account does not have; the client-supplied gold is ignored.
        code, refused = await self.post('/api/economy/tower', 'owner', {'card_id': 'Turret_2T1', 'gold': 0, 'op_id': 'tower_operation_0001'})
        self.assertEqual((code, refused['error']), (400, 'not_enough_cards'))
        code, sold = await self.post('/api/economy/tower', 'owner', {'card_id': 'Turret_5T1', 'gold': 1, 'op_id': 'tower_operation_0002'})
        self.assertEqual(code, 200)
        self.assertEqual(sold['wallet']['gold'], 250)  # the server price, not the client's 1
        self.assertEqual(sold['wallet']['cards']['Turret_5T1']['unlocked'], True)
        # Reporting a battle that was never started is refused.
        code, refused = await self.post('/api/economy/battle/finish', 'owner',
                                        {'level': 1, 'stars': 3, 'score': 900, 'waves': 5, 'op_id': 'battle_finish_op_0001'})
        self.assertEqual((code, refused['error']), (400, 'battle_not_started'))
        code, started = await self.post('/api/economy/battle/start', 'owner',
                                        {'level': 1, 'started_at': int(time.time()) - 30, 'op_id': 'battle_start_op_0001'})
        self.assertEqual(code, 200)
        code, finished = await self.post('/api/economy/battle/finish', 'owner',
                                         {'level': 1, 'stars': 3, 'score': 900, 'waves': 5, 'op_id': 'battle_finish_op_0002'})
        self.assertEqual(code, 200)
        self.assertTrue(finished['first_clear'])
        self.assertEqual(finished['wallet']['diamonds'], 1)
        self.assertEqual(finished['wallet']['campaign']['1'], 3)
        self.assertEqual(finished['wallet']['card_bank'], {'common': 6, 'rare': 2})
        # Another account cannot ride on the owner's attempt.
        code, other = await self.post('/api/economy/battle/finish', 'other',
                                      {'level': 1, 'stars': 3, 'score': 900, 'waves': 5, 'op_id': 'battle_finish_op_0003'})
        self.assertEqual((code, other['error']), (400, 'battle_not_started'))

if __name__ == '__main__':
    unittest.main()
