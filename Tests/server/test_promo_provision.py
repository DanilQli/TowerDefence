import importlib,os,sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Server'))
import chat_store,server_rewards,provision_promo
class ProvisionTests(unittest.TestCase):
 def setUp(self):
  self.env={k:os.environ.get(k) for k in ('CHAT_DATABASE_URL','DATABASE_URL','CHAT_SQLITE_PATH')}
  for k in ('CHAT_DATABASE_URL','DATABASE_URL'):os.environ.pop(k,None)
  self.tmp=tempfile.TemporaryDirectory();os.environ['CHAT_SQLITE_PATH']=str(Path(self.tmp.name)/'x.sqlite');importlib.reload(chat_store)
 def tearDown(self):
  chat_store._SQLITE_CONN.close();chat_store._SQLITE_CONN=None;chat_store._MODE='';self.tmp.cleanup()
  for k,v in self.env.items():
   if v is None:os.environ.pop(k,None)
   else:os.environ[k]=v
 def test_idempotent_preserves_counter(self):
  self.assertTrue(provision_promo.provision()['created'])
  self.assertTrue(server_rewards.redeem('uid',provision_promo.CODE,provision_promo.EXPIRY-1)[0])
  self.assertEqual(provision_promo.provision(),{'created':False,'uses_count':1})
  self.assertEqual(server_rewards.snapshot('uid')['gold'],500)
  self.assertEqual(server_rewards.redeem('late',provision_promo.CODE,provision_promo.EXPIRY)[1],'expired')
 def test_conflict_not_overwritten(self):
  provision_promo.provision();chat_store._exec('UPDATE promo_codes SET max_uses=4 WHERE code=%s',(provision_promo.CODE,));chat_store._commit()
  with self.assertRaisesRegex(RuntimeError,'conflict'):provision_promo.provision()
  self.assertEqual(chat_store._exec('SELECT max_uses FROM promo_codes',(),'one')[0],4)
if __name__=='__main__':unittest.main()
