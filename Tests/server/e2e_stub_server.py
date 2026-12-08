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
        for uid in ('godot-owner','godot-member','godot-new','godot-guest','godot-guest2','godot-crew'):clan_transactions.register(uid)
        chat_store._exec('UPDATE economy_players SET campaign5=1 WHERE uid=%s',('godot-owner',))
        chat_store._exec('UPDATE reward_wallets SET diamonds=200 WHERE uid=%s',('godot-owner',))
        # Свежий аккаунт для проверки формы «Создать»: пройдена кампания и есть алмазы.
        chat_store._exec('UPDATE economy_players SET campaign5=1 WHERE uid=%s',('godot-new',))
        chat_store._exec('UPDATE reward_wallets SET diamonds=300 WHERE uid=%s',('godot-new',))
        # Separate fixture account for the tower/battle flow: the promo test
        # needs a genuinely fresh account with idempotent reward state.
        chat_store._exec('INSERT INTO reward_wallets(uid,gold,diamonds,revision) VALUES (%s,500,40,1) ON CONFLICT(uid) DO UPDATE SET gold=500,diamonds=40,critical_damage=100,revision=reward_wallets.revision+1',('godot-buyer',))
        # Fresh promo account: has a wallet (500 starting gold) but the code was
        # never redeemed, so the reward is added on top exactly once.
        chat_store._exec('INSERT INTO reward_wallets(uid,gold,diamonds,revision) VALUES (%s,0,0,1) ON CONFLICT(uid) DO UPDATE SET gold=0,diamonds=0,revision=reward_wallets.revision+1',('godot-promo',))
        chat_store._exec('INSERT INTO economy_players(uid,campaign5) VALUES (%s,0) ON CONFLICT(uid) DO NOTHING',('godot-promo',))
        chat_store._exec('INSERT INTO economy_players(uid,campaign5) VALUES (%s,1) ON CONFLICT(uid) DO NOTHING',('godot-buyer',))
        # The v2 battle flow validates the replayed layout against owned cards,
        # so the buyer fixture needs the four starter guns or it gets tower_locked.
        for tower in ('Turret_1T1','Turret_2T1','Turret_3T1','Turret_4T1'):
            chat_store._exec('INSERT INTO economy_cards(uid,card_id,unlocked,amount,level) VALUES (%s,%s,1,0,0) ON CONFLICT(uid,card_id) DO UPDATE SET unlocked=1',('godot-buyer',tower))
        for uid,amount in [('godot-owner',0),('godot-member',10)]:
            chat_store._exec('INSERT INTO economy_cards(uid,card_id,unlocked,amount) VALUES (%s,%s,1,%s) ON CONFLICT(uid,card_id) DO UPDATE SET unlocked=1,amount=excluded.amount',(uid,'Turret_1T1',amount))

        chat_store._commit()
        cid=clan_transactions.create('godot-owner','Owner','Test Clan','owner_create_op_01')['clan_id']
        chat_store.clan_join('godot-member','Member',cid)
        clan_transactions.request_card('godot-owner','Owner','Turret_1T1','owner_request_op01')
        # Витрина для поиска/скриншотов: кланы с разными типами и регионами.
        chat_store.clan_create('godot-test-user','Tester','Стальные волки','Активный клан. Война каждые выходные.','wolf','open',0,'ru')
        chat_store.clan_create('ghost-leader','Ghost','Тени Архипелага','Играем спокойно, помогаем новичкам.','dragon','closed',800,'intl')
        chat_store.clan_invite('godot-test-user','godot-guest','Guest')
        # Роли: второй участник Test Clan становится офицером — так на экране
        # «Участники» видны и повышение, и понижение, и исключение.
        chat_store.clan_join('godot-crew','Crew',1)
        chat_store.clan_promote('godot-owner','godot-member')
        chat_store.clan_promote('godot-owner','godot-member')
        chat_store.clan_promote('godot-owner','godot-crew')
        # Аватары и рамки: чат клана рисует те же иконки, что и профиль.
        chat_store._ensure_progress_tables()
        # В SQLite профиль сам не создаётся (в проде его пишет Firebase), поэтому
        # для стенда заводим строки явно — иначе у всех аватар №1.
        for uid, nick, avatar, frame in (('godot-owner','Owner',7,'frame_amber'),('godot-member','Member',12,'frame_steel'),('godot-crew','Crew',23,'frame_emerald')):
            chat_store._exec(
                'INSERT INTO player_profiles(uid,nick,avatar_id,cosmetic_frame,created_at,last_online) VALUES (%s,%s,%s,%s,0,0) '
                'ON CONFLICT(uid) DO UPDATE SET nick=excluded.nick, avatar_id=excluded.avatar_id, cosmetic_frame=excluded.cosmetic_frame',
                (uid, nick, avatar, frame))
        chat_store._commit()
        # Донаты по заявке: у участников есть карты, поэтому в ленте видно,
        # кто сколько уже отдал.
        try:
            req = chat_store._exec('SELECT id FROM clan_card_requests ORDER BY id DESC LIMIT 1', (), 'one')
            if req:
                for i in range(2):
                    clan_transactions.donate('godot-member', int(req[0]), 'stubdonate_op_%04d' % i)
        except Exception as exc:
            print('donate fixture skipped:', exc, flush=True)
        for nick, text in (('Owner','Клан, привет! Кто идёт в рейд вечером?'),('Member','Я в деле, после 20:00'),('Owner','Отлично, тогда собираемся в 20:30')):
            chat_store.clan_chat_send('godot-owner' if nick == 'Owner' else 'godot-member', nick, text)
        async def verify(token):
            users={'test-token':'godot-test-user','member-token':'godot-member','owner-token':'godot-owner','buyer-token':'godot-buyer','promo-token':'godot-promo','new-token':'godot-new','guest-token':'godot-guest','guest2-token':'godot-guest2','crew-token':'godot-crew'}
            return {'uid':users[token]} if token in users else {'error':'unauthorized'}
        pvp_server.verify_firebase_token=verify
        upstream=await websockets.serve(pvp_server.handler,'127.0.0.1',0,process_request=pvp_server.process_request)
        upstream_port=upstream.sockets[0].getsockname()[1]
        server=await asyncio.start_server(lambda r,w:http_gateway.handle(r,w,upstream_port,verify,chat_store),'127.0.0.1',18766,limit=http_gateway.MAX_HEADER+1)
        print('LOCAL TEST SERVER READY',flush=True)
        async with server: await server.serve_forever()
asyncio.run(main())
