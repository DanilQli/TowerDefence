import importlib,os,sys,tempfile,unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Server'))
import chat_store as db, clan_transactions as econ
class ClanTransactionTests(unittest.TestCase):
    def setUp(self):
        self.old={k:os.environ.get(k) for k in ('CHAT_DATABASE_URL','DATABASE_URL','CHAT_SQLITE_PATH')}
        for k in ('CHAT_DATABASE_URL','DATABASE_URL'):os.environ.pop(k,None)
        self.tmp=tempfile.TemporaryDirectory();os.environ['CHAT_SQLITE_PATH']=str(Path(self.tmp.name)/'db.sqlite');importlib.reload(db)
        for uid in ('owner','member','other'):econ.register(uid)
        # Trusted test fixture; these values are NEVER accepted from an API client.
        db._exec('UPDATE economy_players SET campaign5=1 WHERE uid=%s',('owner',))
        db._exec('UPDATE reward_wallets SET diamonds=200 WHERE uid=%s',('owner',))
        for uid,card,amount in [('owner','Turret_1T1',0),('member','Turret_1T1',7),('other','Turret_1T1',7),('owner','Turret_2T1',0)]:
            db._exec('INSERT INTO economy_cards(uid,card_id,unlocked,amount) VALUES (%s,%s,1,%s) ON CONFLICT(uid,card_id) DO UPDATE SET unlocked=1,amount=excluded.amount',(uid,card,amount))
        db._commit()
    def tearDown(self):
        db._SQLITE_CONN.close();db._SQLITE_CONN=None;db._MODE='';self.tmp.cleanup()
        for k,v in self.old.items():
            if v is None:os.environ.pop(k,None)
            else:os.environ[k]=v
    def create(self):
        result=econ.create('owner','Owner','My Clan','create_operation_01')
        self.assertTrue(db.clan_join('member','Member',result['clan_id'])[0])
        self.assertTrue(db.clan_join('other','Other',result['clan_id'])[0])
        return result
    def test_create_debit_and_idempotence(self):
        first=self.create();second=econ.create('owner','Owner','My Clan','create_operation_01')
        self.assertEqual(first,second);self.assertEqual(econ.snapshot('owner')['diamonds'],100)
        with self.assertRaisesRegex(econ.EconomyError,'operation_conflict'):econ.create('owner','Owner','Other Clan','create_operation_01')
    def test_creation_validation_and_rollback(self):
        with self.assertRaisesRegex(econ.EconomyError,'campaign_required'):econ.create('member','M','Test Clan','member_create_op_1')
        original=db._exec
        def fail(sql,params=(),fetch='none'):
            if sql.startswith('INSERT INTO economy_receipts'):raise RuntimeError('crash')
            return original(sql,params,fetch)
        with patch.object(db,'_exec',side_effect=fail):
            with self.assertRaises(RuntimeError):econ.create('owner','Owner','My Clan','create_operation_01')
        self.assertEqual(econ.snapshot('owner')['diamonds'],200)
        self.assertEqual(db.clan_search('My Clan'),[])
    def test_card_limits_cooldown_idempotent_transfers(self):
        self.create()
        request=econ.request_card('owner','Owner','Turret_1T1','request_operation1',now=100000)
        self.assertEqual((request['rarity'],request['max']),('common',10))
        with self.assertRaisesRegex(econ.EconomyError,'cooldown'):econ.request_card('owner','Owner','Turret_2T1','request_operation2',now=100001)
        with self.assertRaisesRegex(econ.EconomyError,'self_donate'):econ.donate('owner',request['request_id'],'self_donate_op_01')
        first=econ.donate('member',request['request_id'],'donation_operation_1')
        self.assertEqual(first,econ.donate('member',request['request_id'],'donation_operation_1'))
        self.assertEqual(econ.snapshot('owner')['cards']['Turret_1T1']['amount'],1)
        self.assertEqual(econ.snapshot('member')['cards']['Turret_1T1']['amount'],6)
        rare=econ.request_card('owner','Owner','Turret_2T1','request_operation3',now=100000+8*3600)
        self.assertEqual((rare['rarity'],rare['max']),('rare',4))
    def test_concurrent_donations_never_overfill(self):
        self.create();rid=econ.request_card('owner','Owner','Turret_1T1','request_operation1',now=100000)['request_id']
        def donate(i):
            try:return econ.donate('member' if i%2 else 'other',rid,'donation_operation_%03d'%i)
            except econ.EconomyError as e:return str(e)
        with ThreadPoolExecutor(max_workers=12) as pool:results=list(pool.map(donate,range(14)))
        # По 4 карты от каждого из двух участников — 8 из 10, заявка остаётся открытой.
        self.assertEqual(sum(isinstance(r,dict) for r in results),8)
        self.assertEqual(econ.snapshot('owner')['cards']['Turret_1T1']['amount'],8)
        rows=db._exec('SELECT uid,amount FROM clan_card_donations WHERE request_id=%s ORDER BY uid',(rid,),'all')
        self.assertEqual([(str(r[0]),int(r[1])) for r in rows],[('member',4),('other',4)])
        self.assertEqual(len(db.clan_my('owner')['requests']),1)

    def test_donor_limit_per_request(self):
        self.create();rid=econ.request_card('owner','Owner','Turret_1T1','request_operation1',now=100000)['request_id']
        # Один участник — максимум 4 карты в одну заявку.
        for i in range(4):
            econ.donate('member',rid,'donation_limit_%03d'%i)
        with self.assertRaises(econ.EconomyError) as ctx:
            econ.donate('member',rid,'donation_limit_%03d'%9)
        self.assertEqual(str(ctx.exception),'donation_limit')
        # Второй участник не затронут лимитом первого.
        self.assertTrue(econ.donate('other',rid,'donation_other_%03d'%1)['ok'])
        rows=db._exec('SELECT uid,amount FROM clan_card_donations WHERE request_id=%s ORDER BY uid',(rid,),'all')
        self.assertEqual([(str(r[0]),int(r[1])) for r in rows],[('member',4),('other',1)])
        req=db._exec('SELECT amount_got,amount_max FROM clan_card_requests WHERE id=%s',(rid,),'one')
        self.assertEqual((int(req[0]),int(req[1])),(5,10))
        # Клиентские «лишние» поля не влияют: количество считает сервер.
        r=econ.donate('other',rid,'donation_other_%03d'%2)
        self.assertEqual(r['donated_by_me'],2)
        self.assertEqual(r['donor_limit'],4)
if __name__=='__main__':unittest.main()
