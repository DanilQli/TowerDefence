"""Типы кланов, заявки и приглашения.

Run with: python -m unittest discover -s Tests/server -p test_clan_features.py
"""
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Server'))


class ClanFeatureTests(unittest.TestCase):
    def setUp(self):
        self.old_env = {k: os.environ.get(k) for k in ('CHAT_DATABASE_URL', 'DATABASE_URL', 'CHAT_SQLITE_PATH')}
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['CHAT_SQLITE_PATH'] = str(Path(self.tmp.name) / 'clans.sqlite')
        os.environ.pop('DATABASE_URL', None)
        os.environ.pop('CHAT_DATABASE_URL', None)
        import chat_store
        self.c = importlib.reload(chat_store)

    def tearDown(self):
        if self.c._SQLITE_CONN:
            self.c._SQLITE_CONN.close()
        self.tmp.cleanup()
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _clan_id(self, name):
        return int([c for c in self.c.clan_search(name) if c['name'] == name][0]['id'])

    def test_create_keeps_full_profile(self):
        ok, reason = self.c.clan_create(
            'owner', 'Owner', 'Night Watch', 'Играем вечерами', 'wolf', 'closed', 1200, 'ru'
        )
        self.assertTrue(ok, reason)
        clan = self.c.clan_my('owner')['clan']
        self.assertEqual(clan['description'], 'Играем вечерами')
        self.assertEqual(clan['emblem'], 'wolf')
        self.assertEqual(clan['type'], 'closed')
        self.assertEqual(clan['required_trophies'], 1200)
        self.assertEqual(clan['region'], 'ru')
        self.assertEqual(clan['members_count'], 1)
        self.assertEqual(clan['max_members'], 50)
        self.assertEqual(clan['my_role'], 'owner')
        found = [c for c in self.c.clan_search('night', 'closed', 'ru') if c['name'] == 'Night Watch']
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['type'], 'closed')
        self.assertEqual(self.c.clan_search('night', 'open'), [])
        self.assertEqual(self.c.clan_search('night', '', 'eu'), [])

    def test_invalid_profile_values_are_normalised(self):
        self.assertTrue(self.c.clan_create('owner', 'Owner', 'Odd Clan', 'x' * 900, 'not-an-emblem', 'hack', -5, 'mars')[0])
        clan = self.c.clan_my('owner')['clan']
        self.assertEqual(len(clan['description']), self.c.CLAN_DESC_MAX)
        self.assertEqual(clan['emblem'], 'shield')
        self.assertEqual(clan['type'], 'open')
        self.assertEqual(clan['required_trophies'], 0)
        self.assertEqual(clan['region'], 'intl')

    def test_closed_clan_needs_leader_approval(self):
        self.assertTrue(self.c.clan_create('owner', 'Owner', 'Closed Clan', '', 'shield', 'closed')[0])
        cid = self._clan_id('Closed Clan')
        ok, reason = self.c.clan_join('guest', 'Guest', cid)
        self.assertFalse(ok)
        self.assertEqual(reason, 'request_sent')
        self.assertEqual(self.c.clan_my('guest')['clan'], None)
        pending = self.c.clan_my('owner')['join_requests']
        self.assertEqual([r['uid'] for r in pending], ['guest'])
        self.assertTrue(self.c.clan_request_resolve('owner', 'guest', True)[0])
        self.assertEqual(self.c.clan_my('guest')['clan']['name'], 'Closed Clan')
        self.assertEqual(self.c.clan_my('owner')['join_requests'], [])

    def test_member_cannot_approve_requests(self):
        self.c.clan_create('owner', 'Owner', 'Closed Clan', '', 'shield', 'closed')
        cid = self._clan_id('Closed Clan')
        self.c.clan_join('member', 'Member', cid)
        self.c.clan_join('guest', 'Guest', cid)
        self.assertEqual(self.c.clan_request_resolve('member', 'guest', True)[1], 'forbidden')
        self.assertEqual(self.c.clan_request_resolve('owner', 'guest', False)[1], 'declined')
        self.assertFalse(self.c._exec(
            'SELECT 1 FROM clan_requests WHERE clan_id = %s AND uid = %s', (cid, 'guest'), 'one'
        ))

    def test_invite_only_clan_requires_invite(self):
        self.c.clan_create('owner', 'Owner', 'Invite Clan', '', 'gem', 'invite')
        cid = self._clan_id('Invite Clan')
        self.assertEqual(self.c.clan_join('guest', 'Guest', cid), (False, 'invite_required'))
        self.assertEqual(self.c.clan_invite('guest', 'friend', 'Friend')[1], 'forbidden')
        self.assertTrue(self.c.clan_invite('owner', 'guest', 'Guest')[0])
        invites = self.c.clan_invites_for('guest')
        self.assertEqual(len(invites), 1)
        self.assertEqual(invites[0]['name'], 'Invite Clan')
        self.assertEqual(self.c.clan_my('guest')['invites'][0]['clan_id'], cid)
        self.assertTrue(self.c.clan_invite_resolve('guest', cid, True)[0])
        self.assertEqual(self.c.clan_my('guest')['clan']['name'], 'Invite Clan')
        self.assertEqual(self.c.clan_invites_for('guest'), [])

    def test_invite_declined_and_invite_after_request_autoconfirms(self):
        self.c.clan_create('owner', 'Owner', 'Mixed Clan', '', 'dragon', 'closed')
        cid = self._clan_id('Mixed Clan')
        self.c.clan_invite('owner', 'guest', 'Guest')
        self.assertEqual(self.c.clan_invite_resolve('guest', cid, False)[1], 'declined')
        self.assertEqual(self.c.clan_invites_for('guest'), [])
        self.assertEqual(self.c.clan_join('guest', 'Guest', cid)[1], 'request_sent')
        # Приглашение игроку, который уже подал заявку, сразу принимает его.
        self.assertTrue(self.c.clan_invite('owner', 'guest', 'Guest')[0])
        self.assertEqual(self.c.clan_my('guest')['clan']['name'], 'Mixed Clan')

    def test_officer_can_invite_but_not_edit(self):
        self.c.clan_create('owner', 'Owner', 'Edit Clan')
        cid = self._clan_id('Edit Clan')
        self.c.clan_join('officer', 'Officer', cid)
        self.assertTrue(self.c.clan_promote('owner', 'officer')[0])
        self.assertTrue(self.c.clan_invite('officer', 'guest', 'Guest')[0])
        self.assertEqual(self.c.clan_update('officer', {'description': 'nope'})[1], 'forbidden')
        self.assertTrue(self.c.clan_update('owner', {'description': 'Наш клан', 'required_trophies': 500, 'type': 'invite'})[0])
        clan = self.c.clan_my('owner')['clan']
        self.assertEqual(clan['description'], 'Наш клан')
        self.assertEqual(clan['required_trophies'], 500)
        self.assertEqual(clan['type'], 'invite')
        self.assertEqual(self.c.clan_update('owner', {})[1], 'nothing_to_update')

    def test_name_taken_on_rename(self):
        self.c.clan_create('owner', 'Owner', 'First Clan')
        self.c.clan_create('owner2', 'Other', 'Second Clan')
        self.assertEqual(self.c.clan_update('owner', {'name': 'second clan'})[1], 'name_taken')
        self.assertTrue(self.c.clan_update('owner', {'name': 'New Name'})[0])
        self.assertEqual(self.c.clan_my('owner')['clan']['name'], 'New Name')

    def test_transfer_and_demote(self):
        self.c.clan_create('owner', 'Owner', 'Throne Clan')
        cid = self._clan_id('Throne Clan')
        self.c.clan_join('officer', 'Officer', cid)
        self.c.clan_promote('owner', 'officer')
        self.assertEqual(self.c.clan_demote('officer', 'owner')[1], 'forbidden')
        self.assertTrue(self.c.clan_demote('owner', 'officer')[0])
        self.assertEqual(self.c.clan_my('officer')['clan']['my_role'], 'member')
        self.assertTrue(self.c.clan_transfer('owner', 'officer')[0])
        self.assertEqual(self.c.clan_my('owner')['clan']['my_role'], 'officer')
        self.assertEqual(self.c.clan_my('officer')['clan']['my_role'], 'owner')
        self.assertEqual(self.c.clan_my('officer')['clan']['owner_uid'], 'officer')

    def test_trophies_required_blocks_join(self):
        self.c.clan_create('owner', 'Owner', 'Elite Clan', '', 'crown', 'open', 500)
        cid = self._clan_id('Elite Clan')
        self.assertEqual(self.c.clan_join('guest', 'Guest', cid)[1], 'trophies_required')
        # Приглашение обходит порог — так работает и в игре.
        self.assertTrue(self.c.clan_invite('owner', 'guest', 'Guest')[0])
        self.assertTrue(self.c.clan_join('guest', 'Guest', cid)[0])

    def test_full_clan_rejects_join_and_invite(self):
        old_limit = self.c.CLAN_MAX_MEMBERS
        self.c.CLAN_MAX_MEMBERS = 2
        try:
            self.c.clan_create('owner', 'Owner', 'Tiny Clan')
            cid = self._clan_id('Tiny Clan')
            self.c.clan_join('member', 'Member', cid)
            self.assertEqual(self.c.clan_join('guest', 'Guest', cid)[1], 'clan_full')
            self.assertEqual(self.c.clan_invite('owner', 'guest', 'Guest')[1], 'clan_full')
        finally:
            self.c.CLAN_MAX_MEMBERS = old_limit

    def test_last_owner_leaves_before_clan_is_deleted(self):
        """На PostgreSQL clan_members.clan_id → clans.id без CASCADE, поэтому
        строку участника надо снимать раньше удаления клана."""
        self.c.clan_create('owner', 'Owner', 'Solo Clan')
        cid = self._clan_id('Solo Clan')
        seen = []
        original = self.c._exec
        def spy(sql, params=(), fetch='none'):
            seen.append(sql)
            return original(sql, params, fetch)
        self.c._exec = spy
        try:
            self.assertTrue(self.c.clan_leave('owner')[0])
        finally:
            self.c._exec = original
        member_delete = next(i for i, sql in enumerate(seen) if sql.startswith('DELETE FROM clan_members'))
        clan_delete = next(i for i, sql in enumerate(seen) if sql.startswith('DELETE FROM clans'))
        self.assertLess(member_delete, clan_delete)
        self.assertEqual(self.c.clan_search('Solo'), [])

    def test_chat_since_and_leave_cleans_invites(self):
        self.c.clan_create('owner', 'Owner', 'Chat Clan')
        cid = self._clan_id('Chat Clan')
        self.c.clan_join('member', 'Member', cid)
        self.assertTrue(self.c.clan_chat_send('owner', 'Owner', 'привет')[0])
        self.assertTrue(self.c.clan_chat_send('member', 'Member', 'ответ')[0])
        first = self.c.clan_chat_since('owner', 0)
        chat = [m for m in first['messages'] if m['kind'] == 'chat']
        self.assertEqual([m['text'] for m in chat], ['привет', 'ответ'])
        last_id = first['messages'][-1]['id']
        self.assertEqual(self.c.clan_chat_since('owner', last_id)['messages'], [])
        self.c.clan_invite('owner', 'guest', 'Guest')
        self.assertEqual(len(self.c.clan_invites_for('guest')), 1)
        self.c.clan_leave('guest')  # игрок не в клане, но приглашение снимается
        self.assertEqual(self.c.clan_invites_for('guest'), [])

    def test_role_ladder_and_limits(self):
        self.c.clan_create('owner', 'Owner', 'Ladder Clan')
        cid = self._clan_id('Ladder Clan')
        self.c.clan_join('p', 'P', cid)
        self.assertEqual(self.c.clan_my('p')['clan']['my_role'], 'member')
        self.assertTrue(self.c.clan_promote('owner', 'p')[0])
        self.assertEqual(self.c.clan_my('p')['clan']['my_role'], 'veteran')
        self.assertTrue(self.c.clan_promote('owner', 'p')[0])
        self.assertEqual(self.c.clan_my('p')['clan']['my_role'], 'officer')
        self.assertTrue(self.c.clan_promote('owner', 'p')[0])
        self.assertEqual(self.c.clan_my('p')['clan']['my_role'], 'co_leader')
        # Выше соруководителя повышения нет — только передача лидерства.
        self.assertEqual(self.c.clan_promote('owner', 'p')[1], 'max_rank')
        self.assertTrue(self.c.clan_demote('owner', 'p')[0])
        self.assertEqual(self.c.clan_my('p')['clan']['my_role'], 'officer')

    def test_veteran_invites_but_cannot_moderate(self):
        self.c.clan_create('owner', 'Owner', 'Vet Clan', '', 'star', 'open')
        cid = self._clan_id('Vet Clan')
        self.c.clan_join('vet', 'Vet', cid)
        self.c.clan_promote('owner', 'vet')
        self.assertEqual(self.c.clan_my('vet')['clan']['my_role'], 'veteran')
        self.assertTrue(self.c.clan_invite('vet', 'friend', 'Friend')[0])
        self.assertEqual(self.c.clan_invite_resolve('friend', cid, False)[1], 'declined')
        self.c.clan_join('guest', 'Guest', cid)  # открытый клан — сразу вступил
        self.assertEqual(self.c.clan_kick('vet', 'guest')[1], 'forbidden')
        self.assertEqual(self.c.clan_promote('vet', 'guest')[1], 'forbidden')

    def test_officer_moderates_only_below_itself(self):
        self.c.clan_create('owner', 'Owner', 'Officer Clan', '', 'flame', 'closed')
        cid = self._clan_id('Officer Clan')
        for uid in ('officer', 'peer', 'rookie'):
            self.c.clan_join(uid, uid.title(), cid)
            self.c.clan_request_resolve('owner', uid, True)
        self.c.clan_promote('owner', 'officer')
        self.c.clan_promote('owner', 'officer')
        self.assertEqual(self.c.clan_my('officer')['clan']['my_role'], 'officer')
        self.assertTrue(self.c.clan_promote('officer', 'rookie')[0])
        self.assertEqual(self.c.clan_my('rookie')['clan']['my_role'], 'veteran')
        self.assertTrue(self.c.clan_kick('officer', 'rookie')[0])
        # Равный по рангу офицер не трогает другого офицера.
        self.c.clan_promote('owner', 'peer')
        self.c.clan_promote('owner', 'peer')
        self.assertEqual(self.c.clan_kick('officer', 'peer')[1], 'forbidden')
        self.assertEqual(self.c.clan_demote('officer', 'peer')[1], 'forbidden')
        self.assertEqual(self.c.clan_update('officer', {'description': 'нет'})[1], 'forbidden')
        self.assertTrue(self.c.clan_leave('officer')[0])

    def test_co_leader_edits_clan_but_cannot_rename_or_transfer(self):
        self.c.clan_create('owner', 'Owner', 'Council Clan', '', 'gem', 'open')
        cid = self._clan_id('Council Clan')
        self.c.clan_join('co', 'Co', cid)
        for _ in range(3):
            self.assertTrue(self.c.clan_promote('owner', 'co')[0])
        self.assertEqual(self.c.clan_my('co')['clan']['my_role'], 'co_leader')
        self.assertTrue(self.c.clan_update('co', {'description': 'Совет клана', 'type': 'invite', 'required_trophies': 250})[0])
        self.assertEqual(self.c.clan_update('co', {'name': 'Новое имя'})[1], 'forbidden')
        self.assertEqual(self.c.clan_transfer('co', 'owner')[1], 'forbidden')
        self.assertTrue(self.c.clan_invite('co', 'someone', 'Someone')[0])
        # Лидер понижает соруководителя, но не исключает лидерство.
        self.assertTrue(self.c.clan_demote('owner', 'co')[0])
        self.assertEqual(self.c.clan_my('co')['clan']['my_role'], 'officer')
        self.assertTrue(self.c.clan_kick('owner', 'co')[0])

    def test_invite_code_join_and_regenerate(self):
        self.c.clan_create('owner', 'Owner', 'Code Clan', '', 'star', 'invite')
        info = self.c.clan_invite_code('owner')
        self.assertTrue(info['ok'])
        self.assertRegex(info['code'], r'^#[A-Z2-9]{7}$')
        self.assertTrue(info['can_regenerate'])
        code = info['code']
        # Код работает как приглашение: тип «по приглашению» не мешает.
        self.assertEqual(self.c.clan_join_by_code('guest', 'Guest', code.lower())[0], True)
        self.assertEqual(self.c.clan_my('guest')['clan']['my_role'], 'member')
        # Перевыпуск — только лидер, старый код перестаёт работать.
        self.assertEqual(self.c.clan_regenerate_code('guest')[1], 'forbidden')
        ok, reason, new_code = self.c.clan_regenerate_code('owner')
        self.assertTrue(ok)
        self.assertNotEqual(new_code, code)
        self.assertEqual(self.c.clan_join_by_code('late', 'Late', code)[1], 'bad_code')
        self.assertTrue(self.c.clan_join_by_code('late', 'Late', new_code)[0])
        self.assertEqual(self.c.clan_join_by_code('late2', 'Late2', '#ZZZZZZZ')[1], 'bad_code')
        self.assertIsNone(self.c.clan_find_by_code(''))

    def test_open_clan_invite_allowed_for_member(self):
        self.c.clan_create('owner', 'Owner', 'Open Invite', '', 'leaf', 'open')
        cid = self._clan_id('Open Invite')
        self.c.clan_join('newbie', 'Newbie', cid)
        self.assertTrue(self.c.clan_my('newbie')['clan']['can']['invite'])
        self.assertTrue(self.c.clan_invite('newbie', 'friend', 'Friend')[0])
        # В закрытом клане участник приглашать не может.
        self.c.clan_create('owner2', 'Owner2', 'Closed Invite', '', 'skull', 'closed')
        cid2 = self._clan_id('Closed Invite')
        self.c.clan_join('worker', 'Worker', cid2)
        self.c.clan_request_resolve('owner2', 'worker', True)
        self.assertFalse(self.c.clan_my('worker')['clan']['can']['invite'])
        self.assertEqual(self.c.clan_invite('worker', 'friend', 'Friend')[1], 'forbidden')
        self.assertTrue(self.c.clan_promote('owner2', 'worker')[0])
        self.assertTrue(self.c.clan_my('worker')['clan']['can']['invite'])
        self.assertTrue(self.c.clan_invite('worker', 'friend', 'Friend')[0])

    def test_system_events_in_clan_chat(self):
        self.c.clan_create('owner', 'Owner', 'Events Clan', '', 'gem', 'open')
        cid = self._clan_id('Events Clan')
        self.c.clan_join('bob', 'Bob', cid)
        self.c.clan_promote('owner', 'bob')
        self.c.clan_demote('owner', 'bob')
        self.c.clan_kick('owner', 'bob')
        events = [m for m in self.c.clan_my('owner')['messages'] if m['kind'] == 'system']
        kinds = [m['event'] for m in events]
        for expected in ('create', 'join', 'promote', 'demote', 'kick'):
            self.assertIn(expected, kinds)
        joined = [m for m in events if m['event'] == 'join'][0]
        self.assertEqual(joined['from_uid'], 'bob')
        self.assertIn('Bob', joined['text'])
        promoted = [m for m in events if m['event'] == 'promote'][0]
        self.assertEqual(promoted['role'], 'veteran')
        # Системные плашки не считаются сообщениями чата при инкрементальной загрузке.
        self.assertTrue(all(m['kind'] in ('chat', 'system') for m in self.c.clan_chat_since('owner', 0)['messages']))

    def test_member_avatars_come_from_profiles(self):
        self.c.clan_create('owner', 'Owner', 'Avatar Clan', '', 'wolf', 'open')
        cid = self._clan_id('Avatar Clan')
        self.c.clan_join('bob', 'Bob', cid)
        members = self.c.clan_my('owner')['members']
        self.assertTrue(all('avatar_id' in m and 'cosmetic_frame' in m for m in members))

    def test_search_by_id_and_empty_query_lists_clans(self):
        self.c.clan_create('owner', 'Owner', 'Bravo Clan')
        cid = self._clan_id('Bravo Clan')
        by_id = self.c.clan_search('#%d' % cid)
        self.assertEqual([c['id'] for c in by_id], [cid])
        self.assertEqual(self.c.clan_search('')[0]['name'], 'Bravo Clan')
        self.assertEqual(self.c.clan_search('b', '', '', 0)[0]['name'], 'Bravo Clan')
        self.assertEqual(self.c.clan_search('b', '', '', -1)[0]['name'], 'Bravo Clan')


if __name__ == '__main__':
    unittest.main()
