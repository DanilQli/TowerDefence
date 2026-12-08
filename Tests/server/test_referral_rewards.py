import importlib, os, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Server'))
import chat_store as db, clan_transactions as econ


class ReferralRewardTests(unittest.TestCase):
    """Награды за задания друга платит сервер, ровно один раз на веху."""

    def setUp(self):
        self.old = {k: os.environ.get(k) for k in ('CHAT_DATABASE_URL', 'DATABASE_URL', 'CHAT_SQLITE_PATH')}
        for k in ('CHAT_DATABASE_URL', 'DATABASE_URL'):
            os.environ.pop(k, None)
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['CHAT_SQLITE_PATH'] = str(Path(self.tmp.name) / 'db.sqlite')
        importlib.reload(db)
        # Приглашающий зарегистрирован в экономике и имеет друга с выполненными вехами.
        econ.register('inviter')
        self.assertTrue(db.referral_bind('friend', 'inviter', 'Friend')[0])
        
    def tearDown(self):
        db._SQLITE_CONN.close()
        db._SQLITE_CONN = None
        db._MODE = ''
        self.tmp.cleanup()
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _progress(self, **kw):
        db.referral_sync(
            'friend', 'Friend',
            int(kw.get('campaign_3stars', 0)),
            int(kw.get('glory_level', 1)),
            int(kw.get('pvp_wins', 0)),
        )

    def _wallet(self):
        return econ.snapshot('inviter')

    def test_gold_milestone_paid_by_server_once(self):
        self._progress(pvp_wins=5)
        before = self._wallet()['gold']
        ok, reason = db.referral_claim('inviter', 'friend', 'm4')
        self.assertTrue(ok, reason)
        self.assertEqual(self._wallet()['gold'], before + 1000)
        # Повторный запрос не платит второй раз.
        ok, _ = db.referral_claim('inviter', 'friend', 'm4')
        self.assertFalse(ok)
        self.assertEqual(self._wallet()['gold'], before + 1000)

    def test_diamond_milestones(self):
        self._progress(glory_level=10)
        before = self._wallet()['diamonds']
        expected = before
        for mid, amount in (('m2', 0), ('m3', 5), ('m5', 10)):
            ok, reason = db.referral_claim('inviter', 'friend', mid)
            self.assertTrue(ok, reason)
            expected += amount
            self.assertEqual(self._wallet()['diamonds'], expected, mid)

    def test_card_milestones_go_to_card_bank(self):
        self._progress(glory_level=10)
        ok, reason = db.referral_claim('inviter', 'friend', 'm2')
        self.assertTrue(ok, reason)
        bank = self._wallet()['card_bank']
        self.assertEqual(int(bank.get('common', 0)), 10)

    def test_main_reward_legendary_cards(self):
        ok, _ = db.referral_claim('inviter', '__MAIN__', 'main_10')
        self.assertFalse(ok)  # ещё нет 10 друзей с 5 уровнем славы
        self.assertEqual(int(self._wallet()['card_bank'].get('legendary', 0) or 0), 0)

    def test_unready_milestone_pays_nothing(self):
        self._progress(pvp_wins=0)
        before = self._wallet()['gold']
        ok, reason = db.referral_claim('inviter', 'friend', 'm4')
        self.assertFalse(ok)
        self.assertEqual(reason, 'not_ready')
        self.assertEqual(self._wallet()['gold'], before)

    def test_bind_pays_starter_bonus_once(self):
        econ.register('newbie')
        before = econ.snapshot('newbie')
        self.assertTrue(db.referral_bind('newbie', 'inviter', 'Newbie')[0])
        after = econ.snapshot('newbie')
        self.assertEqual(after['gold'], before['gold'] + 500)
        self.assertEqual(after['diamonds'], before['diamonds'] + 10)
        self.assertEqual(int(after['card_bank'].get('common', 0)), 5)
        self.assertEqual(int(after['card_bank'].get('rare', 0)), 1)
        # Повторная привязка отклоняется и второй раз не платит.
        ok, reason = db.referral_bind('newbie', 'inviter', 'Newbie')
        self.assertFalse(ok)
        self.assertEqual(reason, 'already_bound')
        self.assertEqual(econ.snapshot('newbie')['gold'], after['gold'])

    def test_reward_table_matches_client_text(self):
        self.assertEqual(db.referral_reward('m1'), {'gold': 0, 'diamonds': 5, 'cards': 0})
        self.assertEqual(db.referral_reward('m2'), {'gold': 0, 'diamonds': 0, 'cards': 10})
        self.assertEqual(db.referral_reward('m3'), {'gold': 0, 'diamonds': 5, 'cards': 0})
        self.assertEqual(db.referral_reward('m4'), {'gold': 1000, 'diamonds': 0, 'cards': 0})
        self.assertEqual(db.referral_reward('m5'), {'gold': 0, 'diamonds': 10, 'cards': 0})
        self.assertEqual(db.referral_reward('main_10'), {'gold': 0, 'diamonds': 0, 'cards': 10})


if __name__ == '__main__':
    unittest.main()
