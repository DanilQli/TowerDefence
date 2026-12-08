"""Optional real PostgreSQL integration. Set TEST_POSTGRES_DSN to an isolated test DB.
Uses separate OS processes, not only a shared Python lock. Never point at production.
"""
import concurrent.futures
import importlib
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Server'))

def _redeem_worker(uid):
    import chat_store
    return chat_store.redeem_promo_code(uid,'PGTEST2027')[:2]

def _reward_worker(uid):
    import server_rewards
    return server_rewards.redeem(uid, "PGREWARD2027")

def _exchange_worker(args):
    import clan_transactions as econ
    try: return econ.exchange(*args)
    except econ.EconomyError as exc: return str(exc)

def _donate_worker(args):
    import clan_transactions as econ
    try: return econ.donate(*args)
    except econ.EconomyError as exc: return str(exc)

def _join_worker(args):
    import chat_store
    return chat_store.clan_join(args[0],args[0],args[1])

def _battle_finish_worker(args):
    import clan_transactions as econ
    try: return econ.battle_finish(*args)
    except econ.EconomyError as exc: return str(exc)

@unittest.skipUnless(os.environ.get('TEST_POSTGRES_DSN'), 'isolated PostgreSQL DSN not configured')
class PostgresIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ['CHAT_DATABASE_URL']=os.environ['TEST_POSTGRES_DSN']
        import chat_store
        cls.c=importlib.reload(chat_store)
        cls.c._init_db()
        if cls.c._MODE != 'postgres': raise RuntimeError('expected Postgres')
        with cls.c._PG_CONN.cursor() as cur:
            # Изоляция: либо отдельная БД td_test_*, либо отдельная схема td_test
            # в общей БД (на shared-хостинге создать БД нельзя, а схема — можно).
            cur.execute("SELECT current_database(), current_schema()")
            _db, _schema = cur.fetchone()
            if not (_db.startswith("td_test_") or _schema == "td_test"):
                raise RuntimeError("Refusing destructive tests outside td_test_* database / td_test schema")
        with cls.c._LOCK:
            cls.c._ensure_clan_tables(); cls.c._ensure_promo_tables()
            import server_rewards, clan_transactions
            server_rewards._ensure()
            clan_transactions._ensure()
        with cls.c._PG_CONN.cursor() as cur:
            cur.execute('TRUNCATE clan_card_requests,clan_messages,clan_members,clans,promo_redemptions,promo_codes,reward_wallets,reward_skins,reward_receipts,economy_players,economy_cards,economy_receipts,exchange_limits RESTART IDENTITY')
            cur.execute("INSERT INTO promo_codes(code,reward_gold,reward_diamonds,reward_cosmetics,expires_at,max_uses,uses_count,active) VALUES (%s,500,20,%s,%s,100,0,TRUE)",('PGTEST2027','["skin:Turret_2T1:promo_star_bunny"]',int(time.time())+3600))
    @classmethod
    def tearDownClass(cls):
        cls.c._PG_CONN.close(); cls.c._PG_CONN=None; cls.c._MODE=''; os.environ.pop('CHAT_DATABASE_URL',None)
    def test_01_promo_limit_multiple_processes(self):
        import multiprocessing
        with concurrent.futures.ProcessPoolExecutor(max_workers=8,mp_context=multiprocessing.get_context('spawn')) as pool:
            results=list(pool.map(_redeem_worker,['pguid'+str(i) for i in range(110)]))
        self.assertEqual(sum(bool(r[0]) for r in results),100)
        self.assertEqual(sum(r[1]=='limit_reached' for r in results),10)
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT uses_count FROM promo_codes WHERE code=%s',('PGTEST2027',));self.assertEqual(cur.fetchone()[0],100)
    def test_015_durable_rewards_multi_process_retry(self):
        import multiprocessing
        import server_rewards
        self.c._exec("INSERT INTO promo_codes(code,reward_gold,reward_diamonds,reward_cosmetics,expires_at,max_uses,uses_count,active) VALUES (%s,500,20,%s,%s,100,0,TRUE)", ('PGREWARD2027','["'+server_rewards.SKIN+'"]',int(time.time())+3600))
        with concurrent.futures.ProcessPoolExecutor(max_workers=8,mp_context=multiprocessing.get_context('spawn')) as pool:
            results=list(pool.map(_reward_worker,['rewarduid'+str(i) for i in range(110)]+['rewarduid0']*8))
        self.assertEqual(sum(r[1]=='limit_reached' for r in results),10)
        self.assertEqual(server_rewards.snapshot('rewarduid0'),{'gold':500,'diamonds':20,'skins':[server_rewards.SKIN]})
        self.assertEqual(self.c._exec('SELECT uses_count FROM promo_codes WHERE code=%s',('PGREWARD2027',),'one')[0],100)

    def test_025_battle_payout_once_across_processes(self):
        import multiprocessing
        import uuid
        import clan_transactions as econ
        self.c._exec('DELETE FROM economy_waves'); self.c._commit()
        for lvl,count in ((7,9),(8,10)):
            self.c._exec('INSERT INTO economy_waves(level,waves) VALUES (%s,%s)',(lvl,count))
        self.c._exec('DELETE FROM economy_campaign WHERE uid=%s',('battler',))
        self.c._exec('DELETE FROM economy_card_bank WHERE uid=%s',('battler',))
        self.c._exec('DELETE FROM economy_battles WHERE uid=%s',('battler',))
        self.c._exec('DELETE FROM economy_receipts WHERE uid=%s',('battler',))
        self.c._commit()
        econ.register('battler')
        paid=0; bank_common=0; bank_rare=0
        for level in (7,8):
            now=int(time.time())
            econ.battle_start('battler',level,now-60,'pg_start_%d_%s' % (level,uuid.uuid4().hex[:6]))
            args=[('battler',level,3,900,9 if level==7 else 10,'pg_finish_%d_%d_%s' % (level,i,uuid.uuid4().hex[:6]),now) for i in range(6)]
            with concurrent.futures.ProcessPoolExecutor(max_workers=6,mp_context=multiprocessing.get_context('spawn')) as pool:
                results=list(pool.map(_battle_finish_worker,args))
            wins=[r for r in results if isinstance(r,dict) and r['first_clear']]
            self.assertEqual(len(wins),1,results)
            # Every duplicate either saw the paid result or an "already paid"
            # one; none of them may crash or be rejected for a missing attempt.
            self.assertFalse([r for r in results if not isinstance(r,dict)],results)
            paid+=wins[0]['gold']
            bank_common+=wins[0]['cards'][0]
            bank_rare+=wins[0]['cards'][1]
        snap=econ.snapshot('battler')
        self.assertEqual(snap['campaign'],{'7':3,'8':3})
        self.assertEqual(snap['diamonds'],2)
        self.assertEqual(snap['card_bank'],{'common':bank_common,'rare':bank_rare})
        self.assertEqual(snap['gold'],500+paid)

    def test_03_clan_economy_parallel_transfers(self):
        import multiprocessing
        import clan_transactions as econ
        for uid in ('owner-economy','donor1','donor2'):
            econ.register(uid)
        self.c._exec('UPDATE economy_players SET campaign5=1 WHERE uid=%s',('owner-economy',))
        self.c._exec('UPDATE reward_wallets SET diamonds=100 WHERE uid=%s',('owner-economy',))
        for uid,amount in [('owner-economy',0),('donor1',8),('donor2',8)]:
            self.c._exec('INSERT INTO economy_cards(uid,card_id,unlocked,amount) VALUES (%s,%s,1,%s) ON CONFLICT(uid,card_id) DO UPDATE SET unlocked=1,amount=excluded.amount',(uid,'Turret_1T1',amount))
        result=econ.create('owner-economy','Owner','Economy PG Clan','economy_create_001')
        self.assertEqual(econ.create('owner-economy','Owner','Economy PG Clan','economy_create_001'),result)
        self.assertEqual(econ.snapshot('owner-economy')['diamonds'],0)
        for uid in ('donor1','donor2'): self.assertTrue(self.c.clan_join(uid,uid,result['clan_id'])[0])
        rid=econ.request_card('owner-economy','Owner','Turret_1T1','economy_request_01')['request_id']
        args=[('donor1' if i%2 else 'donor2',rid,'economy_donate_%03d'%i) for i in range(16)]
        with concurrent.futures.ProcessPoolExecutor(max_workers=8,mp_context=multiprocessing.get_context('spawn')) as pool:
            results=list(pool.map(_donate_worker,args))
        self.assertEqual(sum(isinstance(r,dict) for r in results),10)
        self.assertEqual(econ.snapshot('owner-economy')['cards']['Turret_1T1']['amount'],10)
        remaining=econ.snapshot('donor1')['cards']['Turret_1T1']['amount']+econ.snapshot('donor2')['cards']['Turret_1T1']['amount']
        self.assertEqual(remaining,6)

    def test_04_parallel_weekly_exchange(self):
        import multiprocessing
        import clan_transactions as econ
        econ.register('exchange-user')
        self.c._exec('UPDATE reward_wallets SET gold=20000,diamonds=0 WHERE uid=%s',('exchange-user',))
        args=[('exchange-user','ex_g2d_weekly','pg_weekly_operation_%03d'%i,1000000) for i in range(12)]
        with concurrent.futures.ProcessPoolExecutor(max_workers=8,mp_context=multiprocessing.get_context('spawn')) as pool:
            results=list(pool.map(_exchange_worker,args))
        self.assertEqual(sum(isinstance(r,dict) for r in results),1)
        state=econ.snapshot('exchange-user')
        self.assertEqual((state['gold'],state['diamonds']),(12500,10))

    def test_02_multi_process_join_and_atomic_rollback(self):
        import multiprocessing
        self.assertTrue(self.c.clan_create('pgowner','Owner','PG Clan')[0])
        cid=self.c.clan_search('PG Clan')[0]['id']
        with concurrent.futures.ProcessPoolExecutor(max_workers=5,mp_context=multiprocessing.get_context('spawn')) as pool:
            results=list(pool.map(_join_worker,[('sameperson',cid)]*10))
        self.assertEqual(sum(bool(r[0]) for r in results),1)
        self.assertTrue(self.c.clan_promote('pgowner','sameperson')[0])
        original=self.c._exec
        def fail(sql,params=(),fetch='none'):
            if sql.startswith('UPDATE clans SET owner_uid'): raise RuntimeError('fault')
            return original(sql,params,fetch)
        with patch.object(self.c,'_exec',side_effect=fail):
            with self.assertRaises(RuntimeError): self.c.clan_leave('pgowner')
        self.assertEqual(self.c.clan_my('pgowner')['clan']['my_role'],'owner')
        self.assertEqual(self.c.clan_my('sameperson')['clan']['my_role'],'officer')
