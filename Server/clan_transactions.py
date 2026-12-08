"""Atomic, idempotent clan economy using the same database as reward wallets.

INTEGRATION STATUS: no public route may accept trusted grants, level completion
or inventory values from clients. Accounts start empty. This module must not be
exposed until the game sends server-verified events and uses server balances.
"""
from contextlib import contextmanager
import hashlib
import json
import re
import time
import chat_store as db
import server_rewards

# Mirror of GameConstants.DATA_TOWER: the catalogue is keyed by the same
# Turret_N T1 ids and the same rarities the client shows in the shop.
# `Tests/server/test_tower_catalog.py` fails the build if the two drift apart.
RARITIES = {f'Turret_{n}T1': 'common' for n in (1,3,4,5,6,16,17,18)}
RARITIES.update({f'Turret_{n}T1': 'rare' for n in (2,7,8,14,19)})
RARITIES.update({f'Turret_{n}T1': 'epic' for n in (9,12,13,15)})
RARITIES.update({f'Turret_{n}T1': 'legendary' for n in (10,11,20)})  # 20 = Эхоархив
OP_RE = re.compile(r'^[A-Za-z0-9_-]{16,80}$')

class EconomyError(Exception): pass

def _uid(uid):
    if not isinstance(uid,str) or not uid.strip() or len(uid)>128: raise EconomyError('invalid_uid')
    return uid.strip()

def _ensure():
    server_rewards._ensure()
    db._ensure_clan_tables()
    db._exec('CREATE TABLE IF NOT EXISTS economy_players (uid TEXT PRIMARY KEY, campaign5 INTEGER NOT NULL DEFAULT 0 CHECK (campaign5 IN (0,1)))')
    db._exec('CREATE TABLE IF NOT EXISTS economy_cards (uid TEXT NOT NULL, card_id TEXT NOT NULL, unlocked INTEGER NOT NULL DEFAULT 0 CHECK (unlocked IN (0,1)), amount BIGINT NOT NULL DEFAULT 0 CHECK (amount >= 0), PRIMARY KEY (uid,card_id))')
    if db._MODE == 'postgres':
        db._exec('ALTER TABLE economy_cards ADD COLUMN IF NOT EXISTS level INTEGER NOT NULL DEFAULT 0 CHECK (level BETWEEN 0 AND 9)')
    else:
        columns={str(r[1]) for r in db._SQLITE_CONN.execute('PRAGMA table_info(economy_cards)').fetchall()}
        if 'level' not in columns:
            db._exec('ALTER TABLE economy_cards ADD COLUMN level INTEGER NOT NULL DEFAULT 0 CHECK (level BETWEEN 0 AND 9)')
    db._exec('CREATE TABLE IF NOT EXISTS economy_receipts (uid TEXT NOT NULL, op_id TEXT NOT NULL, fingerprint TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(uid,op_id))')
    db._exec('CREATE TABLE IF NOT EXISTS economy_card_bank (uid TEXT NOT NULL, rarity TEXT NOT NULL, amount BIGINT NOT NULL DEFAULT 0 CHECK (amount >= 0), PRIMARY KEY (uid,rarity))')
    db._exec('CREATE TABLE IF NOT EXISTS economy_campaign (uid TEXT NOT NULL, level INTEGER NOT NULL, stars INTEGER NOT NULL DEFAULT 0 CHECK (stars BETWEEN 0 AND 3), PRIMARY KEY(uid,level))')
    db._exec('CREATE TABLE IF NOT EXISTS economy_battles (uid TEXT NOT NULL, level INTEGER NOT NULL, started_at BIGINT NOT NULL, PRIMARY KEY(uid,level))')
    import waves as campaign_waves
    db._exec('CREATE TABLE IF NOT EXISTS economy_waves (level INTEGER PRIMARY KEY, waves INTEGER NOT NULL)')
    db._exec('CREATE TABLE IF NOT EXISTS exchange_limits (uid TEXT NOT NULL, offer_id TEXT NOT NULL, week BIGINT NOT NULL, count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(uid,offer_id,week))')
    campaign_waves.seed(db)
    db._commit()

