"""Путь славы, VIP и сундуки на сервере.

Проверяем именно то, ради чего всё затевалось: сервер сам считает уровень и
прогресс, сам помнит забранные награды и покупку VIP, и не принимает на веру
ни одного клиентского числа.
"""
import importlib, os, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'Server'))
import chat_store, clan_transactions as ct, glory_table


class GloryTests(unittest.TestCase):
    def setUp(self):
        self.old = {k: os.environ.get(k) for k in ('CHAT_DATABASE_URL', 'DATABASE_URL', 'CHAT_SQLITE_PATH')}
        os.environ.pop('CHAT_DATABASE_URL', None); os.environ.pop('DATABASE_URL', None)
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['CHAT_SQLITE_PATH'] = str(Path(self.tmp.name) / 'test.sqlite')
        importlib.reload(chat_store)
        with chat_store._LOCK:
            ct._ensure()
        self.op = iter(f'glory_op_{i:020d}' for i in range(1000))

    def tearDown(self):
        chat_store._SQLITE_CONN.close(); chat_store._SQLITE_CONN = None; chat_store._MODE = ''
        self.tmp.cleanup()
        for k, v in self.old.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v

    def _op(self):
        return next(self.op)

    def _migrate(self, uid='alice', level=0, progress=0, diamonds=0):
        return ct.glory_migrate(uid, level, progress, diamonds, self._op())

    # --- таблица наград -----------------------------------------------------
    def test_gift_table_matches_client_constants(self):
        """Серверная таблица — копия ID_GIFT_GLORY из клиента и не должна разъехаться."""
        src = (ROOT / 'Systems' / 'GameConstants.gd').read_text(encoding='utf-8')
        start = src.index('const ID_GIFT_GLORY: Array = [')
        body = src[start:]
        body = body[body.index('['):]
        body = body[:body.index('\n]') + 2]
        client = eval(body)
        self.assertEqual(len(client), glory_table.GLORY_STAGES)
        for index, stage in enumerate(client):
            self.assertEqual(list(stage.items()), glory_table.gifts_for(index + 1))
        # Пороги опыта тоже должны совпадать: по ним сервер считает уровень.
        start = src.index('const NUMBER_EXPERIENCE_GLORY')
        body = src[start:]
        body = body[body.index('['):]
        body = body[:body.index('\n]') + 2]
        self.assertEqual(eval(body), glory_table.GLORY_EXPERIENCE)

    def test_level_and_progress_derived_from_xp(self):
        ct._glory_grant_xp('bob', glory_table.GLORY_EXPERIENCE[0] + 5)
        state = ct.glory_state('bob')
        self.assertEqual((state['level'], state['progress']), (1, 5))
        # Ровно на пороге — следующий уровень, прогресс обнуляется.
        ct._glory_grant_xp('bob', glory_table.GLORY_EXPERIENCE[1] - 5)
        self.assertEqual(ct.glory_state('bob')['level'], 2)
        self.assertEqual(ct.glory_state('bob')['progress'], 0)

    # --- миграция ----------------------------------------------------------
    def test_migration_keeps_existing_progress_and_runs_once(self):
        result = self._migrate('alice', level=3, progress=7, diamonds=1500)
        self.assertTrue(result['ok'])
        self.assertEqual(result['glory']['level'], 3)
        self.assertEqual(result['glory']['progress'], 7)
        self.assertEqual(result['wallet']['diamonds'], 1500)
        self.assertTrue(result['glory']['migrated'])
        # Второй раз миграцию не примут: иначе опыт и алмазы можно накрутить.
        with self.assertRaises(ct.EconomyError) as ctx:
            self._migrate('alice', level=50, progress=0, diamonds=10 ** 6)
        self.assertEqual(str(ctx.exception), 'already_migrated')
        self.assertEqual(ct.glory_state('alice')['level'], 3)

    def test_migration_rejects_progress_above_threshold(self):
        """Прогресс больше порога своего уровня означает, что уровень занижен."""
        with self.assertRaises(ct.EconomyError) as ctx:
            self._migrate('alice', level=1, progress=glory_table.GLORY_EXPERIENCE[1])
        self.assertEqual(str(ctx.exception), 'invalid_glory_progress')

    # --- награды -----------------------------------------------------------
    def test_claim_requires_level(self):
        self._migrate('alice', level=1, progress=0)
        with self.assertRaises(ct.EconomyError) as ctx:
            ct.glory_claim('alice', 2, 0, self._op())
        self.assertEqual(str(ctx.exception), 'stage_locked')
        # Этап 1 открыт (level=1 — значит первый этап пройден). По таблице
        # ID_GIFT_GLORY награда этапа 1 — 150 монет.
        result = ct.glory_claim('alice', 1, 0, self._op())
        self.assertTrue(result['ok'])
        self.assertEqual(result['reward'], {'kind': 'gold', 'amount': 150})
        self.assertEqual(result['wallet']['gold'], 150)

    def test_claim_cannot_be_repeated(self):
        self._migrate('alice', level=1, progress=0)
        ct.glory_claim('alice', 1, 0, self._op())
        with self.assertRaises(ct.EconomyError) as ctx:
            ct.glory_claim('alice', 1, 0, self._op())
        self.assertEqual(str(ctx.exception), 'already_claimed')

    def test_replayed_operation_returns_same_receipt_without_double_grant(self):
        self._migrate('alice', level=1, progress=0)
        op = self._op()
        first = ct.glory_claim('alice', 1, 0, op)
        second = ct.glory_claim('alice', 1, 0, op)
        self.assertEqual(first, second)
        self.assertEqual(second['wallet']['gold'], 150)

    def test_vip_gated_rewards_and_one_time_purchase(self):
        self._migrate('alice', level=1, progress=0, diamonds=999)
        with self.assertRaises(ct.EconomyError) as ctx:
            ct.glory_claim('alice', 1, 1, self._op())
        self.assertEqual(str(ctx.exception), 'vip_required')
        # Алмазов не хватает — VIP не купить.
        with self.assertRaises(ct.EconomyError) as ctx:
            ct.glory_vip_buy('alice', self._op())
        self.assertEqual(str(ctx.exception), 'not_enough_diamonds')
        chat_store._exec('UPDATE reward_wallets SET diamonds=1000 WHERE uid=%s', ('alice',))
        chat_store._commit()
        bought = ct.glory_vip_buy('alice', self._op())
        self.assertTrue(bought['vip'])
        self.assertEqual(bought['wallet']['diamonds'], 0)
        with self.assertRaises(ct.EconomyError) as ctx:
            ct.glory_vip_buy('alice', self._op())
        self.assertEqual(str(ctx.exception), 'vip_already_bought')
        self.assertEqual(ct.glory_state('alice')['vip'], True)
        # Теперь VIP-дорожка доступна: второй сундук того же этапа.
        vip = ct.glory_claim('alice', 1, 1, self._op())
        self.assertEqual(vip['reward'], {'kind': 'cards', 'cards': [4, 2, 0, 0]})
        # Награда этапа 1 — обычная дорожка монеты, VIP — сундук, поэтому в
        # банке карт ровно 4 обычные и 2 редкие карты из этого сундука.
        self.assertEqual(vip['wallet']['card_bank'].get('common', 0), 4)
        self.assertEqual(vip['wallet']['card_bank'].get('rare', 0), 2)
        # Обычную дорожку этого этапа в тесте не забирали — золота нет.
        self.assertEqual(vip['wallet']['gold'], 0)

    def test_wallet_rewards_kinds(self):
        """Монеты, жетоны, алмазы и крит. урон начисляются нужным полям."""
        self._migrate('alice', level=0, progress=0)
        # Ищем этапы каждого вида в серверной таблице — так тест не завязан на
        # конкретные номера в арт-таблице.
        wanted = {1: 'gold', 11: 'diamonds', 10: 'tokens', 0: 'critical_damage'}
        found = {}
        for stage in range(1, glory_table.GLORY_STAGES + 1):
            for track, (item, _amount) in enumerate(glory_table.gifts_for(stage)):
                if item in wanted and item not in found:
                    found[item] = (stage, track)
        chat_store._exec('UPDATE economy_glory SET xp=%s WHERE uid=%s', (glory_table.xp_for(glory_table.GLORY_STAGES, 0), 'alice'))
        chat_store._commit()
        chat_store._exec('INSERT INTO economy_glory_vip(uid,bought_at,diamonds_paid) VALUES (%s,%s,%s)', ('alice', 0, 0))
        chat_store._commit()
        for item, (stage, track) in found.items():
            before = ct.glory_state('alice')
            self.assertGreaterEqual(before['level'], stage)
            result = ct.glory_claim('alice', stage, track, self._op())
            self.assertEqual(result['reward']['kind'], wanted[item])
            self.assertGreater(result['reward']['amount'], 0)

    def test_claims_survive_in_snapshot(self):
        self._migrate('alice', level=2, progress=0)
        ct.glory_claim('alice', 1, 0, self._op())
        ct.glory_claim('alice', 2, 0, self._op())
        snap = ct.snapshot('alice')
        self.assertEqual(snap['glory_rewards'], [[1, 0], [2, 0]])
        self.assertEqual(snap['glory']['level'], 2)
        self.assertFalse(snap['glory']['vip'])

    def test_client_cannot_push_level(self):
        """Ни одного маршрута, принимающего уровень или прогресс славы от клиента."""
        self._migrate('alice', level=2, progress=0)
        with self.assertRaises(TypeError):
            ct.glory_state('alice', 50)  # лишний аргумент не «поднимет» уровень
        self.assertEqual(ct.glory_state('alice')['level'], 2)
        self.assertEqual([name for name in dir(ct) if name.startswith('glory_') and callable(getattr(ct, name))],
                         ['glory_claim', 'glory_migrate', 'glory_state', 'glory_vip_buy'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
