"""One-time admin provisioning, never exposed via the HTTP API.

Default is dry-run. Usage: CHAT_DATABASE_URL=... python provision_promo.py --apply
Does not reset usage count and rejects an existing conflicting configuration.
End is exclusive: midnight 1 January 2028 in Krasnoyarsk (UTC+07).
"""
import argparse
from datetime import datetime, timezone, timedelta
import chat_store as db
import server_rewards

CODE='BUNNYHUG2027'
EXPIRY=int(datetime(2028,1,1,tzinfo=timezone(timedelta(hours=7))).timestamp())
COSMETICS='["'+server_rewards.SKIN+'"]'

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
                import json
                if int(row[0])!=500 or int(row[1])!=20 or json.loads(row[2])!={} or json.loads(row[3])!=[server_rewards.SKIN] or int(row[4])!=EXPIRY or int(row[5])!=100 or not row[6]:
                    raise RuntimeError('existing_code_configuration_conflict')
                conn.commit()
                return {'created':False,'uses_count':int(row[7])}
            db._exec('INSERT INTO promo_codes(code,reward_gold,reward_diamonds,reward_cards,reward_cosmetics,expires_at,max_uses,uses_count,active) VALUES (%s,500,20,%s,%s,%s,100,0,%s)',(CODE,'{}',COSMETICS,EXPIRY,True))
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
        print('Dry-run only:',CODE,'500 gold, 20 diamonds, exclusive skin, max 100, expires 2028-01-01 00:00 UTC+07')
    elif not db._pg_dsn():
        raise SystemExit('Refusing to provision without an explicitly configured PostgreSQL DSN')
    else:
        print(provision())
