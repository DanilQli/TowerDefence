"""Run with: python -m unittest discover -s Tests/server -p test_clan_store.py"""
import importlib
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Server'))

class ClanStoreTests(unittest.TestCase):
    def setUp(self):
        self.old_env = {k: os.environ.get(k) for k in ('CHAT_DATABASE_URL', 'DATABASE_URL', 'CHAT_SQLITE_PATH')}
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['CHAT_SQLITE_PATH'] = str(Path(self.tmp.name) / 'clans.sqlite')
        os.environ.pop('DATABASE_URL', None)
        os.environ.pop('CHAT_DATABASE_URL', None)
        import chat_store
        self.c = importlib.reload(chat_store)
        self.assertTrue(self.c.clan_create('owner', 'Owner', 'Test Clan')[0])
        self.cid = self.c.clan_search('test')[0]['id']
        self.assertTrue(self.c.clan_join('member', 'Member', self.cid)[0])
        self.assertTrue(self.c.clan_join('other', 'Other', self.cid)[0])

    def tearDown(self):
        if self.c._SQLITE_CONN:
            self.c._SQLITE_CONN.close()
        self.tmp.cleanup()
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_search_chat_and_access(self):
        self.assertEqual(self.c.clan_search('does not exist'), [])
        self.assertFalse(self.c.clan_chat_send('outsider', 'O', 'hello')[0])
        self.assertTrue(self.c.clan_chat_send('member', 'M', 'hello')[0])
        chat = [m for m in self.c.clan_my('owner')['messages'] if m['kind'] == 'chat']
        self.assertEqual(chat[0]['text'], 'hello')
        events = [m['event'] for m in self.c.clan_my('owner')['messages'] if m['kind'] == 'system']
        self.assertIn('create', events)
        self.assertIn('join', events)
        self.assertFalse(self.c.clan_promote('member', 'other')[0])
        # Лестница: участник → ветеран → офицер. Право исключать появляется
        # только на офицере, поэтому повышаем дважды.
        self.assertTrue(self.c.clan_promote('owner', 'member')[0])
        self.assertTrue(self.c.clan_promote('owner', 'member')[0])
        self.assertFalse(self.c.clan_kick('member', 'owner')[0])
        self.assertTrue(self.c.clan_kick('member', 'other')[0])

    def test_requests_cooldown_and_no_fake_transfer(self):
        self.assertFalse(self.c.clan_cards_request('outsider', 'X', 'Turret_1T1', 'common')[0])
        self.assertTrue(self.c.clan_cards_request('member', 'M', 'Turret_1T1', 'common')[0])
        self.assertEqual(self.c.clan_cards_request('member', 'M', 'Turret_2T1', 'rare')[1], 'cooldown')
        rid = self.c.clan_my('member')['requests'][0]['id']
        self.assertEqual(self.c.clan_cards_donate('other', rid)[1], 'card_transfer_unavailable')
        self.assertEqual(self.c.clan_my('member')['requests'][0]['got'], 0)

    def test_leader_transfer_rolls_back_on_failure(self):
        self.assertTrue(self.c.clan_promote('owner', 'member')[0])
        self.assertTrue(self.c.clan_promote('owner', 'member')[0])
        original = self.c._exec
        def failing(sql, params=(), fetch='none'):
            if sql.startswith('UPDATE clans SET owner_uid'):
                raise RuntimeError('simulated failure after role update')
            return original(sql, params, fetch)
        with patch.object(self.c, '_exec', side_effect=failing):
            with self.assertRaises(RuntimeError):
                self.c.clan_leave('owner')
        self.assertEqual(self.c.clan_my('owner')['clan']['my_role'], 'owner')
        self.assertEqual(self.c.clan_my('member')['clan']['my_role'], 'officer')
        self.assertEqual(self.c.clan_my('member')['clan']['owner_uid'], 'owner')

    def test_owner_succession_and_delete_empty_clan(self):
        self.assertTrue(self.c.clan_promote('owner', 'member')[0])
        self.assertTrue(self.c.clan_promote('owner', 'member')[0])
        self.assertTrue(self.c.clan_leave('owner')[0])
        self.assertEqual(self.c.clan_my('member')['clan']['my_role'], 'owner')
        self.assertTrue(self.c.clan_kick('member', 'other')[0])
        self.assertTrue(self.c.clan_leave('member')[0])
        self.assertEqual(self.c.clan_search('test'), [])

if __name__ == '__main__':
    unittest.main()
