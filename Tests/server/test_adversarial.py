"""Атакующие тесты: всё здесь пытается СЛОМАТЬ игру.

Не «проверить, что работает», а наоборот — прислать серверу и клиенту
значения, от которых честный игрок никогда не пришлёт: NaN/Infinity в
деньгах, отрицательные балансы, дубли ключей JSON, суррогаты unicode,
гонки промокодов, поддельные результаты боя, битые типы в шлюзе.

Каждый тест фиксирует ожидаемое поведение после фикса. Падающий тест =
найденный баг (не «плохой тест»).
"""
from __future__ import annotations

import asyncio
import json
import random
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Server"))

import chat_store  # noqa: E402
import clan_transactions as econ  # noqa: E402
import glory_table  # noqa: E402
import http_gateway  # noqa: E402
import server_rewards as rewards  # noqa: E402
from progress_validation import normalize_progress_payload  # noqa: E402

VALID = json.dumps({
    "Resources": {"money": 500, "diamond": 3},
    "Turrets": {"Turret_1T1": {"have": True, "level": 2, "cards": 7}},
    "Spells": {"items": {}, "active": ""},
    "LevelOption": {"level": [True, False], "stars": [3, 0]},
})


@pytest.fixture()
def fresh_db(tmp_path, monkeypatch):
    """Чистая sqlite-база на тест + сброс глобального состояния chat_store."""
    monkeypatch.setenv("CHAT_SQLITE_PATH", str(tmp_path / "chat_history.db"))
    monkeypatch.setenv("CHAT_ALLOW_SQLITE", "1")  # игровые роуты шлюза иначе 503
    monkeypatch.delenv("CHAT_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    chat_store._SQLITE_CONN = None
    chat_store._PG_CONN = None
    chat_store._MODE = ""
    for name in dir(chat_store):
        if name.endswith("_READY"):
            obj = getattr(chat_store, name)
            try:
                obj.clear()
            except Exception:
                pass
    yield chat_store
    try:
        if chat_store._SQLITE_CONN is not None:
            chat_store._SQLITE_CONN.close()
    except Exception:
        pass
    chat_store._SQLITE_CONN = None
    chat_store._MODE = ""


def _seed_promo(code, gold=100, diamonds=5, cards=None, cosmetics="[]",
                expires=0, max_uses=0, active=1):
    chat_store._init_db()
    chat_store._ensure_promo_tables()
    chat_store._SQLITE_CONN.execute(
        "INSERT OR REPLACE INTO promo_codes"
        "(code,reward_gold,reward_diamonds,reward_cards,reward_cosmetics,"
        " expires_at,max_uses,uses_count,active) VALUES (?,?,?,?,?,?,?,?,?)",
        (code, gold, diamonds, json.dumps(cards or {}), cosmetics,
         expires, max_uses, 0, active),
    )
    chat_store._SQLITE_CONN.commit()


def _wallet_gold(uid):
    return rewards.snapshot(uid)["gold"]


# ---------------------------------------------------------------------------
# A. Валидатор прогресса: фаззинг и экстремальные значения
# ---------------------------------------------------------------------------

def _payload(money):
    return json.dumps({"Resources": {"money": money}})


@pytest.mark.parametrize("bad", [
    float("nan"), float("inf"), float("-inf"), 1e400, "100", True, None,
    [100], {"v": 100}, -1, -(10**15) - 1, 10**15 + 1, 10**400,
])
def test_resources_reject_poison_money(bad):
    clean, _reason = normalize_progress_payload(_payload(bad))
    assert clean is None, f"money={bad!r} обязан отклоняться"


def test_resources_money_boundaries():
    clean, _ = normalize_progress_payload(_payload(0))
    assert clean["Resources"]["money"] == 0
    clean, _ = normalize_progress_payload(_payload(10**15))
    assert clean["Resources"]["money"] == 10**15
    # Целочисленный float допустим и нормализуется в int.
    clean, _ = normalize_progress_payload(_payload(5.0))
    assert clean["Resources"]["money"] == 5
    assert isinstance(clean["Resources"]["money"], int)
    clean, _ = normalize_progress_payload(_payload(5.5))
    assert clean is None


def test_nan_literal_in_raw_json():
    clean, _ = normalize_progress_payload('{"Resources":{"money":NaN}}')
    assert clean is None
    clean, _ = normalize_progress_payload('{"Resources":{"money":Infinity}}')
    assert clean is None


def test_turret_fields_bounds():
    def turret(rec):
        return json.dumps({"Turrets": {"Turret_1T1": rec}})

    for bad_rec in ({"level": 10}, {"level": -1}, {"level": "2"},
                    {"mastery_lvl": 11}, {"cards": -1}, {"cards": 50_000_001},
                    {"have": 1}, {"have": "yes"}, {"level": True},
                    {"ability": [True, True, True, True]},
                    {"ability": [1, 0]}):
        clean, _ = normalize_progress_payload(turret(bad_rec))
        assert clean is None, f"record {bad_rec} обязан отклоняться"
    clean, _ = normalize_progress_payload(turret({"level": 9, "have": True}))
    assert clean is not None


def test_tower_id_spoofing():
    # Turret_21T1/Turret_22T1 — настоящие башни (test_tower_ranges_progress.py);
    # спуфингом остаются несуществующие и битые id.
    for tid in ("Turret_99T1", "Turret_0T1", "Turret_1T1 ", " Turret_1T1",
                "turret_1t1", "Turret_1T1';DROP TABLE player_progress;--"):
        payload = json.dumps({"Turrets": {tid: {"have": True}}})
        clean, _ = normalize_progress_payload(payload)
        assert clean is None, f"tower id {tid!r} обязан отклоняться"


def test_resource_key_attacks():
    for key in ("Money", "MONEY", "money;", "money'--", "1money", "_money",
                "m" * 65, "деньги"):
        payload = json.dumps({"Resources": {key: 5}})
        clean, _ = normalize_progress_payload(payload)
        assert clean is None, f"resource key {key!r} обязан отклоняться"
    many = json.dumps({"Resources": {f"res{i}": 1 for i in range(33)}})
    clean, _ = normalize_progress_payload(many)
    assert clean is None


def test_duplicate_keys_last_wins_consistently():
    # Валиден первый, мусорный второй — обязан отклониться (последний побеждает).
    clean, _ = normalize_progress_payload(
        '{"Resources":{"money":1,"money":"rich"}}')
    assert clean is None
    # Мусор первый, валидный второй — принимается со вторым значением,
    # и то, что сохраняется, совпадает с принятым (нет рассинхрона).
    clean, _ = normalize_progress_payload(
        '{"Resources":{"money":"rich","money":777}}')
    assert clean is not None and clean["Resources"]["money"] == 777


def test_deep_nesting_does_not_crash_validator():
    payload = '{"Resources":{"money":0},"x":' + "[" * 5000 + "]" * 5000 + "}"
    clean, _reason = normalize_progress_payload(payload)  # must not raise
    # Неизвестный ключ верхнего уровня whitelist отбрасывает — глубина безвредна.
    assert clean is not None and "x" not in clean
    # Внутри bounded-copy поля глубина ограничена и отклоняется.
    deep = '{"Promotion":{"campaign_medal_levels":' + "[" * 50 + "]" * 50 + "}}"
    clean, _ = normalize_progress_payload(deep)
    assert clean is None


def test_lone_surrogate_in_payload_rejected_not_raised():
    payload = '{"Promotion":{"campaign_medal_levels":{"\\ud800":{"x":1}}}}'
    clean, _reason = normalize_progress_payload(payload)  # must not raise
    assert clean is None


def test_only_local_keys_rejected():
    clean, reason = normalize_progress_payload('{"Settings":{"a":1}}')
    assert clean is None and reason == "no_syncable_progress"


def test_oversized_payload_rejected_fast():
    payload = '{"Resources":{"money":0},"pad":"' + "x" * 6_000_000 + '"}'
    clean, reason = normalize_progress_payload(payload)
    assert clean is None and reason == "payload_too_large"


def test_bounded_copy_depth_and_text_limits():
    deep = {"Promotion": {"campaign_medal_levels": {"a": {"b": {"c": {"d": {"e": {
        "f": {"g": {"h": {"i": {"j": {"k": [1]}}}}}}}}}}}}}
    clean, _ = normalize_progress_payload(json.dumps(deep))
    assert clean is None
    long_text = {"Promotion": {"campaign_medal_levels": {"a": "y" * 600}}}
    clean, _ = normalize_progress_payload(json.dumps(long_text))
    assert clean is None


def test_selected_skin_without_ownership_characterization():
    # Известное ограничение модели доверия: снимок клиента — не авторитетная
    # экономика (см. docstring progress_validation). Сервер принимает
    # selected без owned; читер может также подделать сам owned, поэтому
    # перекрёстная проверка selected⊆owned атаку не закрывает, а рискует
    # отклонить легитимные снимки. Тест фиксирует текущее поведение, чтобы
    # изменение модели было осознанным.
    payload = json.dumps({"Skins": {"owned": {}, "selected": {"Turret_20T1": "xp2"}}})
    clean, _ = normalize_progress_payload(payload)
    assert clean is not None


def test_normalize_never_raises_on_mutation_fuzz():
    rng = random.Random(20261227)
    base = VALID.encode()
    for _ in range(400):
        mutated = bytearray(base)
        for _i in range(rng.randint(1, 12)):
            mutated[rng.randrange(len(mutated))] = rng.randrange(256)
        try:
            result = normalize_progress_payload(mutated.decode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001 - именно это мы и ловим
            raise AssertionError(f"normalize raised {exc!r} on {bytes(mutated)!r}")
        assert isinstance(result, tuple) and len(result) == 2


# ---------------------------------------------------------------------------
# B. progress_put / progress_get под атакой
# ---------------------------------------------------------------------------

def test_progress_put_rejects_bad_revision_types(fresh_db):
    for rev in (-1, "1", True, 1.5, None):
        res = chat_store.progress_put("u_rev", VALID, device_id="d", revision=rev)
        assert res.get("ok") is False, f"revision={rev!r}: {res}"


def test_progress_put_surrogate_device_id(fresh_db):
    # Суррогаты в device_id роняли запрос UnicodeEncodeError на бинде sqlite.
    res = chat_store.progress_put("u_dev", VALID, device_id="\ud800phone", revision=0)
    assert res.get("ok") is True, res


def test_progress_put_surrogate_uid(fresh_db):
    res = chat_store.progress_put("\ud800uid", VALID, device_id="d", revision=0)
    assert res.get("ok") is True, res


def test_progress_put_poison_payload_keeps_stored(fresh_db):
    put = chat_store.progress_put("u_keep", VALID, device_id="d", revision=0)
    assert put.get("ok") is True
    poison = json.dumps({"Resources": {"money": -666}})
    bad = chat_store.progress_put("u_keep", poison, device_id="d", revision=1)
    assert bad.get("ok") is False
    got = chat_store.progress_get("u_keep")
    assert json.loads(got["payload"])["Resources"]["money"] == 500


def test_progress_concurrent_same_revision_only_one_wins(fresh_db):
    results = []

    def worker():
        results.append(chat_store.progress_put(
            "u_race", VALID, device_id="d", revision=0).get("ok"))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 1, results


def test_progress_get_unknown_uid(fresh_db):
    got = chat_store.progress_get("no_such_user_xyz")
    assert not got.get("payload")


# ---------------------------------------------------------------------------
# C. Промокоды: двойная активация, гонки, SQLi, кросс-эндпоинт
# ---------------------------------------------------------------------------

def test_promo_rewards_double_redeem_credits_once(fresh_db):
    _seed_promo("GOLD100", gold=250, cards={"Turret_1T1": 3})
    ok, _r, receipt = rewards.redeem("promo_user", "gold100")  # lowercase ok
    assert ok and receipt["gold"] == 250
    assert _wallet_gold("promo_user") == 250
    ok2, _r2, receipt2 = rewards.redeem("promo_user", " GOLD100 ")
    assert ok2 and receipt2.get("already_redeemed") is True
    assert _wallet_gold("promo_user") == 250  # НЕ удвоилось


def test_promo_rewards_concurrent_redeem_credits_once(fresh_db):
    _seed_promo("RACE777", gold=100)
    outcomes = []

    def worker():
        outcomes.append(rewards.redeem("race_user", "RACE777")[0])

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(outcomes)
    assert _wallet_gold("race_user") == 100


def test_promo_max_uses_and_expiry_and_inactive(fresh_db):
    _seed_promo("ONEONLY", max_uses=1)
    assert rewards.redeem("user_a", "ONEONLY")[0] is True
    ok, reason, _ = rewards.redeem("user_b", "ONEONLY")
    assert not ok and reason == "limit_reached"

    _seed_promo("OLDCODE", expires=int(time.time()) - 10)
    ok, reason, _ = rewards.redeem("user_a", "OLDCODE")
    assert not ok and reason == "expired"

    _seed_promo("OFFCODE", active=0)
    ok, reason, _ = rewards.redeem("user_a", "OFFCODE")
    assert not ok and reason == "inactive"

    ok, reason, _ = rewards.redeem("user_a", "NOSUCH1")
    assert not ok and reason == "not_found"


def test_promo_code_and_uid_attacks(fresh_db):
    _seed_promo("GOOD1")
    for bad_code in ("", "  ", "AB", "A" * 16, "AB CD", "'; DROP TABLE promo_codes;--",
                     "' OR '1'='1", "GOOD1\nGOOD1", "💥CODE1"):
        ok, reason, _ = rewards.redeem("atk_user", bad_code)
        assert not ok and reason == "invalid_request", (bad_code, reason)
    for bad_uid in ("", "   ", "u" * 129):
        ok, reason, _ = rewards.redeem(bad_uid, "GOOD1")
        assert not ok and reason == "invalid_request", (bad_uid, reason)
    # Таблица цела и хороший код всё ещё работает после всех атак.
    assert rewards.redeem("atk_user", "GOOD1")[0] is True


def test_promo_cosmetic_format_validation(fresh_db):
    # Любой промо-скин в формате skin:Turret_NT1:promo_<имя> допустим без
    # правок сервера; прочие косметики отклоняются (invalid_reward).
    _seed_promo("LYRE2027", cosmetics=json.dumps(["skin:Turret_19T1:promo_lyre"]))
    ok, _r, receipt = rewards.redeem("user_lyre", "LYRE2027")
    assert ok is True
    assert receipt["skins"] == ["skin:Turret_19T1:promo_lyre"]
    assert rewards.snapshot("user_lyre")["skins"] == ["skin:Turret_19T1:promo_lyre"]
    _seed_promo("BADSKIN1", cosmetics=json.dumps(["skin:Turret_19T1:xp1"]))
    ok, reason, _ = rewards.redeem("user_bad", "BADSKIN1")
    assert ok is False and reason == "invalid_reward"
    _seed_promo("DUPESKIN", cosmetics=json.dumps(
        ["skin:Turret_2T1:promo_star_bunny", "skin:Turret_2T1:promo_star_bunny"]))
    ok, reason, _ = rewards.redeem("user_dup", "DUPESKIN")
    assert ok is False and reason == "invalid_reward"


OP1 = "op-" + "a" * 20
OP2 = "op-" + "b" * 20
OP3 = "op-" + "c" * 20


def _seed_waves():
    econ._ensure()
    chat_store._SQLITE_CONN.execute(
        "INSERT OR REPLACE INTO economy_waves(level,waves) VALUES (1,10)")
    chat_store._SQLITE_CONN.commit()


def test_economy_register_twice_no_extra_gold(fresh_db):
    econ.register("eco_user")
    econ.register("eco_user")
    assert econ.snapshot("eco_user")["gold"] == 500


def test_economy_concurrent_register_credits_once(fresh_db):
    def worker():
        econ.register("eco_race")

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert econ.snapshot("eco_race")["gold"] == 500


def test_economy_snapshot_unregistered_is_clean_error(fresh_db):
    with pytest.raises(econ.EconomyError):
        econ.snapshot("ghost_user")


def test_battle_finish_happy_then_replay_pays_once(fresh_db):
    _seed_waves()
    econ.register("btl_user")
    gold0 = econ.snapshot("btl_user")["gold"]
    start = int(time.time())
    econ.battle_start("btl_user", 1, start, OP1)
    result = econ.battle_finish("btl_user", 1, 3, 10_000, 10, OP2,
                                now=start + 120)
    assert result["ok"] and result["first_clear"] is True
    gold1 = econ.snapshot("btl_user")["gold"]
    assert gold1 > gold0
    # Повтор той же операции — тот же результат, золото не начисляется вновь.
    replay = econ.battle_finish("btl_user", 1, 3, 10_000, 10, OP2,
                                now=start + 120)
    assert replay == result
    assert econ.snapshot("btl_user")["gold"] == gold1


def test_battle_finish_same_op_different_payload_conflict(fresh_db):
    _seed_waves()
    econ.register("btl_user2")
    start = int(time.time())
    econ.battle_start("btl_user2", 1, start, OP1)
    econ.battle_finish("btl_user2", 1, 3, 10_000, 10, OP2, now=start + 120)
    with pytest.raises(econ.EconomyError) as exc:
        econ.battle_finish("btl_user2", 1, 1, 10_000, 10, OP2, now=start + 120)
    assert "conflict" in str(exc.value)


@pytest.mark.parametrize("field,value", [
    ("stars", 999), ("stars", -1), ("stars", "3"), ("stars", 2.5),
    ("level", 0), ("level", 51), ("level", "1"),
    ("score", -100), ("score", 10**8), ("score", "10000"),
    ("waves", -1), ("waves", 201), ("waves", "10"),
])
def test_battle_finish_rejects_poison_fields(fresh_db, field, value):
    _seed_waves()
    econ.register("btl_poison")
    start = int(time.time())
    econ.battle_start("btl_poison", 1, start, OP1)
    args = {"level": 1, "stars": 3, "score": 10_000, "waves": 10}
    args[field] = value
    with pytest.raises(econ.EconomyError):
        econ.battle_finish("btl_poison", args["level"], args["stars"],
                           args["score"], args["waves"], OP2, now=start + 120)


@pytest.mark.parametrize("bad_op", [None, 123, 1.5, {"x": 1}, ["a"], "short",
                                    "bad op with spaces!!", "o" * 81, True])
def test_economy_rejects_bad_operation_ids(fresh_db, bad_op):
    _seed_waves()
    econ.register("btl_op")
    start = int(time.time())
    with pytest.raises(econ.EconomyError):
        econ.battle_start("btl_op", 1, start, bad_op)


def test_battle_finish_without_start_rejected(fresh_db):
    _seed_waves()
    econ.register("btl_nostart")
    with pytest.raises(econ.EconomyError) as exc:
        econ.battle_finish("btl_nostart", 1, 3, 10_000, 10, OP1,
                           now=int(time.time()) + 120)
    assert "battle_not_started" in str(exc.value)


def test_battle_finish_implausible_claims(fresh_db):
    _seed_waves()
    econ.register("btl_impl")
    start = int(time.time())
    # Заявить 3 звезды при половине волн — implausible_result.
    econ.battle_start("btl_impl", 1, start, OP1)
    with pytest.raises(econ.EconomyError):
        econ.battle_finish("btl_impl", 1, 3, 10_000, 5, OP2, now=start + 120)
    # Слишком быстрый финиш — battle_too_short.
    econ.battle_start("btl_impl", 1, start, OP3)
    with pytest.raises(econ.EconomyError):
        econ.battle_finish("btl_impl", 1, 3, 10_000, 10, OP2, now=start + 5)


def test_tower_main_and_exchange_attacks(fresh_db):
    econ.register("atk_eco")
    for bad_card in (None, 123, {"card": 1}, "Turret_99T1", "'; DROP TABLE economy_cards;--", ""):
        with pytest.raises(econ.EconomyError):
            econ.tower_main("atk_eco", bad_card, OP1)
    for bad_offer in (None, 42, {"offer": 1}, "no_such_offer", ""):
        with pytest.raises(econ.EconomyError):
            econ.exchange("atk_eco", bad_offer, OP1)
    # Таблицы живы, регистрация не пострадала.
    assert econ.snapshot("atk_eco")["gold"] == 500


def test_glory_claim_attacks(fresh_db):
    econ.register("glory_user")
    for bad_stage in (0, -1, 999, "1", None, True, 1.5):
        with pytest.raises(econ.EconomyError):
            econ.glory_claim("glory_user", bad_stage, 0, OP1)
    for bad_track in (-1, 2, "vip", None):
        with pytest.raises(econ.EconomyError):
            econ.glory_claim("glory_user", 1, bad_track, OP1)
    # Этап выше уровня — stage_locked (не краш).
    with pytest.raises(econ.EconomyError) as exc:
        econ.glory_claim("glory_user", glory_table.GLORY_STAGES, 0, OP1)
    assert "locked" in str(exc.value)


def test_glory_double_claim_blocked(fresh_db):
    econ.register("glory_user2")
    # Насильно даём максимум опыта, чтобы открыть все этапы.
    econ._ensure()
    chat_store._exec(
        "INSERT INTO economy_glory(uid,xp,migrated) VALUES (%s,%s,0) "
        "ON CONFLICT(uid) DO UPDATE SET xp=excluded.xp",
        ("glory_user2", 10**9))
    chat_store._commit()
    first = econ.glory_claim("glory_user2", 1, 0, OP1)
    assert first["ok"] is True
    with pytest.raises(econ.EconomyError) as exc:
        econ.glory_claim("glory_user2", 1, 0, OP2)
    assert "already" in str(exc.value)
    # Тот же op_id — реплей без повторной выдачи.
    replay = econ.glory_claim("glory_user2", 1, 0, OP1)
    assert replay["ok"] is True


def test_glory_table_extremes():
    low = glory_table.level_from_xp(0)
    high = glory_table.level_from_xp(10**18)
    assert low[0] >= 0 and high[0] <= glory_table.GLORY_STAGES
    # Отрицательный опыт не должен висеть/падать.
    neg = glory_table.level_from_xp(-10**6)
    assert neg[0] == low[0]


# ---------------------------------------------------------------------------
# E. Чат и профили под атакой
# ---------------------------------------------------------------------------

def test_chat_message_limits_and_self(fresh_db):
    with pytest.raises(ValueError):
        chat_store.send_message("u1", "u1", "привет")  # самому себе
    with pytest.raises(ValueError):
        chat_store.send_message("u1", "u2", "   ")  # пустое
    msg = chat_store.send_message("u1", "u2", "x" * 5000)
    assert len(msg["text"]) == chat_store.MAX_MESSAGE_LEN


def test_chat_surrogate_text_sanitized(fresh_db):
    # Суррогаты в тексте/нике роняли INSERT UnicodeEncodeError.
    msg = chat_store.send_message("u1s", "u2s", "hi \ud800 there", from_nick="\ud800nick")
    assert "\ud800" not in msg["text"]


def test_profile_upsert_surrogate_nick_sanitized(fresh_db):
    chat_store.profile_upsert("prof_sur", nick="\ud800abc")
    got = chat_store.profile_get("prof_sur")
    assert "\ud800" not in (got.get("nick") or "")


def test_profile_upsert_huge_avatar_ignored(fresh_db):
    # Огромный int не должен ронять sqlite OverflowError и не должен
    # записываться как avatar_id (валиден диапазон 1..500).
    chat_store.profile_upsert("prof_big", nick="Bob", avatar_id=10**30)
    got = chat_store.profile_get("prof_big")
    assert got.get("avatar_id") != 10**30
    assert (got.get("avatar_id") or 0) <= 500


def test_profile_find_by_code_sqli(fresh_db):
    chat_store.profile_upsert("prof_x", nick="Bob")
    got = chat_store.profile_find_by_code("' OR '1'='1' --")
    assert got == {} or got is None or not got.get("uid")
    # Таблица жива.
    assert chat_store.profile_get("prof_x").get("nick") == "Bob"


def test_friend_code_normalize_attacks():
    for weird in (None, 12345, ["x"], {"a": 1}, "\ud800code", "  ab  "):
        try:
            chat_store.normalize_friend_code(weird)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"normalize_friend_code({weird!r}) raised {exc!r}")


# ---------------------------------------------------------------------------
# F. HTTP-шлюз: битые типы не должны ронять dispatch_post
# ---------------------------------------------------------------------------

async def _verify_ok(token):
    return {"uid": "gw_user"}


async def _verify_empty(token):
    return {}


def _dispatch(path, payload, verify=_verify_ok, headers=None):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    hdrs = headers if headers is not None else {"authorization": "Bearer tok"}
    return asyncio.run(http_gateway.dispatch_post(path, hdrs, body, verify, chat_store))


def test_gateway_auth_attacks():
    status, _ = _dispatch("/api/progress/load", {}, headers={})
    assert status == 401
    status, _ = _dispatch("/api/progress/load", {}, headers={"authorization": "Bearer"})
    assert status == 401
    status, _ = _dispatch("/api/progress/load", {}, headers={"authorization": "Token abc"})
    assert status == 401
    status, _ = _dispatch("/api/progress/load", {}, verify=_verify_empty)
    assert status == 401


def test_gateway_unknown_route_and_bad_json():
    status, _ = _dispatch("/api/nope", {})
    assert status == 404
    status, _ = _dispatch("/api/progress/load", b"not json at all")
    assert status == 400
    status, _ = _dispatch("/api/progress/load", b"[1,2,3]")
    assert status == 400
    status, _ = _dispatch("/api/progress/load", b"")
    assert status == 400


def test_gateway_profile_save_type_poison(fresh_db):
    # avatar_id строкой ронял dispatch_post ValueError'ом наружу.
    status, body = _dispatch("/api/profile/save",
                             {"nick": "Bob", "avatar_id": "abc"})
    assert status == 400 and body.get("ok") is False
    status, body = _dispatch("/api/profile/save",
                             {"nick": "Bob", "rating": "abc"})
    assert status == 400 and body.get("ok") is False
    status, body = _dispatch("/api/profile/save",
                             {"nick": "Bob", "avatar_id": 10**400})
    assert status == 200 and body.get("ok") is True  # вне диапазона — игнорируется


def test_gateway_profile_top_limit_poison(fresh_db):
    status, _body = _dispatch("/api/profile/top", {"limit": "abc"})
    assert status == 400
    status, body = _dispatch("/api/profile/top", {"limit": -50})
    assert status == 200 and body.get("ok") is True


def test_gateway_profile_batch_uids(fresh_db):
    # Баг «data.get('uids') is list» делал батч недостижимым.
    chat_store.profile_upsert("batch_a", nick="Ann")
    chat_store.profile_upsert("batch_b", nick="Ben")
    status, body = _dispatch("/api/profile/get", {"uids": ["batch_a", "batch_b"]})
    assert status == 200 and body.get("ok") is True
    items = body.get("items") or []
    nicks = {item.get("nick") for item in items}
    assert {"Ann", "Ben"} <= nicks, body


def test_gateway_progress_save_poison(fresh_db):
    status, body = _dispatch("/api/progress/save",
                             {"payload": VALID, "revision": "1"})
    assert status == 400
    status, body = _dispatch("/api/progress/save",
                             {"payload": 12345, "revision": 0})
    assert status == 400
    status, body = _dispatch("/api/progress/save",
                             {"payload": VALID, "revision": True})
    assert status == 400
    # Суррогат в device_id — после фикса аккуратный 200, а не падение.
    status, body = _dispatch("/api/progress/save",
                             {"payload": VALID, "revision": 0,
                              "device_id": "\ud800phone"})
    assert status == 200, body


def test_gateway_promo_requires_postgres_gracefully(fresh_db):
    _seed_promo("GWCODE1")
    status, body = _dispatch("/api/promo/redeem", {"code": "GWCODE1"})
    # В sqlite-режиме шлюз честно отвечает 503, а не падает и не выдаёт награду.
    assert status == 503 and body.get("ok") is False
    status, body = _dispatch("/api/promo/redeem", {"code": 123})
    assert status == 400
    status, body = _dispatch("/api/promo/redeem", {"code": "   "})
    assert status == 400


def test_gateway_economy_disabled_by_default(fresh_db):
    status, body = _dispatch("/api/economy/battle/finish",
                             {"level": 1, "stars": 3, "score": 1, "waves": 1,
                              "op_id": OP1})
    assert status == 503 and body.get("error") == "economy_unavailable"


def test_gateway_economy_enabled_bad_op_types(fresh_db, monkeypatch):
    monkeypatch.setenv("EXPERIMENTAL_SERVER_ECONOMY", "1")
    _seed_waves()
    status, body = _dispatch("/api/economy/battle/finish",
                             {"level": 1, "stars": 3, "score": 99999,
                              "waves": 10, "op_id": {"evil": True}})
    assert status == 400 and body.get("ok") is False
    status, body = _dispatch("/api/economy/battle/finish",
                             {"level": "1", "stars": 3, "score": 99999,
                              "waves": 10, "op_id": OP1})
    assert status == 400 and body.get("ok") is False


def test_gateway_clan_create_sqli_name(fresh_db, monkeypatch):
    monkeypatch.setenv("EXPERIMENTAL_SERVER_ECONOMY", "1")
    status, body = _dispatch("/api/clan/create", {
        "nick": "Bob", "name": "x'); DROP TABLE clans;--", "op_id": OP1})
    # Либо клан создан с санитизированным именем, либо чистый EconomyError.
    # Главное — без падения dispatch и без разрушения таблиц.
    assert status in (200, 400)
    status2, _ = _dispatch("/api/clan/search", {"q": "' OR '1'='1"})
    assert status2 == 200
