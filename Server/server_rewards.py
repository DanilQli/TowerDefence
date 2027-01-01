"""Durable, transactional reward receipts for authenticated promo redemption.

Runs on the same DB/connection as chat_store. Never populate from a client save.
Redemption, currency and exclusive ownership commit together; retries return the
original receipt without another grant, including after expiry or a lost reply.
This module is NOT the full authoritative game economy.
"""
import json
import re
import time
import chat_store as db
from server_log import slog

SKIN = 'skin:Turret_2T1:promo_star_bunny'
CODE_RE = re.compile(r'^[A-Z0-9_-]{3,15}$')
# Награда «карты» — словарь card_id -> количество. card_id это `Turret_NT1`
# (башня) или `spell_N` (заклинание) — те же ключи, что в сейве клиента.
CARD_KEY_RE = re.compile(r'^(Turret_([1-9]|1[0-9]|2[0-9])T1|spell_([1-9]|1[0-9]|2[0-5]))$')
# Промо-скины: `skin:Turret_NT1:promo_<имя>` — ключи каталога клиента.
# Валидация по формату (как CARD_KEY_RE выше): новый промо-скин не требует
# правок сервера, достаточно строки в promo_codes. SKIN — лишь тестовый
# пример для provision_promo.py, а не единственно допустимый id.
SKIN_KEY_RE = re.compile(r'^skin:Turret_([1-9]|1[0-9]|2[0-9])T1:promo_[a-z0-9_]+$')
MAX_CARD_KINDS = 120
MAX_CARD_AMOUNT = 1000

def _ensure():
    db._init_db()
    db._ensure_promo_tables()
    if db._pg_dsn() and db._MODE != 'postgres':
        raise RuntimeError('database_unavailable')
    db._exec('CREATE TABLE IF NOT EXISTS reward_wallets (uid TEXT PRIMARY KEY, gold BIGINT NOT NULL DEFAULT 0 CHECK (gold >= 0), diamonds BIGINT NOT NULL DEFAULT 0 CHECK (diamonds >= 0))')
    if db._MODE == 'postgres':
        db._exec('ALTER TABLE reward_wallets ADD COLUMN IF NOT EXISTS revision BIGINT NOT NULL DEFAULT 0')
        db._exec('ALTER TABLE reward_wallets ADD COLUMN IF NOT EXISTS tokens BIGINT NOT NULL DEFAULT 0 CHECK (tokens >= 0)')
        db._exec('ALTER TABLE reward_wallets ADD COLUMN IF NOT EXISTS critical_damage BIGINT NOT NULL DEFAULT 100 CHECK (critical_damage >= 100)')
    else:
        columns = {str(r[1]) for r in db._SQLITE_CONN.execute('PRAGMA table_info(reward_wallets)').fetchall()}
        if 'revision' not in columns:
            db._exec('ALTER TABLE reward_wallets ADD COLUMN revision INTEGER NOT NULL DEFAULT 0')
        if 'tokens' not in columns:
            db._exec('ALTER TABLE reward_wallets ADD COLUMN tokens INTEGER NOT NULL DEFAULT 0 CHECK (tokens >= 0)')
        if 'critical_damage' not in columns:
            db._exec('ALTER TABLE reward_wallets ADD COLUMN critical_damage INTEGER NOT NULL DEFAULT 100 CHECK (critical_damage >= 100)')
    db._exec('CREATE TABLE IF NOT EXISTS reward_skins (uid TEXT NOT NULL, skin TEXT NOT NULL, PRIMARY KEY (uid,skin))')
    db._exec('CREATE TABLE IF NOT EXISTS reward_receipts (code TEXT NOT NULL, uid TEXT NOT NULL, reward_json TEXT NOT NULL, PRIMARY KEY (code,uid))')
    # Карты из награды: серверный инвентарь. Таблица создаётся здесь (а не в
    # момент выдачи), чтобы при повторной активации не выполнять DDL внутри
    # транзакции и чтобы она существовала и в SQLite-режиме.
    db._exec('CREATE TABLE IF NOT EXISTS economy_cards (uid TEXT NOT NULL, card_id TEXT NOT NULL, unlocked INTEGER NOT NULL DEFAULT 0, amount BIGINT NOT NULL DEFAULT 0, level INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (uid,card_id))')
    db._commit()