def _ensure_profile(uid):
    """На player_profiles.uid висят внешние ключи: строка профиля нужна до
    записи в кошелёк, карты и чеки."""
    try:
        db._ensure_profile_row(uid)
    except Exception as exc:
        print(f"[econ] профиль не создан: {exc}")


@contextmanager
def _transaction():
    with db._LOCK:
        _ensure()
        conn=db._PG_CONN if db._MODE=='postgres' else db._SQLITE_CONN
        pg=db._MODE=='postgres'
        if pg: conn.autocommit=False
        else: conn.execute('BEGIN IMMEDIATE')
        try:
            if pg: db._exec('SELECT pg_advisory_xact_lock(%s)',(0x5444434C414E,),'one')
            yield
            conn.commit()
        except BaseException:
            conn.rollback(); raise
        finally:
            if pg: conn.autocommit=True

def _begin(uid,op_id,payload):
    _uid(uid)
    if not isinstance(op_id,str) or not OP_RE.fullmatch(op_id): raise EconomyError('invalid_operation')
    fingerprint=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
    row=db._exec('SELECT fingerprint,result FROM economy_receipts WHERE uid=%s AND op_id=%s',(uid,op_id),'one')
    if row:
        if row[0]!=fingerprint: raise EconomyError('operation_conflict')
        return fingerprint,json.loads(row[1])
    return fingerprint,None

def _finish(uid,op_id,fingerprint,result):
    db._exec('INSERT INTO economy_receipts(uid,op_id,fingerprint,result) VALUES (%s,%s,%s,%s)',(uid,op_id,fingerprint,json.dumps(result,separators=(',',':'))))
    return result

def register(uid):
    _ensure_profile(_uid(uid))
    uid=_uid(uid)
    with _transaction():
        existing=db._exec('SELECT 1 FROM economy_players WHERE uid=%s',(uid,),'one')
        if not existing:
            db._exec('INSERT INTO economy_players(uid,campaign5) VALUES (%s,0)',(uid,))
            # The original fresh game starts with 500 gold and four towers.
            db._exec('INSERT INTO reward_wallets(uid,gold,diamonds,revision) VALUES (%s,500,0,1) ON CONFLICT(uid) DO UPDATE SET gold=reward_wallets.gold+500,revision=reward_wallets.revision+1',(uid,))
            for n in range(1,5):
                db._exec('INSERT INTO economy_cards(uid,card_id,unlocked,amount) VALUES (%s,%s,1,0) ON CONFLICT(uid,card_id) DO NOTHING',(uid,f'Turret_{n}T1'))
        return _snapshot(uid)

def _snapshot(uid):
    row=db._exec('SELECT campaign5 FROM economy_players WHERE uid=%s',(uid,),'one')
    if not row: raise EconomyError('account_not_registered')
    wallet=db._exec('SELECT gold,diamonds,revision,tokens,critical_damage FROM reward_wallets WHERE uid=%s' + (' FOR UPDATE' if db._MODE=='postgres' else ''),(uid,),'one')
    cards=db._exec('SELECT card_id,unlocked,amount,level FROM economy_cards WHERE uid=%s ORDER BY card_id',(uid,),'all')
    skins=db._exec('SELECT skin FROM reward_skins WHERE uid=%s ORDER BY skin',(uid,),'all')
    bank=db._exec('SELECT rarity,amount FROM economy_card_bank WHERE uid=%s ORDER BY rarity',(uid,),'all')
    progress=db._exec('SELECT level,stars FROM economy_campaign WHERE uid=%s ORDER BY level',(uid,),'all')
    return {'gold':int(wallet[0]),'diamonds':int(wallet[1]),'revision':int(wallet[2]),'tokens':int(wallet[3]),'critical_damage':int(wallet[4]),'campaign5':bool(row[0]),'cards':{r[0]:{'unlocked':bool(r[1]),'amount':int(r[2]),'level':int(r[3])} for r in cards},'skins':[r[0] for r in skins],'card_bank':{r[0]:int(r[1]) for r in bank},'campaign':{str(int(r[0])):int(r[1]) for r in progress}}

