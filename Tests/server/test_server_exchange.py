import importlib, os, sys, tempfile, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Server'))
import chat_store as db, clan_transactions as econ
class ServerExchangeTests(unittest.TestCase):
 def setUp(self):
  self.old={k:os.environ.get(k) for k in ('CHAT_DATABASE_URL','DATABASE_URL','CHAT_SQLITE_PATH')}
  for k in ('CHAT_DATABASE_URL','DATABASE_URL'):os.environ.pop(k,None)
  self.tmp=tempfile.TemporaryDirectory();os.environ['CHAT_SQLITE_PATH']=str(Path(self.tmp.name)/'test.sqlite');importlib.reload(db)
  econ.register('player')
  db._exec('UPDATE reward_wallets SET gold=20000,diamonds=300 WHERE uid=%s',('player',));db._commit()
 def tearDown(self):
  db._SQLITE_CONN.close();db._SQLITE_CONN=None;db._MODE='';self.tmp.cleanup()
  for k,v in self.old.items():
   if v is None:os.environ.pop(k,None)
   else:os.environ[k]=v
 def test_server_catalog_and_retry(self):
  result=econ.exchange('player','ex_d2g_small','exchange_operation_01')
  self.assertEqual(result,econ.exchange('player','ex_d2g_small','exchange_operation_01'))
  state=econ.snapshot('player');self.assertEqual((state['gold'],state['diamonds']),(20450,270))
  with self.assertRaisesRegex(econ.EconomyError,'operation_conflict'):econ.exchange('player','ex_d2t_small','exchange_operation_01')
  econ.exchange('player','ex_d2t_small','exchange_operation_02')
  state=econ.snapshot('player');self.assertEqual((state['diamonds'],state['tokens']),(225,12))
  with self.assertRaisesRegex(econ.EconomyError,'invalid_offer'):econ.exchange('player','unknown','exchange_operation_03')
 def test_weekly_limit_across_concurrent_requests_and_next_week(self):
  def attempt(i):
   try:return econ.exchange('player','ex_g2d_weekly','weekly_operation_%03d'%i,now=1000000)
   except econ.EconomyError as e:return str(e)
  with ThreadPoolExecutor(max_workers=10) as pool:results=list(pool.map(attempt,range(10)))
  self.assertEqual(sum(isinstance(r,dict) for r in results),1)
  state=econ.snapshot('player');self.assertEqual((state['gold'],state['diamonds']),(12500,310))
  self.assertTrue(econ.exchange('player','ex_g2d_weekly','weekly_nextweek_01',now=1000000+7*86400)['ok'])
 def test_failed_receipt_rolls_back_balance_and_limit(self):
  original=db._exec
  def fail(sql,params=(),fetch='none'):
   if sql.startswith('INSERT INTO economy_receipts'):raise RuntimeError('fault')
   return original(sql,params,fetch)
  with patch.object(db,'_exec',side_effect=fail):
   with self.assertRaises(RuntimeError):econ.exchange('player','ex_g2d_weekly','weekly_operation_01',now=1000000)
  state=econ.snapshot('player');self.assertEqual((state['gold'],state['diamonds']),(20000,300))
  self.assertTrue(econ.exchange('player','ex_g2d_weekly','weekly_operation_01',now=1000000)['ok'])
 def test_redeem_before_register_preserves_initial_and_promo_gold(self):
  import provision_promo, server_rewards
  provision_promo.provision()
  self.assertTrue(server_rewards.redeem('fresh',provision_promo.CODE,provision_promo.EXPIRY-1)[0])
  first=econ.register('fresh');second=econ.register('fresh')
  self.assertEqual(first,second)
  self.assertEqual((first['gold'],first['diamonds']),(500+provision_promo.GOLD,provision_promo.DIAMONDS))
  self.assertEqual(first['skins'],[server_rewards.SKIN])
 def test_default_account_is_granted_only_once(self):
  a=econ.register('new'); b=econ.register('new')
  self.assertEqual(a,b);self.assertEqual(a['gold'],500)
  self.assertEqual([k for k,v in a['cards'].items() if v['unlocked']],['Turret_1T1','Turret_2T1','Turret_3T1','Turret_4T1'])
if __name__=='__main__':unittest.main()