def _normalize_reward_cards(raw):
    """reward_cards в promo_codes могли писать объектом {"Turret_1T1": 5}
    или списком ["Turret_1T1"] / [["Turret_1T1", 5]]. Список без количества —
    по одной карте на элемент, пустой список — карт нет. Дальше ключи и
    количества всё равно проходят строгую проверку CARD_KEY_RE/диапазона."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        out = {}
        for item in raw:
            if isinstance(item, str):
                out[item] = out.get(item, 0) + 1
            elif isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[0], str):
                amount = item[1]
                if isinstance(amount, bool) or not isinstance(amount, int):
                    raise ValueError('unsupported_reward')
                out[item[0]] = out.get(item[0], 0) + amount
            else:
                raise ValueError('unsupported_reward')
        return out
    raise ValueError('unsupported_reward')


def redeem(uid, code, now=None):
    uid = str(uid or '').strip()
    code = str(code or '').strip().upper()
    if not uid or len(uid)>128 or not CODE_RE.fullmatch(code):
        return False,'invalid_request',{}
    now = int(time.time() if now is None else now)
    with db._LOCK:
        _ensure()
        # На player_profiles.uid висят внешние ключи: строка профиля должна быть.
        # Делаем это под тем же локом, иначе в SQLite чужой INSERT остаётся
        # открытой транзакцией и BEGIN IMMEDIATE падает.
        try:
            db._ensure_profile_row(uid)
        except Exception as exc:
            slog("rewards", f"redeem L61: {exc}", "WARNING")
            slog("rewards", f"профиль не создан: {exc}", "ERROR")
        pg = db._MODE == 'postgres'
        conn = db._PG_CONN if pg else db._SQLITE_CONN
        if pg: conn.autocommit=False
        else: conn.execute('BEGIN IMMEDIATE')
        try:
            row = db._exec('SELECT reward_gold,reward_diamonds,reward_cards,reward_cosmetics,expires_at,max_uses,uses_count,active FROM promo_codes WHERE code=%s' + (' FOR UPDATE' if pg else ''),(code,),'one')
            if not row:
                conn.rollback(); return False,'not_found',{}
            receipt = db._exec('SELECT reward_json FROM reward_receipts WHERE code=%s AND uid=%s',(code,uid),'one')
            if receipt:
                # Повторная активация: отдаём тот же чек, но с пометкой. Без неё
                # клиент начислял карты ещё раз — кошелёк не менялся, а стопки
                # карт удваивались при каждом нажатии «Применить».
                result = json.loads(receipt[0])
                result['already_redeemed'] = True
                conn.commit()
                return True,'ok',result
            gold, diamonds, cards, cosmetics, expiry, limit, count, active = row
            if not active:
                conn.rollback(); return False,'inactive',{}
            if int(expiry or 0)>0 and now>=int(expiry):
                conn.rollback(); return False,'expired',{}
            if int(limit or 0)>0 and int(count)>=int(limit):
                conn.rollback(); return False,'limit_reached',{}
            try:
                cards = _normalize_reward_cards(json.loads(cards or '{}')); cosmetics = json.loads(cosmetics or '[]')
                if isinstance(cosmetics,str):
                    cosmetics = [cosmetics]
                if len(cards) > MAX_CARD_KINDS:
                    raise ValueError('unsupported_reward')
                clean_cards = {}
                for card_id, amount in cards.items():
                    if not CARD_KEY_RE.match(str(card_id)):
                        raise ValueError('unsupported_reward')
                    if isinstance(amount, bool) or not isinstance(amount, int):
                        raise ValueError('invalid_reward')
                    if not 0 <= int(amount) <= MAX_CARD_AMOUNT:
                        raise ValueError('invalid_reward')
                    if int(amount) > 0:
                        clean_cards[str(card_id)] = int(amount)
                cards = clean_cards
                if not isinstance(cosmetics,list) or any(not isinstance(x,str) or not SKIN_KEY_RE.match(x) for x in cosmetics) or len(cosmetics)!=len(set(cosmetics)):
                    raise ValueError('unsupported_reward')
                gold=int(gold); diamonds=int(diamonds)
                if not 0 <= gold <= 1000000 or not 0 <= diamonds <= 1000000: raise ValueError('invalid_reward')
            except (ValueError,TypeError):
                conn.rollback(); return False,'invalid_reward',{}
            # Existing legacy redemption has no durable receipt: do not grant twice.
            if db._exec('SELECT 1 FROM promo_redemptions WHERE code=%s AND uid=%s',(code,uid),'one'):
                conn.rollback(); return False,'legacy_redemption',{}
            receipt={'code':code,'gold':gold,'diamonds':diamonds,'skins':cosmetics,'cards':cards}
            db._exec('INSERT INTO reward_wallets(uid,gold,diamonds,revision) VALUES (%s,%s,%s,1) ON CONFLICT(uid) DO UPDATE SET gold=reward_wallets.gold+excluded.gold, diamonds=reward_wallets.diamonds+excluded.diamonds, revision=reward_wallets.revision+1',(uid,gold,diamonds))
            for skin in cosmetics:
                db._exec('INSERT INTO reward_skins(uid,skin) VALUES (%s,%s) ON CONFLICT(uid,skin) DO NOTHING',(uid,skin))
            # Карты кладём в серверный инвентарь: клиент показывает их из своего
            # сейва, но сервер обязан знать, что игрок их получил.
            for card_id, amount in cards.items():
                db._exec('INSERT INTO economy_cards(uid,card_id,unlocked,amount,level) VALUES (%s,%s,1,%s,0) '
                         'ON CONFLICT (uid,card_id) DO UPDATE SET amount=economy_cards.amount+excluded.amount, unlocked=1',
                         (uid, card_id, amount))
            db._exec('INSERT INTO promo_redemptions(code,uid,redeemed_at) VALUES (%s,%s,%s)',(code,uid,now))
            db._exec('INSERT INTO reward_receipts(code,uid,reward_json) VALUES (%s,%s,%s)',(code,uid,json.dumps(receipt,separators=(',',':'))))
            # uses_count — производное значение: пересчитываем из promo_redemptions.
            db._exec('UPDATE promo_codes SET uses_count=(SELECT COUNT(*) FROM promo_redemptions WHERE code=%s) WHERE code=%s',(code,code))
            conn.commit()
            return True,'ok',receipt
        except BaseException:
            conn.rollback(); raise
        finally:
            if pg: conn.autocommit=True

def snapshot(uid):
    uid=str(uid or '').strip()
    if not uid or len(uid)>128: raise ValueError('invalid_uid')
    with db._LOCK:
        _ensure()
        row=db._exec('SELECT gold,diamonds FROM reward_wallets WHERE uid=%s',(uid,),'one')
        skins=db._exec('SELECT skin FROM reward_skins WHERE uid=%s ORDER BY skin',(uid,),'all')
        return {'gold':int(row[0]) if row else 0,'diamonds':int(row[1]) if row else 0,'skins':[r[0] for r in skins]}