def snapshot(uid):
    uid=_uid(uid)
    with _transaction(): return _snapshot(uid)

def create(uid,nick,name,op_id,profile=None):
    """Создание клана: 100 алмазов, 5-й уровень кампании, витрина из формы.

    profile — description/emblem/type/required_trophies/region из экрана
    «Создать». Все значения нормализуются общей таблицей чата (chat_store),
    поэтому клиент не может записать в базу произвольный тип клана.
    """
    _ensure_profile(_uid(uid))
    uid=_uid(uid)
    if not isinstance(name,str) or not 3<=len(name.strip())<=24 or not isinstance(nick,str) or len(nick)>32: raise EconomyError('invalid_name')
    name=' '.join(name.split()); nick=nick.strip() or 'Player'
    profile = profile if isinstance(profile,dict) else {}
    description = db._clan_norm_text(profile.get('description'), db.CLAN_DESC_MAX)
    emblem = db._clan_norm_emblem(profile.get('emblem'))
    clan_type = db._clan_norm_type(profile.get('type', profile.get('clan_type')))
    region = db._clan_norm_region(profile.get('region'))
    required = db._clan_norm_trophies(profile.get('required_trophies'))
    with _transaction():
        fp,replay=_begin(uid,op_id,{'action':'create','name':name,'nick':nick,'profile':profile})
        if replay is not None: return replay
        acc=_snapshot(uid)
        if not acc['campaign5']: raise EconomyError('campaign_required')
        if acc['diamonds']<100: raise EconomyError('insufficient_diamonds')
        if db._exec('SELECT 1 FROM clan_members WHERE uid=%s',(uid,),'one'): raise EconomyError('already_in_clan')
        if db._exec('SELECT 1 FROM clans WHERE LOWER(name)=LOWER(%s)',(name,),'one'): raise EconomyError('name_taken')
        now=int(time.time())
        columns='(name,owner_uid,created_at,description,emblem,clan_type,required_trophies,region)'
        values=(name,uid,now,description,emblem,clan_type,required,region)
        if db._MODE=='postgres':
            cid=int(db._exec('INSERT INTO clans'+columns+' VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id',values,'one')[0])
        else:
            db._exec('INSERT INTO clans'+columns+' VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',values)
            cid=int(db._exec('SELECT last_insert_rowid()',(),'one')[0])
        db._exec("INSERT INTO clan_members(clan_id,uid,nick,role,joined_at,trophies,last_seen) VALUES (%s,%s,%s,'owner',%s,0,%s)",(cid,uid,nick,now,now))
        # Игрок мог быть приглашён в чужие кланы — эти приглашения больше не нужны.
        db._exec('DELETE FROM clan_invites WHERE uid=%s',(uid,))
        db._exec('DELETE FROM clan_requests WHERE uid=%s',(uid,))
        # Код приглашения и плашка «клан создан» — те же, что в chat_store.clan_create.
        for _ in range(8):
            code = db._clan_code_new()
            if db._clan_code_is_free(code):
                db._clan_code_store(cid, code)
                break
        db._clan_event(cid, 'create', nick, '', uid)
        db._exec('UPDATE reward_wallets SET diamonds=diamonds-100, revision=revision+1 WHERE uid=%s',(uid,))
        return _finish(uid,op_id,fp,{'ok':True,'clan_id':cid,'diamonds':acc['diamonds']-100})

