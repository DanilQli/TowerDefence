"""End-to-end HTTP framing, clan authorization and WebSocket tunnel tests."""
import asyncio
import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
import websockets
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Server'))
import chat_store
import http_gateway

class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old={k:os.environ.get(k) for k in ('CHAT_DATABASE_URL','DATABASE_URL','CHAT_SQLITE_PATH')}
        os.environ.pop('CHAT_DATABASE_URL',None); os.environ.pop('DATABASE_URL',None)
        self.tmp=tempfile.TemporaryDirectory(); os.environ['CHAT_SQLITE_PATH']=str(Path(self.tmp.name)/'db.sqlite')
        importlib.reload(chat_store)
        self.assertTrue(chat_store.clan_create('owner','Owner','Test Clan')[0])
        self.cid=chat_store.clan_search('Test')[0]['id']
        async def verify(token): return {'uid':token} if token in ('owner','member','outsider') else {'error':'bad'}
        async def echo(ws):
            async for item in ws: await ws.send(item)
        self.up=await websockets.serve(echo,'127.0.0.1',0)
        port=self.up.sockets[0].getsockname()[1]
        self.gw=await asyncio.start_server(lambda r,w:http_gateway.handle(r,w,port,verify,chat_store),'127.0.0.1',0,limit=http_gateway.MAX_HEADER+1)
        self.port=self.gw.sockets[0].getsockname()[1]
    async def asyncTearDown(self):
        self.gw.close(); await self.gw.wait_closed(); self.up.close(); await self.up.wait_closed()
        chat_store._SQLITE_CONN.close(); chat_store._SQLITE_CONN=None; chat_store._MODE=''
        self.tmp.cleanup()
        for k,v in self.old.items():
            if v is None: os.environ.pop(k,None)
            else: os.environ[k]=v
    async def raw(self,request):
        r,w=await asyncio.open_connection('127.0.0.1',self.port); w.write(request); await w.drain(); data=await r.read(); w.close(); await w.wait_closed(); return data
    async def post(self,path,token,data):
        body=json.dumps(data).encode()
        response=await self.raw((f'POST {path} HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nAuthorization: Bearer {token}\r\nContent-Length: {len(body)}\r\n\r\n').encode()+body)
        head,payload=response.split(b'\r\n\r\n',1)
        return int(head.split()[1]),json.loads(payload)
    async def test_clan_actions_and_impersonation(self):
        code,_=await self.post('/api/clan/join','member',{'clan_id':self.cid,'nick':'Member','uid':'owner'}); self.assertEqual(code,200)
        code,_=await self.post('/api/clan/chat/send','member',{'nick':'Member','text':'Hello','uid':'owner'}); self.assertEqual(code,200)
        chat_msgs = [m for m in chat_store.clan_my('owner')['messages'] if m['kind'] == 'chat']
        self.assertEqual(chat_msgs[0]['from_uid'],'member')
        code,payload=await self.post('/api/clan/promote','member',{'target_uid':'member','uid':'owner'}); self.assertEqual((code,payload['error']),(400,'forbidden'))
        code,_=await self.post('/api/clan/promote','owner',{'target_uid':'member'}); self.assertEqual(code,200)
        code,_=await self.post('/api/clan/leave','member',{}); self.assertEqual(code,200)
    async def test_auth_and_fail_closed_economy(self):
        code,_=await self.post('/api/clan/join','bad',{'clan_id':self.cid}); self.assertEqual(code,401)
        for path in ['/api/clan/create','/api/clan/cards/donate','/api/clan/cards/request','/api/promo/redeem']:
            code,_=await self.post(path,'owner',{}); self.assertEqual(code,503)
    async def test_framing_rejects_duplicate_length_and_chunking(self):
        for headers in [b'Content-Length: 2\r\nContent-Length: 2\r\n',b'Content-Length: 2\r\nTransfer-Encoding: chunked\r\n']:
            resp=await self.raw(b'POST /api/clan/join HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n'+headers+b'\r\n{}')
            self.assertIn(b' 400 ',resp.split(b'\r\n',1)[0])
    async def test_experimental_economy_http_uses_server_values(self):
        from unittest.mock import patch
        import clan_transactions as econ
        import provision_promo
        with patch.dict(os.environ, {'EXPERIMENTAL_SERVER_ECONOMY':'1'}):
            code, account = await self.post('/api/economy/register','owner',{'uid':'member','diamonds':999999,'campaign5':True})
            self.assertEqual(code,200)
            self.assertEqual(account['wallet']['diamonds'],0)
            self.assertFalse(account['wallet']['campaign5'])
            provision_promo.provision()
            code, response = await self.post('/api/promo/redeem','owner',{'code':provision_promo.CODE,'uid':'member','gold':999999})
            self.assertEqual(code,200)
            # 500 стартовых + награда промокода (5000 монет, 999 алмазов).
            self.assertEqual(response['wallet']['gold'],500+provision_promo.GOLD)
            self.assertEqual(response['wallet']['diamonds'],provision_promo.DIAMONDS)
            code, retry = await self.post('/api/promo/redeem','owner',{'code':provision_promo.CODE})
            # Повтор отдаёт тот же чек плюс пометку already_redeemed, чтобы
            # клиент не начислил карты второй раз.
            self.assertTrue(retry['reward'].get('already_redeemed'))
            self.assertEqual({k:v for k,v in retry['reward'].items() if k!='already_redeemed'},
                             response['reward'])
            self.assertEqual(retry['wallet']['gold'],500+provision_promo.GOLD)
            code, result = await self.post('/api/clan/create','owner',{'name':'Other Clan','nick':'Owner','op_id':'create_operation_01','campaign5':True,'diamonds':1000})
            self.assertEqual((code,result['error']),(400,'campaign_required'))
            code, _ = await self.post('/api/economy/grant','owner',{'gold':100000})
            self.assertEqual(code,404)

    async def test_websocket_upgrade_and_messages(self):
        async with websockets.connect(f'ws://127.0.0.1:{self.port}/') as ws:
            await ws.send('hello'); self.assertEqual(await asyncio.wait_for(ws.recv(),2),'hello')
            await ws.send(b'bytes'); self.assertEqual(await asyncio.wait_for(ws.recv(),2),b'bytes')
if __name__=='__main__': unittest.main()
