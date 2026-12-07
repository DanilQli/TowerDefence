import os
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Server'))
from clan_economy import ClanEconomy, EconomyError
import chat_store

class EconomyTests(unittest.TestCase):
    def setUp(self):
        self.old_env = {k: os.environ.get(k) for k in ('CHAT_DATABASE_URL', 'DATABASE_URL', 'CHAT_SQLITE_PATH')}
        os.environ.pop('CHAT_DATABASE_URL', None)
        os.environ.pop('DATABASE_URL', None)
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, 'db.sqlite')
        os.environ['CHAT_SQLITE_PATH'] = self.path
        chat_store._MODE = ''
        chat_store._SQLITE_CONN = None
        with chat_store._LOCK:
            chat_store._ensure_clan_tables()
        self.e = ClanEconomy(self.path)
        self.e.provision_trusted('owner', 150, True, {'Turret_1T1': 0})
        self.e.provision_trusted('member', 0, True, {'Turret_1T1': 3})
        self.e.provision_trusted('outsider', 1000, True, {'Turret_1T1': 10})

    def tearDown(self):
        if chat_store._SQLITE_CONN:
            chat_store._SQLITE_CONN.close()
        chat_store._MODE = ''
        chat_store._SQLITE_CONN = None
        self.temp.cleanup()
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def make_clan(self):
        result = self.e.create_clan('owner', 'Boss', 'Team One', 'operation-create-001')
        self.assertTrue(chat_store.clan_join('member', 'Member', result['clan_id'])[0])
        self.assertTrue(chat_store.clan_cards_request('owner', 'Boss', 'Turret_1T1', 'common')[0])
        req = chat_store.clan_my('owner')['requests'][0]['id']
        return result, req

    def balance(self, uid, card):
        with sqlite3.connect(self.path) as c:
            row = c.execute('SELECT amount FROM economy_cards WHERE uid=? AND card_id=?', (uid,card)).fetchone()
            return row[0] if row else 0

    def test_new_account_is_empty_and_never_overwrites_existing_state(self):
        initial = self.e.register_new_account('fresh')
        self.assertEqual(initial, {'diamonds': 0, 'campaign5': False, 'cards': {}})
        reward = self.e.apply_verified_reward('fresh', 'verified-event-00001', 30, {'Turret_1T1': 4}, True)
        self.assertEqual(self.e.apply_verified_reward('fresh', 'verified-event-00001', 30, {'Turret_1T1': 4}, True), reward)
        self.assertEqual(self.e.register_new_account('fresh'), reward)
        with self.assertRaisesRegex(EconomyError, 'operation_conflict'):
            self.e.apply_verified_reward('fresh', 'verified-event-00001', 40)
        self.assertEqual(self.e.snapshot('fresh'), reward)

    def test_invalid_reward_cannot_change_state(self):
        initial = self.e.register_new_account('fresh')
        for kwargs in ({'diamonds': -1}, {'diamonds': True}, {'cards': {'bad': 1}}, {'cards': {'Turret_1T1': -1}}):
            with self.assertRaisesRegex(EconomyError, 'invalid_reward'):
                self.e.apply_verified_reward('fresh', 'invalid-reward-event-1', **kwargs)
        self.assertEqual(self.e.snapshot('fresh'), initial)

    def test_create_atomic_and_idempotent(self):
        result = self.e.create_clan('owner', 'Boss', 'Team One', 'operation-create-001')
        self.assertEqual(result['diamonds'], 50)
        self.assertEqual(self.e.create_clan('owner', 'Boss', 'Team One', 'operation-create-001'), result)
        with self.assertRaisesRegex(EconomyError, 'operation_conflict'):
            self.e.create_clan('owner', 'Boss', 'Different', 'operation-create-001')
        with sqlite3.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT diamonds FROM economy_accounts WHERE uid=?', ('owner',)).fetchone()[0], 50)
            self.assertEqual(c.execute('SELECT count(*) FROM clans').fetchone()[0], 1)

    def test_create_denied_if_not_provisioned_or_ineligible(self):
        self.e.provision_trusted('low', 99, True, {})
        self.e.provision_trusted('early', 1000, False, {})
        for uid, reason in [('low', 'insufficient_diamonds'), ('early', 'campaign_required'), ('unknown', 'account_not_migrated')]:
            with self.assertRaisesRegex(EconomyError, reason):
                self.e.create_clan(uid, 'P', 'Valid Name', 'creation-operation-01')
        with sqlite3.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM clans').fetchone()[0], 0)

    def test_transfer_atomic_idempotent_and_cross_clan_denied(self):
        _, req = self.make_clan()
        with self.assertRaisesRegex(EconomyError, 'not_found'):
            self.e.donate('outsider', req, 'outside-operation-0001')
        result = self.e.donate('member', req, 'donation-operation-001')
        self.assertEqual(self.e.donate('member', req, 'donation-operation-001'), result)
        self.assertEqual(self.balance('member','Turret_1T1'), 2)
        self.assertEqual(self.balance('owner','Turret_1T1'), 1)
        self.assertEqual(chat_store.clan_my('owner')['requests'][0]['got'], 1)

    def test_concurrent_retries_single_effect(self):
        _, req = self.make_clan()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.e.donate('member', req, 'concurrent-operation-01'), range(8)))
        self.assertTrue(all(r == results[0] for r in results))
        self.assertEqual(self.balance('member','Turret_1T1'), 2)
        self.assertEqual(self.balance('owner','Turret_1T1'), 1)

    def test_failed_update_rolls_back(self):
        _, req = self.make_clan()
        with sqlite3.connect(self.path) as c:
            c.execute("CREATE TRIGGER fail_transfer BEFORE UPDATE ON clan_card_requests BEGIN SELECT RAISE(ABORT, 'injected_failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.e.donate('member', req, 'failed-operation-0001')
        self.assertEqual(self.balance('member','Turret_1T1'), 3)
        self.assertEqual(self.balance('owner','Turret_1T1'), 0)
        self.assertEqual(chat_store.clan_my('owner')['requests'][0]['got'], 0)

if __name__ == '__main__':
    unittest.main()
