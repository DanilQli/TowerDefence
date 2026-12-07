"""LOCAL TEST ONLY: mock authentication and fixture inventory. NEVER run in production."""
import asyncio, os, sys, tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Server'))
import websockets
import http_gateway, chat_store, provision_promo, clan_transactions, pvp_server
async def main():
    os.environ.pop('CHAT_DATABASE_URL',None); os.environ.pop('DATABASE_URL',None)
    with tempfile.TemporaryDirectory() as path:
        os.environ['CHAT_SQLITE_PATH']=str(Path(path)/'e2e.sqlite')
        os.environ['EXPERIMENTAL_SERVER_ECONOMY']='1'
        provision_promo.provision()
        for uid in ('godot-owner','godot-member'):clan_transactions.register(uid)
        chat_store._exec('UPDATE economy_players SET campaign5=1 WHERE uid=%s',('godot-owner',))
        chat_store._exec('UPDATE reward_wallets SET diamonds=200 WHERE uid=%s',('godot-owner',))
        # Separate fixture account for the tower/battle flow: the promo test
        # needs a genuinely fresh account with idempotent reward state.
        chat_store._exec('INSERT INTO reward_wallets(uid,gold,diamonds,revision) VALUES (%s,500,40,1) ON CONFLICT(uid) DO UPDATE SET gold=500,diamonds=40,revision=reward_wallets.revision+1',('godot-buyer',))
        # Fresh promo account: has a wallet (500 starting gold) but the code was
        # never redeemed, so the reward is added on top exactly once.
        chat_store._exec('INSERT INTO reward_wallets(uid,gold,diamonds,revision) VALUES (%s,0,0,1) ON CONFLICT(uid) DO UPDATE SET gold=0,diamonds=0,revision=reward_wallets.revision+1',('godot-promo',))
        chat_store._exec('INSERT INTO economy_players(uid,campaign5) VALUES (%s,0) ON CONFLICT(uid) DO NOTHING',('godot-promo',))
        chat_store._exec('INSERT INTO economy_players(uid,campaign5) VALUES (%s,1) ON CONFLICT(uid) DO NOTHING',('godot-buyer',))
        for uid,amount in [('godot-owner',0),('godot-member',3)]:
            chat_store._exec('INSERT INTO economy_cards(uid,card_id,unlocked,amount) VALUES (%s,%s,1,%s) ON CONFLICT(uid,card_id) DO UPDATE SET unlocked=1,amount=excluded.amount',(uid,'Turret_1T1',amount))
        chat_store._commit()
        cid=clan_transactions.create('godot-owner','Owner','Test Clan','owner_create_op_01')['clan_id']
        chat_store.clan_join('godot-member','Member',cid)
        clan_transactions.request_card('godot-owner','Owner','Turret_1T1','owner_request_op01')
        async def verify(token):
            users={'test-token':'godot-test-user','member-token':'godot-member','owner-token':'godot-owner','buyer-token':'godot-buyer','promo-token':'godot-promo'}
            return {'uid':users[token]} if token in users else {'error':'unauthorized'}
        pvp_server.verify_firebase_token=verify
        upstream=await websockets.serve(pvp_server.handler,'127.0.0.1',0,process_request=pvp_server.process_request)
        upstream_port=upstream.sockets[0].getsockname()[1]
        server=await asyncio.start_server(lambda r,w:http_gateway.handle(r,w,upstream_port,verify,chat_store),'127.0.0.1',18766,limit=http_gateway.MAX_HEADER+1)
        print('LOCAL TEST SERVER READY',flush=True)
        async with server: await server.serve_forever()
asyncio.run(main())
