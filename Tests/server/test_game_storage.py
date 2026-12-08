"""Главное хранилище игры на PostgreSQL: сессии, прогресс, профиль, друзья,
подарки и дуэли. Тесты идут на SQLite (быстро и без сети); интеграция с
PostgreSQL проверяется в test_postgres_integration.py.
"""
import importlib
import sys
import tempfile
import os
import unittest
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[2] / "Server"
sys.path.insert(0, str(SERVER_DIR))


class GameStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.pop("CHAT_DATABASE_URL", None)
        os.environ.pop("DATABASE_URL", None)
        os.environ["CHAT_SQLITE_PATH"] = str(Path(self.tmp.name) / "t.sqlite")
        import chat_store
        importlib.reload(chat_store)
        self.cs = chat_store
        self.cs.ensure_game_tables()

    def tearDown(self):
        if self.cs._SQLITE_CONN is not None:
            self.cs._SQLITE_CONN.close()
            self.cs._SQLITE_CONN = None
        self.cs._MODE = ""
        os.environ.pop("CHAT_SQLITE_PATH", None)
        self.tmp.cleanup()

    # ------------------------------------------------------------- сессии ----
    def test_session_first_login(self):
        r = self.cs.session_touch("u1", "dev-A", "Android 13")
        self.assertTrue(r["online"])
        self.assertFalse(r["replaced"])

    def test_session_same_device_is_not_replacement(self):
        self.cs.session_touch("u1", "dev-A", "Android 13")
        r = self.cs.session_touch("u1", "dev-A", "Android 13")
        self.assertFalse(r["replaced"], "то же устройство не должно выкидывать себя")

    def test_session_second_device_replaces_first(self):
        self.cs.session_touch("u1", "dev-A", "Android 13")
        r = self.cs.session_touch("u1", "dev-B", "iPhone 15")
        self.assertTrue(r["replaced"], "новое устройство должно выкинуть старое")
        self.assertEqual(r["previous_device"], "Android 13")
        state = self.cs.session_state("u1")
        self.assertEqual(state["device_name"], "iPhone 15")
        self.assertEqual(state["kick_count"], 1)

    def test_session_offline_then_relogin_does_not_replace(self):
        self.cs.session_touch("u1", "dev-A", "Android 13")
        self.cs.session_end("u1")
        r = self.cs.session_touch("u1", "dev-B", "iPhone 15")
        self.assertFalse(r["replaced"], "офлайн-устройство выкидывать не нужно")

    def test_session_state_after_end(self):
        self.cs.session_touch("u1", "dev-A", "Android 13")
        self.cs.session_end("u1")
        self.assertFalse(self.cs.session_state("u1")["online"])

    def test_session_unknown_uid(self):
        self.assertFalse(self.cs.session_state("nobody")["online"])

    # ------------------------------------------------------------ прогресс ----
    def test_progress_empty(self):
        self.assertEqual(self.cs.progress_get("u1")["revision"], 0)

    def test_progress_revision_increments(self):
        r1 = self.cs.progress_put("u1", '{"a":1}')
        r2 = self.cs.progress_put("u1", '{"a":2}', client_revision=1)
        self.assertEqual(r1["revision"], 1)
        self.assertEqual(r2["revision"], 2)
        self.assertEqual(self.cs.progress_get("u1")["payload"], '{"a":2}')

    def test_progress_conflict_on_stale_revision(self):
        self.cs.progress_put("u1", '{"a":1}')
        self.cs.progress_put("u1", '{"a":2}', client_revision=1)
        r = self.cs.progress_put("u1", '{"stale":1}', client_revision=1)
        self.assertFalse(r["ok"])
        self.assertTrue(r["conflict"])
        self.assertEqual(r["revision"], 2)
        self.assertEqual(self.cs.progress_get("u1")["payload"], '{"a":2}',
                         "устаревшая запись не должна затирать новее")

    def test_progress_force_write_ignores_revision(self):
        self.cs.progress_put("u1", '{"a":1}')
        r = self.cs.progress_put("u1", '{"forced":1}', client_revision=-1)
        self.assertTrue(r["ok"])

    def test_progress_rejects_oversized_payload(self):
        r = self.cs.progress_put("u1", "x" * (self.cs.PROGRESS_MAX_CHARS + 1))
        self.assertEqual(r["error"], "payload_too_large")

    # ------------------------------------------------------------- профиль ----
    def test_profile_upsert_and_lookup_by_code(self):
        self.cs.profile_upsert("u1", nick="Вася", friend_code="#12345678")
        found = self.cs.profile_find_by_code("12345678")
        self.assertEqual(found["uid"], "u1")
        self.assertEqual(found["nick"], "Вася")

    def test_profile_partial_update_keeps_fields(self):
        self.cs.profile_upsert("u1", nick="Вася", cosmetic_frame="frame_amber")
        self.cs.profile_upsert("u1", nick="Вася II")
        p = self.cs.profile_get("u1")
        self.assertEqual(p["nick"], "Вася II")
        self.assertEqual(p["cosmetic_frame"], "frame_amber", "не переданное поле не должно сбрасываться")

    def test_profile_batch(self):
        self.cs.profile_upsert("u1", nick="A")
        self.cs.profile_upsert("u2", nick="B")
        items = self.cs.profile_batch(["u1", "u2", "missing"])
        self.assertEqual(len(items), 2)

    # -------------------------------------------------------------- друзья ----
    def test_friend_request_and_accept(self):
        self.assertEqual(self.cs.friend_request_send("u1", "u2", "Вася"), (True, "sent"))
        self.assertEqual(self.cs.friend_request_accept("u2", "u1"), (True, "accepted"))
        self.assertIn("u2", self.cs.friend_list("u1"))
        self.assertIn("u1", self.cs.friend_list("u2"), "дружба должна быть двусторонней")

    def test_friend_request_duplicate(self):
        self.cs.friend_request_send("u1", "u2")
        self.assertEqual(self.cs.friend_request_send("u1", "u2"), (False, "already_requested"))

    def test_friend_request_mutual_creates_friendship(self):
        self.cs.friend_request_send("u1", "u2")
        ok, reason = self.cs.friend_request_send("u2", "u1")
        self.assertEqual((ok, reason), (True, "mutual_friends"))
        self.assertTrue(self.cs.friend_are_friends("u1", "u2"))

    def test_friend_request_to_self_rejected(self):
        self.assertEqual(self.cs.friend_request_send("u1", "u1"), (False, "invalid_target"))

    def test_friend_remove(self):
        self.cs.friend_request_send("u1", "u2")
        self.cs.friend_request_accept("u2", "u1")
        self.cs.friend_remove("u1", "u2")
        self.assertFalse(self.cs.friend_are_friends("u1", "u2"))

    # ------------------------------------------------------------- подарки ----
    def _make_friends(self):
        self.cs.friend_request_send("u1", "u2", "Вася")
        self.cs.friend_request_accept("u2", "u1")

    def test_gift_requires_friendship(self):
        self.assertEqual(self.cs.gift_send("u1", "Вася", "u2")[1], "not_friends")

    def test_gift_send_and_claim_once(self):
        self._make_friends()
        ok, _reason, _extra = self.cs.gift_send("u1", "Вася", "u2", gift_key="g1")
        self.assertTrue(ok)
        inbox = self.cs.gift_inbox("u2")
        self.assertEqual(len(inbox), 1)
        self.assertTrue(self.cs.gift_claim("u2", inbox[0]["id"])[0])
        self.assertEqual(self.cs.gift_claim("u2", inbox[0]["id"])[1], "already_claimed",
                         "повторная выдача подарка невозможна")
        self.assertEqual(self.cs.gift_inbox("u2"), [])

    def test_gift_idempotency_by_key(self):
        self._make_friends()
        self.cs.gift_send("u1", "Вася", "u2", gift_key="same")
        self.assertEqual(self.cs.gift_send("u1", "Вася", "u2", gift_key="same")[1], "duplicate")

    def test_gift_cooldown(self):
        self._make_friends()
        self.cs.gift_send("u1", "Вася", "u2", gift_key="g1")
        ok, reason, extra = self.cs.gift_send("u1", "Вася", "u2")
        self.assertFalse(ok)
        self.assertEqual(reason, "cooldown")
        self.assertGreater(extra["retry_after"], 0)

    def test_gift_to_self_rejected(self):
        self.assertEqual(self.cs.gift_send("u1", "Вася", "u1")[1], "invalid_target")

    # --------------------------------------------------------------- дуэли ----
    def test_duel_invite_lifecycle(self):
        self.cs.duel_invite_send("u1", "Вася", "u2", "classic", "AB", invite_key="d1")
        self.assertEqual(len(self.cs.duel_invite_inbox("u2")), 1)
        self.cs.duel_invite_delete("u2", "d1")
        self.assertEqual(len(self.cs.duel_invite_inbox("u2")), 0)

    def test_duel_invite_idempotency(self):
        self.cs.duel_invite_send("u1", "Вася", "u2", invite_key="d1")
        self.assertEqual(self.cs.duel_invite_send("u1", "Вася", "u2", invite_key="d1")[1], "duplicate")

    def test_duel_invite_to_self_rejected(self):
        self.assertEqual(self.cs.duel_invite_send("u1", "Вася", "u1")[1], "invalid_target")


if __name__ == "__main__":
    unittest.main()
