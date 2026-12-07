"""Local SQLite tests only; no production promo is created by this file."""
import importlib
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Server'))
import chat_store

class PromoStoreTests(unittest.TestCase):
    def setUp(self):
        self.env = {k: os.environ.get(k) for k in ('CHAT_DATABASE_URL','DATABASE_URL','CHAT_SQLITE_PATH')}
        os.environ.pop('CHAT_DATABASE_URL', None)
        os.environ.pop('DATABASE_URL', None)
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['CHAT_SQLITE_PATH'] = str(Path(self.tmp.name) / 'test.sqlite')
        importlib.reload(chat_store)
        with chat_store._LOCK:
            chat_store._ensure_promo_tables()
        self.end = int(datetime(2028,1,1,tzinfo=timezone(timedelta(hours=7))).timestamp())
        chat_store._SQLITE_CONN.execute("INSERT INTO promo_codes(code,reward_gold,reward_diamonds,reward_cards,reward_cosmetics,expires_at,max_uses,uses_count,active) VALUES (?,?,?,?,?,?,?,?,?)", ('BUNNYHUG2027',500,20,'{}','["skin:Turret_2T1:promo_star_bunny"]',self.end,100,0,1))
        chat_store._SQLITE_CONN.commit()
    def tearDown(self):
        chat_store._SQLITE_CONN.close()
        chat_store._SQLITE_CONN = None
        chat_store._MODE = ''
        self.tmp.cleanup()
        for k,v in self.env.items():
            if v is None: os.environ.pop(k,None)
            else: os.environ[k]=v
    def test_rewards_duplicate_and_expiry(self):
        with patch.object(chat_store.time,'time',return_value=self.end-1):
            ok, reason, data = chat_store.redeem_promo_code('first','bunnyhug2027')
            self.assertTrue(ok)
            self.assertEqual((data['reward_gold'],data['reward_diamonds']),(500,20))
            self.assertEqual(data['reward_cosmetics'],['skin:Turret_2T1:promo_star_bunny'])
            self.assertEqual(chat_store.redeem_promo_code('first','BUNNYHUG2027')[1], 'already_redeemed')
        with patch.object(chat_store.time,'time',return_value=self.end):
            self.assertEqual(chat_store.redeem_promo_code('late','BUNNYHUG2027')[1], 'expired')
    def test_limit_is_enforced_under_parallel_requests(self):
        with patch.object(chat_store.time,'time',return_value=self.end-1):
            with ThreadPoolExecutor(max_workers=16) as pool:
                results=list(pool.map(lambda i: chat_store.redeem_promo_code('uid'+str(i),'BUNNYHUG2027'),range(110)))
        self.assertEqual(sum(int(r[0]) for r in results),100)
        self.assertEqual(sum(r[1]=='limit_reached' for r in results),10)
        self.assertEqual(chat_store._SQLITE_CONN.execute('SELECT uses_count FROM promo_codes').fetchone()[0],100)
if __name__ == '__main__': unittest.main()
