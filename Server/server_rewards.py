"""Durable, transactional promo rewards (not yet exposed to game clients).

Runs on the same DB/connection as chat_store. Never populate from a client save.
Redemption, currency and exclusive ownership commit together; retries return the
original receipt without another grant, including after expiry or a lost reply.
This module is NOT the full authoritative game economy.
"""
import json
import re
import time
import chat_store as db

SKIN = 'skin:Turret_2T1:promo_star_bunny'
CODE_RE = re.compile(r'^[A-Z0-9_-]{3,15}$')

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
    db._commit()

def redeem(uid, code, now=None):
    uid = str(uid or '').strip()
    code = str(code or '').strip().upper()
    if not uid or len(uid)>128 or not CODE_RE.fullmatch(code):
        return False,'invalid_request',{}
    now = int(time.time() if now is None else now)
    with db._LOCK:
        _ensure()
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
                result = json.loads(receipt[0]); conn.commit()
                return True,'ok',result
            gold, diamonds, cards, cosmetics, expiry, limit, count, active = row
            if not active:
                conn.rollback(); return False,'inactive',{}
            if int(expiry or 0)>0 and now>=int(expiry):
                conn.rollback(); return False,'expired',{}
            if int(limit or 0)>0 and int(count)>=int(limit):
                conn.rollback(); return False,'limit_reached',{}
            try:
                cards = json.loads(cards or '{}'); cosmetics = json.loads(cosmetics or '[]')
                if not isinstance(cards,dict) or cards or not isinstance(cosmetics,list) or any(x != SKIN for x in cosmetics) or len(cosmetics)!=len(set(cosmetics)):
                    raise ValueError('unsupported_reward')
                gold=int(gold); diamonds=int(diamonds)
                if not 0 <= gold <= 1000000 or not 0 <= diamonds <= 1000000: raise ValueError('invalid_reward')
            except (ValueError,TypeError):
                conn.rollback(); return False,'invalid_reward',{}
            # Existing legacy redemption has no durable receipt: do not grant twice.
            if db._exec('SELECT 1 FROM promo_redemptions WHERE code=%s AND uid=%s',(code,uid),'one'):
                conn.rollback(); return False,'legacy_redemption',{}
            receipt={'code':code,'gold':gold,'diamonds':diamonds,'skins':cosmetics}
            db._exec('INSERT INTO reward_wallets(uid,gold,diamonds,revision) VALUES (%s,%s,%s,1) ON CONFLICT(uid) DO UPDATE SET gold=reward_wallets.gold+excluded.gold, diamonds=reward_wallets.diamonds+excluded.diamonds, revision=reward_wallets.revision+1',(uid,gold,diamonds))
            for skin in cosmetics:
                db._exec('INSERT INTO reward_skins(uid,skin) VALUES (%s,%s) ON CONFLICT(uid,skin) DO NOTHING',(uid,skin))
            db._exec('INSERT INTO promo_redemptions(code,uid,redeemed_at) VALUES (%s,%s,%s)',(code,uid,now))
            db._exec('INSERT INTO reward_receipts(code,uid,reward_json) VALUES (%s,%s,%s)',(code,uid,json.dumps(receipt,separators=(',',':'))))
            db._exec('UPDATE promo_codes SET uses_count=uses_count+1 WHERE code=%s',(code,))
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