def request_card(uid,nick,card_id,op_id,now=None):
    _ensure_profile(_uid(uid))
    uid=_uid(uid)
    if not isinstance(nick,str) or len(nick)>32 or card_id not in RARITIES or RARITIES[card_id] not in ('common','rare'): raise EconomyError('invalid_card')
    nick=nick.strip() or 'Player';now=int(time.time() if now is None else now)
    with _transaction():
        fp,replay=_begin(uid,op_id,{'action':'request','card_id':card_id,'nick':nick})
        if replay is not None:return replay
        member=db._exec('SELECT clan_id FROM clan_members WHERE uid=%s',(uid,),'one')
        if not member: raise EconomyError('not_in_clan')
        card=db._exec('SELECT unlocked FROM economy_cards WHERE uid=%s AND card_id=%s',(uid,card_id),'one')
        if not card or not card[0]: raise EconomyError('card_locked')
        last=db._exec('SELECT created_at FROM clan_card_requests WHERE uid=%s ORDER BY created_at DESC LIMIT 1',(uid,),'one')
        if last and now-int(last[0])<8*3600: raise EconomyError('cooldown')
        rarity=RARITIES[card_id];amount=4 if rarity=='rare' else 10
        sql='INSERT INTO clan_card_requests(clan_id,uid,nick,card_id,rarity,amount_got,amount_max,created_at) VALUES (%s,%s,%s,%s,%s,0,%s,%s)'
        args=(int(member[0]),uid,nick,card_id,rarity,amount,now)
        if db._MODE=='postgres': rid=int(db._exec(sql+' RETURNING id',args,'one')[0])
        else:
            db._exec(sql,args);rid=int(db._exec('SELECT last_insert_rowid()',(),'one')[0])
        return _finish(uid,op_id,fp,{'ok':True,'request_id':rid,'max':amount,'rarity':rarity})

def donate(uid,request_id,op_id):
    """Отдать одну карту по заявке клана.

    Клиент присылает только request_id: и карту, и количество, и получателя
    сервер берёт из базы. Больше CLAN_DONOR_LIMIT_PER_REQUEST карт в одну
    заявку один участник отдать не может.
    """
    _ensure_profile(_uid(uid))
    uid=_uid(uid)
    if type(request_id) is not int or request_id<=0 or request_id>=2**31: raise EconomyError('invalid_request')
    limit = db.CLAN_DONOR_LIMIT_PER_REQUEST
    with _transaction():
        fp,replay=_begin(uid,op_id,{'action':'donate','request_id':request_id})
        if replay is not None:return replay
        member=db._exec('SELECT clan_id FROM clan_members WHERE uid=%s',(uid,),'one')
        req=db._exec('SELECT clan_id,uid,card_id,amount_got,amount_max FROM clan_card_requests WHERE id=%s',(request_id,),'one')
        if not member or not req or int(member[0])!=int(req[0]): raise EconomyError('not_found')
        target,card_id=str(req[1]),str(req[2])
        if target==uid: raise EconomyError('self_donate')
        if int(req[3])>=int(req[4]): raise EconomyError('full')
        if not db._exec('SELECT 1 FROM clan_members WHERE uid=%s AND clan_id=%s',(target,int(member[0])),'one'): raise EconomyError('recipient_not_in_clan')
        donated=db._exec('SELECT amount FROM clan_card_donations WHERE request_id=%s AND uid=%s',(request_id,uid),'one')
        donated=int(donated[0]) if donated else 0
        if donated>=limit: raise EconomyError('donation_limit')
        available=db._exec('SELECT amount FROM economy_cards WHERE uid=%s AND card_id=%s',(uid,card_id),'one')
        if not available or int(available[0])<1: raise EconomyError('insufficient_cards')
        if not db._exec('SELECT 1 FROM economy_players WHERE uid=%s',(target,),'one'):raise EconomyError('account_not_registered')
        db._exec('UPDATE economy_cards SET amount=amount-1 WHERE uid=%s AND card_id=%s',(uid,card_id))
        db._exec('INSERT INTO economy_cards(uid,card_id,unlocked,amount) VALUES (%s,%s,1,1) ON CONFLICT(uid,card_id) DO UPDATE SET amount=economy_cards.amount+1',(target,card_id))
        db._exec('UPDATE clan_card_requests SET amount_got=amount_got+1 WHERE id=%s',(request_id,))
        db._exec(
            'INSERT INTO clan_card_donations(request_id,uid,amount,created_at) VALUES (%s,%s,1,%s) '
            'ON CONFLICT(request_id,uid) DO UPDATE SET amount=clan_card_donations.amount+1',
            (request_id,uid,int(time.time())))
        db._exec('UPDATE reward_wallets SET revision=revision+1 WHERE uid=%s',(uid,))
        db._exec('UPDATE reward_wallets SET revision=revision+1 WHERE uid=%s',(target,))
        return _finish(uid,op_id,fp,{'ok':True,'card_id':card_id,'remaining':int(available[0])-1,
                                     'donated_by_me':donated+1,'donor_limit':limit})


