import importlib, json, os, sys, tempfile, time, unittest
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
        # Повтор отдаёт тот же чек, но помечен: клиент не должен начислить
        # карты второй раз (иначе стопки карт удваиваются на каждом нажатии).
        self.assertTrue(second[2].get('already_redeemed'))
        self.assertFalse(first[2].get('already_redeemed',False))
        self.assertEqual(first[0],second[0]); self.assertEqual(first[1],second[1])
        self.assertEqual({k:v for k,v in second[2].items() if k!='already_redeemed'},first[2])
        self.assertEqual(server_rewards.snapshot('alice'),{'gold':500,'diamonds':20,'skins':[server_rewards.SKIN]})
        self.assertEqual(server_rewards.redeem('bob','BUNNYHUG2027',self.expires)[1],'expired')
    def _set_cards(self, cards: str):
        chat_store._exec('UPDATE promo_codes SET reward_cards=%s WHERE code=%s',(cards,'BUNNYHUG2027'))
        chat_store._commit()

    def test_cards_granted_and_idempotent(self):
        """Промокод с картами: 20 карт каждой башни и каждого заклинания."""
        cards={f'Turret_{i}T1':20 for i in range(1,21)}
        cards.update({f'spell_{i}':20 for i in range(1,26)})
        self._set_cards(json.dumps(cards))
        ok,reason,receipt=server_rewards.redeem('alice','BUNNYHUG2027')
        self.assertTrue(ok,reason)
        self.assertEqual(len(receipt['cards']),45)
        self.assertEqual(sum(receipt['cards'].values()),900)
        self.assertEqual(receipt['cards']['Turret_20T1'],20)
        self.assertEqual(receipt['cards']['spell_25'],20)
        total=chat_store._exec('SELECT SUM(amount) FROM economy_cards WHERE uid=%s',('alice',),'one')[0]
        self.assertEqual(int(total),900)
        # Повтор не удваивает карты ни в чеке, ни в таблице.
        ok2,_,repeat=server_rewards.redeem('alice','BUNNYHUG2027')
        self.assertTrue(ok2); self.assertTrue(repeat['already_redeemed'])
        total2=chat_store._exec('SELECT SUM(amount) FROM economy_cards WHERE uid=%s',('alice',),'one')[0]
        self.assertEqual(int(total2),900)
        self.assertEqual(sum(repeat['cards'].values()),900)

    def test_cards_validation(self):
        """Мусор в картах не должен попадать ни в чек, ни в базу."""
        for bad in ['{"Turret_99T1":20}', '{"Turret_1T1":-5}', '{"Turret_1T1":100000}',
                    '{"weapon_1":20}', '{"spell_0":20}', '{"spell_26":20}',
                    json.dumps({f'Turret_{i}T1':20 for i in range(1,21)} | {f'extra_{i}':1 for i in range(200)})]:
            self._set_cards(bad)
            ok,reason,_=server_rewards.redeem('bob','BUNNYHUG2027')
            self.assertFalse(ok,'принят мусор: '+bad[:40])
            self.assertIn(reason,('invalid_reward','unsupported_reward'))
            self.assertEqual(int(chat_store._exec('SELECT COUNT(*) FROM economy_cards WHERE uid=%s',('bob',),'one')[0]),0)
            chat_store._exec('DELETE FROM promo_redemptions WHERE uid=%s',('bob',)); chat_store._commit()

    def test_cards_zero_amount_dropped(self):
        """Нулевые количества не создают пустых строк в выдаче."""
        self._set_cards(json.dumps({'Turret_1T1':0,'Turret_2T1':5}))
        ok,_,receipt=server_rewards.redeem('carol','BUNNYHUG2027')
        self.assertTrue(ok)
        self.assertEqual(receipt['cards'],{'Turret_2T1':5})
        self.assertEqual(int(chat_store._exec('SELECT COUNT(*) FROM economy_cards WHERE uid=%s',('carol',),'one')[0]),1)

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
