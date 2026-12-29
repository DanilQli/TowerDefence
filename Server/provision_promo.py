"""One-time admin provisioning, never exposed via the HTTP API.

Default is dry-run. Usage: CHAT_DATABASE_URL=... python provision_promo.py --apply
Does not reset usage count and rejects an existing conflicting configuration.
End is exclusive: midnight 1 January 2028 in Krasnoyarsk (UTC+07).
"""
import argparse
import json
from datetime import datetime, timezone, timedelta
import chat_store as db
import server_rewards

CODE='BUNNYHUG2027'
EXPIRY=int(datetime(2028,1,1,tzinfo=timezone(timedelta(hours=7))).timestamp())
COSMETICS=json.dumps([server_rewards.SKIN,'skin:Turret_17T1:promo_abyss_eye','skin:Turret_19T1:promo_lyre'],separators=(',',':'))
# Тестовый код для новых игроков: скин, 5000 монет, 999 алмазов,
# 20 копий каждой из 20 башен и каждого из 25 заклинаний.
GOLD=5000
DIAMONDS=999
CARDS=json.dumps({**{f'Turret_{i}T1': 20 for i in range(1, 21)}, **{f'spell_{i}': 20 for i in range(1, 26)}}, separators=(',', ':'))
MAX_USES=0  # 0 = без ограничения: тестовый код нужен каждому новому игроку

def provision():
    with db._LOCK:
        server_rewards._ensure()
        conn=db._PG_CONN if db._MODE=='postgres' else db._SQLITE_CONN
        pg=db._MODE=='postgres'
        if pg:conn.autocommit=False
        else:conn.execute('BEGIN IMMEDIATE')
        try:
            row=db._exec('SELECT reward_gold,reward_diamonds,reward_cards,reward_cosmetics,expires_at,max_uses,active,uses_count FROM promo_codes WHERE code=%s'+(' FOR UPDATE' if pg else ''),(CODE,),'one')
            if row:
                if int(row[0])!=GOLD or int(row[1])!=DIAMONDS or json.loads(row[2])!=json.loads(CARDS) or json.loads(row[3])!=json.loads(COSMETICS) or int(row[4])!=EXPIRY or int(row[5])!=MAX_USES or not row[6]:
                    raise RuntimeError('existing_code_configuration_conflict')
                conn.commit()
                return {'created':False,'uses_count':int(row[7])}
            db._exec('INSERT INTO promo_codes(code,reward_gold,reward_diamonds,reward_cards,reward_cosmetics,expires_at,max_uses,uses_count,active) VALUES (%s,%s,%s,%s,%s,%s,%s,0,%s)',(CODE,GOLD,DIAMONDS,CARDS,COSMETICS,EXPIRY,MAX_USES,True))
            conn.commit()
            return {'created':True,'uses_count':0}
        except BaseException:
            conn.rollback();raise
        finally:
            if pg:conn.autocommit=True

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    if not args.apply:
        print('Dry-run only:',CODE,GOLD,'gold,',DIAMONDS,'diamonds, cosmetics:',COSMETICS,', max_uses:',MAX_USES,', expires 2028-01-01 00:00 UTC+07')
    elif not db._pg_dsn():
        raise SystemExit('Refusing to provision without an explicitly configured PostgreSQL DSN')
    else:
        print(provision())
