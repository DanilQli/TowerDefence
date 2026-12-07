import importlib, os, sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Server'))
import chat_store, clan_transactions as ct

WAVES = {1: 5, 2: 6, 3: 6, 5: 8}
BASE = int(time.time()) - 120


class BattleTests(unittest.TestCase):
    def setUp(self):
        self._old = {k: os.environ.get(k) for k in ('CHAT_DATABASE_URL', 'DATABASE_URL', 'CHAT_SQLITE_PATH')}
        for k in ('CHAT_DATABASE_URL', 'DATABASE_URL'):
            os.environ.pop(k, None)
        self._tmp = tempfile.TemporaryDirectory()
        os.environ['CHAT_SQLITE_PATH'] = str(Path(self._tmp.name) / 'b.sqlite')
        importlib.reload(chat_store)
        ct._ensure()
        # The server ships the real wave table; these overrides just make the
        # numbers small. Counts below are what battle_finish validates against.
        for level, count in WAVES.items():
            chat_store._exec('UPDATE economy_waves SET waves=%s WHERE level=%s', (count, level))
        chat_store._commit()
        ct.register('hero')

    def tearDown(self):
        chat_store._SQLITE_CONN.close(); chat_store._SQLITE_CONN = None; chat_store._MODE = ''
        self._tmp.cleanup()
        for k, v in self._old.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v

    def test_finish_pays_first_clear_once(self):
        ct.battle_start('hero', 1, BASE, 'battle_start_op_0001')
        r = ct.battle_finish('hero', 1, 3, 1500, 5, 'battle_finish_op_001', now=BASE + 60)
        self.assertTrue(r['first_clear'])
        self.assertEqual(r['diamonds'], 1)
        self.assertEqual(r['cards'], [6, 2, 0, 0])
        self.assertEqual(r['gold'], r['gold_base'] + r['gold_stars'])
        snap = r['wallet']
        self.assertEqual(snap['gold'], 500 + r['gold'])
        self.assertEqual(snap['diamonds'], 1)
        self.assertEqual(snap['campaign'], {'1': 3})
        self.assertEqual(snap['card_bank'], {'common': 6, 'rare': 2})
        self.assertEqual(ct.battle_finish('hero', 1, 3, 1500, 5, 'battle_finish_op_001', now=BASE + 60), r)
        # A weaker, later clear pays nothing and cannot lower the recorded stars.
        # A new attempt overwrites the previous one (upsert), like battle_start does.
        chat_store._exec("INSERT INTO economy_battles(uid,level,started_at) VALUES ('hero',1,%s) ON CONFLICT(uid,level) DO UPDATE SET started_at=excluded.started_at", (BASE + 10,))
        chat_store._commit()
        second = ct.battle_finish('hero', 1, 2, 300, 5, 'battle_finish_op_002', now=BASE + 120)
        self.assertFalse(second['first_clear'])
        self.assertEqual((second['gold'], second['diamonds']), (0, 0))
        self.assertEqual(second['wallet']['gold'], snap['gold'])
        self.assertEqual(ct.snapshot('hero')['campaign'], {'1': 3})

    def test_rejects_forged_results(self):
        with self.assertRaisesRegex(ct.EconomyError, 'battle_not_started'):
            ct.battle_finish('hero', 1, 3, 900, 5, 'battle_nostart_op_01', now=BASE + 100)
        ct.battle_start('hero', 1, BASE, 'battle_start_op_0002')
        with self.assertRaisesRegex(ct.EconomyError, 'battle_too_short'):
            ct.battle_finish('hero', 1, 3, 900, 5, 'battle_toofast_op_1', now=BASE + 5)
        with self.assertRaisesRegex(ct.EconomyError, 'implausible_waves'):
            ct.battle_finish('hero', 1, 3, 900, 6, 'battle_toomany_op_1', now=BASE + 100)
        with self.assertRaisesRegex(ct.EconomyError, 'implausible_result'):
            ct.battle_finish('hero', 1, 3, 900, 2, 'battle_halfmap_op_01', now=BASE + 100)
        with self.assertRaisesRegex(ct.EconomyError, 'implausible_score'):
            ct.battle_finish('hero', 1, 3, 50, 5, 'battle_lowscore_op1', now=BASE + 100)
        with self.assertRaisesRegex(ct.EconomyError, 'battle_not_started'):
            ct.battle_finish('hero', 2, 3, 900, 6, 'battle_missing_op_1', now=BASE + 100)
        self.assertFalse(ct.battle_finish('hero', 1, 0, 900, 5, 'battle_loss_op_00001', now=BASE + 100)['first_clear'])
        self.assertEqual(ct.snapshot('hero')['campaign'], {})

    def test_start_validates_clock_and_level(self):
        now = int(time.time())
        with self.assertRaisesRegex(ct.EconomyError, 'invalid_level'):
            ct.battle_start('hero', 51, now, 'battle_badlevel_op1')
        with self.assertRaisesRegex(ct.EconomyError, 'invalid_start_time'):
            ct.battle_start('hero', 1, now - 3600, 'battle_oldstart_op1')
        # Restarting a level resets its timer; the last attempt is the valid one.
        ct.battle_start('hero', 1, now - 60, 'battle_start_op_0003')
        self.assertFalse(ct.battle_finish('hero', 1, 3, 400, 5, 'battle_finish_op_003', now=now)['first_clear'] is False)
        ct.battle_start('hero', 2, now - 60, 'battle_start_op_0004')
        result = ct.battle_finish('hero', 2, 1, 400, 6, 'battle_finish_op_004', now=now)
        self.assertTrue(result['first_clear'])
        self.assertEqual(result['wallet']['campaign'], {'1': 3, '2': 1})

    def test_expired_battle_is_rejected(self):
        now = int(time.time())
        ct.battle_start('hero', 3, now - 120, 'battle_start_op_0005')
        with self.assertRaisesRegex(ct.EconomyError, 'battle_expired'):
            ct.battle_finish('hero', 3, 3, 900, 6, 'battle_finish_op_005', now=now + 8000)
        self.assertFalse(ct.snapshot('hero')['campaign'])

    def test_battle_is_per_account(self):
        ct.battle_start('hero', 1, BASE, 'battle_start_op_0001')
        with self.assertRaisesRegex(ct.EconomyError, 'battle_not_started'):
            ct.battle_finish('other', 1, 3, 900, 5, 'battle_other_op_001', now=BASE + 100)


if __name__ == '__main__':
    unittest.main()
