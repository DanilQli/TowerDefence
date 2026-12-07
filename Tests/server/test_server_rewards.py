import importlib, os, sys, tempfile, time, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Server'))
import chat_store, server_rewards
class RewardTests(unittest.TestCase):
    def setUp(self):
        self.old={k:os.environ.get(k) for k in ('CHAT_DATABASE_URL','DATABASE_URL','CHAT_SQLITE_PATH')}
        os.environ.pop('CHAT_DATABASE_URL',None);os.environ.pop('DATABASE_URL',None)
        self.tmp=tempfile.TemporaryDirectory();os.environ['CHAT_SQLITE_PATH']=str(Path(self.tmp.name)/'test.sqlite')
        importlib.reload(chat_store)
        with chat_store._LOCK: server_rewards._ensure()
        self.expires=int(time.time())+3600
        chat_store._exec('INSERT INTO promo_codes(code,reward_gold,reward_diamonds,reward_cosmetics,expires_at,max_uses,uses_count,active) VALUES (%s,500,20,%s,%s,100,0,1)',('BUNNYHUG2027','["'+server_rewards.SKIN+'"]',self.expires))
        chat_store._commit()
    def tearDown(self):
        chat_store._SQLITE_CONN.close();chat_store._SQLITE_CONN=None;chat_store._MODE='';self.tmp.cleanup()
        for k,v in self.old.items():
            if v is None:os.environ.pop(k,None)
            else:os.environ[k]=v
    def test_retry_after_expiration_is_identical_no_double_grant(self):
        first=server_rewards.redeem('alice','BUNNYHUG2027',self.expires-1)
        second=server_rewards.redeem('alice','BUNNYHUG2027',self.expires+10)
        self.assertEqual(first,second)
        self.assertEqual(server_rewards.snapshot('alice'),{'gold':500,'diamonds':20,'skins':[server_rewards.SKIN]})
        self.assertEqual(server_rewards.redeem('bob','BUNNYHUG2027',self.expires)[1],'expired')
    def test_crash_rolls_back_everything(self):
        orig=chat_store._exec
        def fail(sql,params=(),fetch='none'):
            if sql.startswith('INSERT INTO reward_receipts'):raise RuntimeError('crash')
            return orig(sql,params,fetch)
        with patch.object(chat_store,'_exec',side_effect=fail):
            with self.assertRaises(RuntimeError):server_rewards.redeem('alice','BUNNYHUG2027')
        self.assertEqual(server_rewards.snapshot('alice'),{'gold':0,'diamonds':0,'skins':[]})
        self.assertEqual(chat_store._exec('SELECT uses_count FROM promo_codes',(),'one')[0],0)
        self.assertTrue(server_rewards.redeem('alice','BUNNYHUG2027')[0])
    def test_limit_and_duplicate_parallel(self):
        users=['user'+str(i) for i in range(110)]+['user0']*10
        with ThreadPoolExecutor(max_workers=20) as pool:
            results=list(pool.map(lambda u:server_rewards.redeem(u,'BUNNYHUG2027'),users))
        self.assertEqual(sum(r[1]=='limit_reached' for r in results),10)
        self.assertEqual(chat_store._exec('SELECT uses_count FROM promo_codes',(),'one')[0],100)
        self.assertEqual(server_rewards.snapshot('user0')['gold'],500)
if __name__=='__main__':unittest.main()