# Immutable server catalog; never accept costs or rewards from the client.
EXCHANGE_OFFERS = {
    'ex_d2g_small': ('diamonds',30,'gold',450,0),
    'ex_d2g_medium': ('diamonds',105,'gold',1750,0),
    'ex_d2g_large': ('diamonds',270,'gold',5000,0),
    'ex_d2t_small': ('diamonds',45,'tokens',12,0),
    'ex_d2t_large': ('diamonds',150,'tokens',45,0),
    'ex_g2d_weekly': ('gold',7500,'diamonds',10,1),
}

def exchange(uid, offer_id, op_id, now=None):
    _ensure_profile(_uid(uid))
    uid=_uid(uid)
    if not isinstance(offer_id,str) or offer_id not in EXCHANGE_OFFERS: raise EconomyError('invalid_offer')
    source,cost,dest,reward,limit=EXCHANGE_OFFERS[offer_id]
    # Match the existing game's UTC Monday-aligned week convention.
    week=(int(time.time() if now is None else now)//86400+3)//7
    with _transaction():
        fp,replay=_begin(uid,op_id,{'action':'exchange','offer_id':offer_id})
        if replay is not None: return replay
        state=_snapshot(uid)
        if state[source]<cost: raise EconomyError('not_enough_'+source)
        if limit:
            row=db._exec('SELECT count FROM exchange_limits WHERE uid=%s AND offer_id=%s AND week=%s',(uid,offer_id,week),'one')
            if row and int(row[0])>=limit: raise EconomyError('sold_out')
            db._exec('INSERT INTO exchange_limits(uid,offer_id,week,count) VALUES (%s,%s,%s,1) ON CONFLICT(uid,offer_id,week) DO UPDATE SET count=exchange_limits.count+1',(uid,offer_id,week))
        # Column names are strictly selected from EXCHANGE_OFFERS, never user SQL.
        db._exec(f'UPDATE reward_wallets SET {source}={source}-%s,{dest}={dest}+%s,revision=revision+1 WHERE uid=%s',(cost,reward,uid))
        return _finish(uid,op_id,fp,{'ok':True,'offer_id':offer_id,'to_currency':dest,'reward':reward})



# A result is accepted only for a battle the client announced shortly before
# finishing, so an arbitrary "I won level 50" request is rejected. This is
# plausibility checking, not proof of play: a modified client could still fake
# a plausible result. Converting the battle itself to a server simulation is
# the remaining step before this can be enabled in production.
# Every result is echoed back so a retry reports the same (already paid) outcome.
BATTLE_WINDOW = 90
CAMPAIGN_BOSS_LEVELS = (5,9,11,15,18,21,24,27,30,33,36,39,42,45,47,48,49,50)
CAMPAIGN_CHAPTER_FINALES = (9,18,27,36,45,50)
CAMPAIGN_CARD_REWARD_TYPES = ('common','rare','epic','legendary')


def _campaign_diamond(level):
    if level==50: return 5
    if level in (36,45): return 3
    if level in (9,18,27): return 2
    if level in CAMPAIGN_BOSS_LEVELS: return 2
    return 1


def _campaign_cards(level, stars):
    chapter=(level-1)//9+1; boss=level in CAMPAIGN_BOSS_LEVELS
    common=3+stars+level//9; rare=epic=legendary=0
    if stars>=2 or chapter>=2: rare=max(1,(stars-1)+level//14)
    if chapter>=3 and stars>=2: epic=1+(1 if stars==3 and level>=30 else 0)
    elif boss and stars==3 and level>=15: epic=1
    if boss:
        common+=2; rare+=1
        if level>=27 and stars>=2: epic=max(epic,1)
    if level in (36,45) and stars>=2: legendary=1
    elif level==50:
        epic+=2; legendary=2 if stars==3 else 1
    return [common,rare,epic,legendary]


def _campaign_gold(level,stars,score):
    score_gold=max(0,score//10); chapter=(level-1)//9+1
    base=40+level*14+chapter*15
    if level in CAMPAIGN_BOSS_LEVELS: base=int(round(base*1.35))
    if level==50: base+=350
    base+=score_gold
    per_star=30+level*9
    if level in CAMPAIGN_BOSS_LEVELS: per_star=int(round(per_star*1.40))
    return {'base_gold':base,'star_bonus':max(0,stars)*per_star,'total_gold':base+max(0,stars)*per_star}


def battle_start(uid, level, started_at, op_id):
    _ensure_profile(_uid(uid))
    """Open a fresh battle attempt; any older attempt for the level is void."""
    uid=_uid(uid)
    if not isinstance(level,int) or not 1<=level<=50: raise EconomyError('invalid_level')
    if not isinstance(started_at,int) or abs(int(time.time())-started_at)>300: raise EconomyError('invalid_start_time')
    with _transaction():
        fp,replay=_begin(uid,op_id,{'action':'battle_start','level':level,'started_at':started_at})
        if replay is not None: return replay
        db._exec('INSERT INTO economy_battles(uid,level,started_at) VALUES (%s,%s,%s) ON CONFLICT(uid,level) DO UPDATE SET started_at=excluded.started_at',(uid,level,started_at))
        return _finish(uid,op_id,fp,{'ok':True,'level':level})


def battle_finish(uid, level, stars, score, waves, op_id, now=None):
    _ensure_profile(_uid(uid))
    """Validate a campaign result and pay it exactly once, server-side."""
    uid=_uid(uid)
    for name,value,lo,hi in (('level',level,1,50),('stars',stars,0,3),('score',score,0,10**7),('waves',waves,0,200)):
        if not isinstance(value,int) or not lo<=value<=hi: raise EconomyError('invalid_'+name)
    now=int(time.time() if now is None else now)
    star_floor=max(1,stars)*50
    with _transaction():
        # Serialize results of the same level for one account. Without this, two
        # concurrent finishes both read "not completed yet" and both pay out.
        if db._MODE=='postgres':
            db._exec('INSERT INTO economy_campaign(uid,level,stars) VALUES (%s,%s,0) ON CONFLICT(uid,level) DO NOTHING',(uid,level))
            db._exec('SELECT stars FROM economy_campaign WHERE uid=%s AND level=%s FOR UPDATE',(uid,level),'one')
        fp,replay=_begin(uid,op_id,{'action':'battle_finish','level':level,'stars':stars,'score':score,'waves':waves})
        if replay is not None: return replay
        row=db._exec('SELECT started_at FROM economy_battles WHERE uid=%s AND level=%s',(uid,level),'one')
        if not row: raise EconomyError('battle_not_started')
        started=int(row[0])
        if now<started-5 or now-started<20: raise EconomyError('battle_too_short')
        if now-started>7200: raise EconomyError('battle_expired')
        # Playback comes from the authoritative wave file on this server.
        playable=db._exec('SELECT waves FROM economy_waves WHERE level=%s',(level,),'one')
        if not playable: raise EconomyError('campaign_data_missing')
        expected=int(playable[0])
        if waves>expected or waves<max(1,int(round(expected*0.5))): raise EconomyError('implausible_waves')
        if stars>=1 and waves<expected: raise EconomyError('implausible_result')
        if stars==0: stars=0
        if stars>=1 and score<star_floor: raise EconomyError('implausible_score')
        win=stars>=1
        progress=db._exec('SELECT stars FROM economy_campaign WHERE uid=%s AND level=%s',(uid,level),'one')
        prev_max=0 if not progress else int(progress[0])
        first=win and prev_max==0
        gold={'base_gold':0,'star_bonus':0,'total_gold':0}; diamonds=0; cards=[0,0,0,0]
        if first:
            gold=_campaign_gold(level,stars,score)
            diamonds=_campaign_diamond(level)
            cards=_campaign_cards(level,stars)
            db._exec('UPDATE reward_wallets SET gold=gold+%s,diamonds=diamonds+%s,revision=revision+1 WHERE uid=%s',(gold['total_gold'],diamonds,uid))
            db._exec('UPDATE economy_players SET campaign5=1 WHERE uid=%s',(uid,))
            for rarity,amount in zip(CAMPAIGN_CARD_REWARD_TYPES,cards):
                if amount:
                    db._exec('INSERT INTO economy_card_bank(uid,rarity,amount) VALUES (%s,%s,%s) ON CONFLICT(uid,rarity) DO UPDATE SET amount=economy_card_bank.amount+excluded.amount',(uid,rarity,amount))
        if win:
            db._exec('INSERT INTO economy_campaign(uid,level,stars) VALUES (%s,%s,%s) ON CONFLICT(uid,level) DO UPDATE SET stars=CASE WHEN excluded.stars>economy_campaign.stars THEN excluded.stars ELSE economy_campaign.stars END',(uid,level,stars))
            # The attempt row stays until the next start so that a duplicated
            # finish (retry, concurrent device) reports "already paid" instead
            # of an error. A new attempt always overwrites it.
        return _finish(uid,op_id,fp,{'ok':True,'first_clear':first,'stars':stars,'gold':gold['total_gold'],'gold_base':gold['base_gold'],'gold_stars':gold['star_bonus'],'diamonds':diamonds,'cards':cards,'wallet':_snapshot(uid)})

TOWER_PRICES = {
 'common': {'open':250,'gold':[0,150,300,500,800,1200,1800,2600,3600,5000], 'cards':[0,2,4,8,15,25,40,60,90,130]},
 'rare': {'open':600,'gold':[0,250,450,750,1150,1700,2500,3500,4800,6500], 'cards':[0,4,8,15,25,40,60,90,130,180]},
 'epic': {'open':1200,'gold':[0,400,700,1100,1650,2400,3400,4700,6400,8500], 'cards':[0,8,15,25,40,60,90,130,180,250]},
 'legendary': {'open':2500,'gold':[0,600,1000,1500,2200,3200,4500,6200,8500,11500], 'cards':[0,15,25,40,60,90,130,180,250,350]},
}

def tower_main(uid,card_id,op_id):
    _ensure_profile(_uid(uid))
    """Unlock or upgrade, deriving every price and state from the server."""
    uid=_uid(uid)
    if not isinstance(card_id,str) or card_id not in RARITIES: raise EconomyError('invalid_card')
    with _transaction():
        fp,replay=_begin(uid,op_id,{'action':'tower_main','card_id':card_id})
        if replay is not None: return replay
        state=_snapshot(uid)
        row=db._exec('SELECT unlocked,amount,level FROM economy_cards WHERE uid=%s AND card_id=%s',(uid,card_id),'one')
        unlocked=bool(row[0]) if row else False
        amount=int(row[1]) if row else 0
        level=int(row[2]) if row else 0
        price=TOWER_PRICES[RARITIES[card_id]]
        if not unlocked:
            cost=price['open']; needed=0; next_level=0; action='unlock'
        else:
            if level>=9: raise EconomyError('max_level')
            next_level=level+1; cost=price['gold'][next_level]; needed=price['cards'][next_level]; action='upgrade'
        if state['gold']<cost: raise EconomyError('not_enough_gold')
        if amount<needed: raise EconomyError('not_enough_cards')
        db._exec('INSERT INTO economy_cards(uid,card_id,unlocked,amount,level) VALUES (%s,%s,1,%s,%s) ON CONFLICT(uid,card_id) DO UPDATE SET unlocked=1,amount=excluded.amount,level=excluded.level',(uid,card_id,amount-needed,next_level))
        db._exec('UPDATE reward_wallets SET gold=gold-%s,critical_damage=critical_damage+1,revision=revision+1 WHERE uid=%s',(cost,uid))
        return _finish(uid,op_id,fp,{'ok':True,'action':action,'card_id':card_id,'level':next_level,'gold_cost':cost,'cards_cost':needed})
