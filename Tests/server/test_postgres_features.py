"""Интеграционные тесты PostgreSQL (phppgadmin): ежедневные подарки, реферальные
выплаты, поиск по коду друга, аудит промокодов и 3НФ-инварианты схемы.

Требует TEST_POSTGRES_DSN. Разрушительные операции разрешены только в отдельной
БД `td_test_*` или отдельной схеме `td_test` (на shared-хостинге создать БД
нельзя, поэтому тесты работают в схеме: DSN с `?options=-c search_path=td_test`).

Запуск:
    TEST_POSTGRES_DSN='postgresql://user:pass@host:5432/db?options=-c%20search_path%3Dtd_test' \
        python3 -m unittest Tests.server.test_postgres_features -v
"""
import importlib
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Server'))


@unittest.skipUnless(os.environ.get('TEST_POSTGRES_DSN'), 'isolated PostgreSQL DSN not configured')
class PostgresFeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ['CHAT_DATABASE_URL'] = os.environ['TEST_POSTGRES_DSN']
        import chat_store
        cls.c = importlib.reload(chat_store)
        cls.c._init_db()
        if cls.c._MODE != 'postgres':
            raise RuntimeError('expected Postgres')
        with cls.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT current_database(), current_schema()')
            db, schema = cur.fetchone()
            if not (db.startswith('td_test_') or schema == 'td_test'):
                raise RuntimeError('Refusing destructive tests outside td_test_* database / td_test schema')
        with cls.c._LOCK:
            cls.c._ensure_clan_tables()
            cls.c._ensure_progress_tables()
            cls.c._ensure_session_table()
            cls.c._ensure_deck_table()
            cls.c._ensure_daily_tables()
            cls.c._ensure_referral_tables()
            cls.c._ensure_reward_tables()
            cls.c._ensure_promo_tables()
            import server_rewards
            server_rewards._ensure()
            cls.c.ensure_foreign_keys()
        cls._truncate()

    @classmethod
    def _truncate(cls):
        with cls.c._PG_CONN.cursor() as cur:
            # Порядок важен: сначала потомки, потом профили (на них FK).
            for t in ('friend_messages', 'friend_requests', 'friend_links', 'friend_gifts',
                      'duel_invites_db', 'clan_messages', 'clan_card_requests', 'clan_members',
                      'clans', 'daily_gifts', 'referral_claims', 'referrals', 'referral_progress',
                      'promo_redemptions', 'reward_receipts', 'reward_wallets', 'reward_skins',
                      'economy_receipts', 'economy_battles', 'economy_campaign',
                      'economy_card_bank', 'economy_cards', 'economy_players', 'exchange_limits',
                      'player_decks', 'player_progress', 'player_sessions', 'player_profiles'):
                cur.execute(f'DELETE FROM {t}')
            # коды из прошлых прогонов иначе приходят с истёкшим сроком
            cur.execute("DELETE FROM promo_codes WHERE code LIKE 'PGFEAT%%'")
        cls.c._PG_CONN.commit()

    @classmethod
    def tearDownClass(cls):
        cls._truncate()
        cls.c._PG_CONN.close()
        cls.c._PG_CONN = None
        cls.c._MODE = ''
        os.environ.pop('CHAT_DATABASE_URL', None)

    # ---------------------------------------------------------- ежедневные ----
    def test_10_daily_first_claim_and_state(self):
        st = self.c.daily_state('daily_u1')
        self.assertEqual(st['claimed_count'], 0)
        self.assertTrue(st['can_claim'])
        self.assertEqual(st['next_day'], 1)
        ok, reason, data = self.c.daily_claim('daily_u1', 1)
        self.assertTrue(ok, reason)
        self.assertEqual(reason, 'ok')
        self.assertEqual(data['claimed_count'], 1)
        self.assertFalse(data['can_claim'])
        self.assertEqual(data['next_day'], 2)

    def test_11_daily_second_claim_same_utc_day_rejected(self):
        self.c.daily_claim('daily_u2', 1)
        ok, reason, _ = self.c.daily_claim('daily_u2', 2)
        self.assertFalse(ok)
        self.assertEqual(reason, 'already_claimed_today')

    def test_12_daily_wrong_day_rejected(self):
        ok, reason, _ = self.c.daily_claim('daily_u3', 5)
        self.assertFalse(ok)
        self.assertEqual(reason, 'day_mismatch')
        # отказ не должен создавать «получение»
        self.assertEqual(self.c.daily_state('daily_u3')['claimed_count'], 0)

    def test_13_daily_cycle_rolls_over_at_91(self):
        uid = 'daily_cycle'
        now_day = 1000
        for day in range(1, 92):
            ok, reason, data = self.c.daily_claim(uid, day, now_day + day)
            self.assertTrue(ok, f'day {day}: {reason}')
        st = self.c.daily_state(uid)
        self.assertEqual(st['claimed_count'], 91)
        self.assertEqual(st['cycles_completed'], 1)
        self.assertEqual(st['next_day'], 1)          # серия начинается заново
        ok, reason, data = self.c.daily_claim(uid, 1, now_day + 92)
        self.assertTrue(ok, reason)
        self.assertEqual(data['claimed_count'], 92)

    def test_14_daily_claim_is_idempotent_across_calls(self):
        self.c.daily_claim('daily_idem', 1, 5000)
        for _ in range(5):
            ok, reason, _ = self.c.daily_claim('daily_idem', 2, 5000)
            self.assertFalse(ok)
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT claimed_count, total_claims FROM daily_gifts WHERE uid=%s', ('daily_idem',))
            self.assertEqual(cur.fetchone(), (1, 1))

    # ------------------------------------------------------------ рефералы ----
    def _seed_referral(self, inviter='ref_inviter', invitee='ref_friend', glory=5, stars=3, wins=5):
        self.c._ensure_profile_row(inviter)
        self.c._ensure_profile_row(invitee, 'Friend')
        self.c._exec(
            'INSERT INTO referrals(invitee_uid, inviter_uid, invitee_nick, created_at) VALUES (%s,%s,%s,%s) '
            'ON CONFLICT DO NOTHING', (invitee, inviter, 'Friend', int(time.time())))
        self.c._exec(
            'INSERT INTO referral_progress(uid, nick, campaign_3stars, glory_level, pvp_wins, updated_at) '
            'VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (uid) DO UPDATE SET campaign_3stars=excluded.campaign_3stars, '
            'glory_level=excluded.glory_level, pvp_wins=excluded.pvp_wins',
            (invitee, 'Friend', stars, glory, wins, int(time.time())))
        self.c._commit()

    def test_20_referral_claim_grants_once(self):
        self._seed_referral()
        ok, reason = self.c.referral_claim('ref_inviter', 'ref_friend', 'm4')
        self.assertTrue(ok, reason)
        ok, reason = self.c.referral_claim('ref_inviter', 'ref_friend', 'm4')
        self.assertFalse(ok)
        self.assertEqual(reason, 'already_claimed')
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT COUNT(*) FROM referral_claims WHERE inviter_uid=%s', ('ref_inviter',))
            self.assertEqual(cur.fetchone()[0], 1)

    def test_21_referral_claim_not_ready_is_refused_without_record(self):
        self._seed_referral(invitee='ref_friend2', glory=1, stars=1, wins=0)
        ok, reason = self.c.referral_claim('ref_inviter', 'ref_friend2', 'm5')
        self.assertFalse(ok)
        self.assertEqual(reason, 'not_ready')
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT COUNT(*) FROM referral_claims WHERE invitee_uid=%s', ('ref_friend2',))
            self.assertEqual(cur.fetchone()[0], 0)

    def test_22_main_milestone_requires_ten_glory_five_friends(self):
        ok, reason = self.c.referral_claim('ref_boss', '__MAIN__', 'main_10')
        self.assertFalse(ok)
        self.assertEqual(reason, 'not_ready')

    # --------------------------------------------------------------- прочее ----
    def test_30_profile_code_lookup_without_denormalised_column(self):
        self.c.profile_upsert('p_uid', 'Nick', 3, friend_code='#12345678')
        # колонки friend_code_norm больше нет — это нарушало 3НФ
        with self.c._PG_CONN.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM information_schema.columns "
                "WHERE table_schema=%s AND table_name='player_profiles' AND column_name='friend_code_norm'",
                (self._schema(),))
            self.assertEqual(cur.fetchone()[0], 0)
        # поиск по коду с решёткой и без неё даёт одного и того же игрока
        for code in ('12345678', '#12345678'):
            row = self.c.profile_find_by_code(code)
            self.assertEqual(row.get('uid'), 'p_uid')

    def test_31_promo_redemption_records_user_and_code(self):
        import server_rewards
        self.c._exec(
            'INSERT INTO promo_codes(code,reward_gold,reward_diamonds,reward_cosmetics,expires_at,max_uses,active) '
            'VALUES (%s,500,20,%s,%s,100,TRUE) ON CONFLICT (code) DO NOTHING',
            ('PGFEAT2027', '[]', int(time.time()) + 3600))
        self.c._commit()
        ok, reason, _ = server_rewards.redeem('promo_uid', 'PGFEAT2027')
        self.assertTrue(ok, reason)
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT uid FROM promo_redemptions WHERE code=%s', ('PGFEAT2027',))
            self.assertEqual([r[0] for r in cur.fetchall()], ['promo_uid'])
            cur.execute('SELECT reward_json FROM reward_receipts WHERE code=%s AND uid=%s', ('PGFEAT2027', 'promo_uid'))
            self.assertIsNotNone(cur.fetchone())
        # повторный ввод того же кода тем же игроком идемпотентен: возвращается
        # тот же чек, но награда не начисляется второй раз
        wallet_before = server_rewards.snapshot('promo_uid')
        ok, reason, receipt = server_rewards.redeem('promo_uid', 'PGFEAT2027')
        self.assertTrue(ok)
        self.assertEqual(reason, 'ok')
        self.assertEqual(server_rewards.snapshot('promo_uid'), wallet_before)
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT COUNT(*) FROM promo_redemptions WHERE code=%s AND uid=%s', ('PGFEAT2027', 'promo_uid'))
            self.assertEqual(cur.fetchone()[0], 1)

    def test_32_promo_uses_count_matches_history(self):
        import server_rewards
        self.c._exec(
            'INSERT INTO promo_codes(code,reward_gold,reward_diamonds,reward_cosmetics,expires_at,max_uses,active) '
            'VALUES (%s,10,1,%s,%s,100,TRUE) ON CONFLICT (code) DO NOTHING',
            ('PGFEATCNT', '[]', int(time.time()) + 3600))
        self.c._commit()
        for i in range(3):
            server_rewards.redeem(f'cnt_uid{i}', 'PGFEATCNT')
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT uses_count FROM promo_codes WHERE code=%s', ('PGFEATCNT',))
            stored = cur.fetchone()[0]
            cur.execute('SELECT COUNT(*) FROM promo_redemptions WHERE code=%s', ('PGFEATCNT',))
            self.assertEqual(stored, cur.fetchone()[0])
            self.assertEqual(stored, 3)

    def test_33_nick_has_single_source_of_truth(self):
        """Ник живёт в player_profiles; кэши в других таблицах обновляются при
        смене ника, поэтому «старый» ник нигде не остаётся."""
        self.c._ensure_profile_row('nick_uid', 'OldNick')
        self.c._ensure_profile_row('peer_uid', 'Peer')
        self.c._exec('INSERT INTO friend_links(uid_a, uid_b, created_at) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING',
                     ('nick_uid', 'peer_uid', int(time.time())))
        self.c._commit()
        self.c.send_message('nick_uid', 'peer_uid', 'текст', 'OldNick')
        self.c.profile_upsert('nick_uid', 'NewNick')
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT nick FROM player_profiles WHERE uid=%s', ('nick_uid',))
            self.assertEqual(cur.fetchone()[0], 'NewNick')
            for table, col, nick_col in (
                    ('friend_messages', 'from_uid', 'from_nick'),
                    ('friend_requests', 'from_uid', 'from_nick')):
                cur.execute(f'SELECT COUNT(*) FROM {table} WHERE {col}=%s AND {nick_col}=%s',
                            ('nick_uid', 'OldNick'))
                self.assertEqual(cur.fetchone()[0], 0, table)

    def test_40_nick_change_is_visible_in_old_messages(self):
        """Игрок сменил ник — он меняется и в уже отправленной переписке."""
        self.c._ensure_profile_row('nick_a', 'СтарыйНик')
        self.c._ensure_profile_row('nick_b', 'Собеседник')
        self.c.friend_request_send('nick_a', 'nick_b', 'СтарыйНик')
        self.c.friend_request_accept('nick_b', 'nick_a')
        self.c.send_message('nick_a', 'nick_b', 'привет', 'СтарыйНик')
        before = self.c.get_messages('nick_b', 'nick_a')
        self.assertEqual(before[-1]['from_nick'], 'СтарыйНик')
        self.c.profile_upsert('nick_a', 'НовыйНик')
        after = self.c.get_messages('nick_b', 'nick_a')
        self.assertEqual(after[-1]['from_nick'], 'НовыйНик')
        # и кэш в самой таблице сообщений обновлён
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT from_nick FROM friend_messages WHERE from_uid=%s', ('nick_a',))
            self.assertEqual(cur.fetchone()[0], 'НовыйНик')

    def test_41_nick_change_visible_in_requests_and_gifts(self):
        self.c._ensure_profile_row('gift_a', 'Даритель')
        self.c._ensure_profile_row('gift_b', 'Получатель')
        self.c.friend_request_send('gift_a', 'gift_b', 'Даритель')
        self.c.friend_request_accept('gift_b', 'gift_a')
        ok, reason, _ = self.c.gift_send('gift_a', 'Даритель', 'gift_b', 'gold', 50)
        self.assertTrue(ok, reason)
        self.c.profile_upsert('gift_a', 'Даритель2')
        inbox = self.c.gift_inbox('gift_b')
        self.assertEqual(inbox[0]['from_nick'], 'Даритель2')

    def test_42_foreign_keys_are_enforced(self):
        with self.c._PG_CONN.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM pg_constraint WHERE contype='f' AND connamespace=%s::regnamespace",
                        (self._schema(),))
            self.assertGreaterEqual(cur.fetchone()[0], 20)
            cur.execute("SELECT 1 FROM pg_constraint WHERE conname='fk_friend_messages_from_uid'")
            self.assertIsNotNone(cur.fetchone())
        import psycopg2
        with self.assertRaises(psycopg2.errors.ForeignKeyViolation):
            self.c._exec('INSERT INTO friend_messages(chat_id, from_uid, to_uid, from_nick, text, created_at) '
                         'VALUES (%s,%s,%s,%s,%s,%s)',
                         ('a__b', 'no_such_user_uid', 'nick_b', 'X', 'текст', int(time.time())))
            self.c._commit()
        self.c._PG_CONN.rollback()
        # миграция идемпотентна: второй прогон ничего не добавляет и не падает
        result = self.c.ensure_foreign_keys()
        self.assertEqual(result['added'], 0)

    def test_43_message_sender_profile_is_created_automatically(self):
        self.c._ensure_profile_row('auto_b')
        self.c.send_message('auto_new_uid', 'auto_b', 'привет', 'АвтоНик')
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT nick FROM player_profiles WHERE uid=%s', ('auto_new_uid',))
            self.assertEqual(cur.fetchone()[0], 'АвтоНик')

    def test_50_fresh_player_full_flow(self):
        """Сквозной прогон нового игрока по всем веткам записи: с внешними
        ключами любая забытая строка профиля падала бы здесь."""
        import server_rewards
        uid, peer = 'fresh_player', 'fresh_peer'
        self.c.profile_upsert(uid, 'Новый', 2)
        self.c.profile_upsert(peer, 'Друг', 2)
        self.assertTrue(self.c.session_touch(uid, 'dev-1', 'Phone', 'Android')['online'])
        self.assertTrue(self.c.progress_put(uid, '{"gold":10}', 'dev-1', -1)['ok'])
        self.assertEqual(self.c.progress_get(uid)['payload'], '{"gold":10}')
        self.c.profile_deck_save(uid, ['1', '2', '3', '4'], 'fire')
        self.assertEqual(self.c.profile_deck_get(uid)['deck'], ['1', '2', '3', '4'])
        ok, reason, _ = self.c.daily_claim(uid, 1)
        self.assertTrue(ok, reason)
        ok, reason = self.c.friend_request_send(uid, peer, 'Новый')
        self.assertTrue(ok, reason)
        ok, reason = self.c.friend_request_accept(peer, uid)
        self.assertTrue(ok, reason)
        self.c.send_message(uid, peer, 'привет', 'Новый')
        self.assertEqual(self.c.get_messages(peer, uid)[-1]['from_nick'], 'Новый')
        ok, reason, _ = self.c.gift_send(uid, 'Новый', peer, 'gold', 50)
        self.assertTrue(ok, reason)
        self.assertTrue(self.c.gift_inbox(peer))
        ok, reason, _ = self.c.duel_invite_send(uid, 'Новый', peer, mode='pvp', code='ABC')
        self.assertTrue(ok, reason)
        self.assertTrue(self.c.duel_invite_inbox(peer))
        ok, reason = self.c.referral_bind(peer, uid, 'Друг')
        self.assertTrue(ok, reason)
        self.c.referral_sync(peer, 'Друг', 3, 5, 5)
        self.assertTrue(self.c.referral_status(uid)['friends'])
        ok, reason = self.c.clan_create(uid, 'Новый', 'ТестовыйКлан')
        self.assertTrue(ok, reason)
        clan = self.c.clan_my(uid)['clan']
        self.assertEqual(clan['name'], 'ТестовыйКлан')
        ok, reason = self.c.clan_join(peer, 'Друг', clan['id'])
        self.assertTrue(ok, reason)
        ok, reason = self.c.clan_chat_send(uid, 'Новый', 'всем привет')
        self.assertTrue(ok, reason)
        ok, reason = self.c.clan_cards_request(uid, 'Новый', 'Turret_1T1', 'common')
        self.assertTrue(ok, reason)
        state = self.c.clan_my(peer)
        self.assertEqual(len(state['members']), 2)
        self.assertEqual(state['messages'][-1]['text'], 'всем привет')
        self.c._exec(
            'INSERT INTO promo_codes(code,reward_gold,reward_diamonds,reward_cosmetics,expires_at,max_uses,active) '
            'VALUES (%s,100,5,%s,%s,10,TRUE) ON CONFLICT (code) DO NOTHING',
            ('PGFRESH2027', '[]', int(time.time()) + 3600))
        self.c._commit()
        ok, reason, _ = server_rewards.redeem(uid, 'PGFRESH2027')
        self.assertTrue(ok, reason)
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT uid, code FROM promo_redemptions WHERE code=%s', ('PGFRESH2027',))
            self.assertEqual(cur.fetchall(), [(uid, 'PGFRESH2027')])
        import clan_transactions as econ
        econ.register(uid)
        self.assertTrue(econ.snapshot(uid))

    def _schema(self):
        with self.c._PG_CONN.cursor() as cur:
            cur.execute('SELECT current_schema()')
            return cur.fetchone()[0]


if __name__ == '__main__':
    unittest.main()
