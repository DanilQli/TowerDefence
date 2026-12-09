"""Single-port HTTP POST gateway and transparent WebSocket/GET tunnel.

POST is terminated here; GET and WebSocket upgrade bytes are forwarded to the
loopback-only legacy server. Authentication derives UID solely from Firebase.
The economic mutation endpoints intentionally fail closed until an authoritative
wallet and inventory are integrated.
"""
import asyncio
import json
import os
from urllib.parse import urlsplit

MAX_HEADER = 16384
# Обычные запросы маленькие (клан, друзья, сессии) — им хватает 8 КБ.
MAX_BODY = 8192
# Прогресс игры — это один JSON всего сохранения (до 4 МБ, см.
# chat_store.PROGRESS_MAX_CHARS). Пока здесь стоял общий лимит 8 КБ, КАЖДАЯ
# выгрузка прогресса отбивалась ответом 413 body_too_large: клиент молча
# повторял попытку, а в player_progress не появлялось ни одной строки.
MAX_BODY_PROGRESS = 6_000_000
# Маршруты, которым разрешено тело больше MAX_BODY.
BIG_BODY_ROUTES = {'/api/progress/save'}
TIMEOUT = 15


def body_limit_for(path: str) -> int:
    """Предел тела запроса для конкретного маршрута."""
    return MAX_BODY_PROGRESS if path in BIG_BODY_ROUTES else MAX_BODY

async def _write_json(writer, status, value):
    body = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    reason = {200:'OK',400:'Bad Request',401:'Unauthorized',404:'Not Found',405:'Method Not Allowed',413:'Payload Too Large',415:'Unsupported Media Type',431:'Request Header Fields Too Large',500:'Internal Server Error',503:'Service Unavailable'}.get(status, 'Error')
    writer.write((f'HTTP/1.1 {status} {reason}\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n').encode('ascii') + body)
    await writer.drain()

async def dispatch_post(path, headers, body, verify, store):
    routes = {
        '/api/clan/join', '/api/clan/leave', '/api/clan/kick', '/api/clan/promote',
        '/api/clan/chat/send', '/api/clan/cards/request', '/api/clan/create',
        # Вкладка «Участники» и приглашения между игроками.
        '/api/clan/demote', '/api/clan/transfer', '/api/clan/update',
        '/api/clan/requests', '/api/clan/requests/resolve',
        '/api/clan/invite', '/api/clan/invites', '/api/clan/invites/resolve',
        '/api/clan/chat',
        '/api/clan/code/regenerate', '/api/clan/join_by_code',
        '/api/clan/cards/donate', '/api/promo/redeem', '/api/economy/register', '/api/economy/snapshot', '/api/economy/exchange', '/api/economy/tower',
        '/api/economy/battle/start', '/api/economy/battle/finish',
        # Главное хранилище игры на PostgreSQL (замена коллекций Firestore).
        '/api/session/touch', '/api/session/end', '/api/session/state',
        '/api/progress/save', '/api/progress/load',
        '/api/profile/save', '/api/profile/get', '/api/profile/deck', '/api/profile/top',
        '/api/friends/request', '/api/friends/accept', '/api/friends/decline',
        '/api/friends/remove', '/api/friends/list',
        '/api/gifts/send', '/api/gifts/inbox', '/api/gifts/claim',
        '/api/duel/send', '/api/duel/inbox', '/api/duel/delete',
        # Реферальные награды: без этих маршрутов POST-ы клиента получали 404,
        # поэтому бонус за код друга и награды за вехи не начислялись никогда.
        '/api/referral/bind', '/api/referral/sync', '/api/referral/claim',
        '/api/daily/state', '/api/daily/claim',
        # Путь славы, VIP и сундуки. Эти маршруты доступны всегда: сервер сам
        # считает уровень и прогресс по опыту и сам помнит забранные награды,
        # иначе клиент остаётся единственным источником правды.
        '/api/glory/state', '/api/glory/claim', '/api/glory/vip', '/api/glory/migrate',
    }
    if path not in routes:
        return 404, {'ok': False, 'error': 'not_found'}
    authorization = headers.get('authorization', '')
    if not authorization.lower().startswith('bearer ') or not authorization[7:].strip():
        return 401, {'ok': False, 'error': 'missing_token'}
    auth = await verify(authorization[7:].strip())
    uid = str(auth.get('uid', '') or '').strip()
    if not uid:
        return 401, {'ok': False, 'error': 'unauthorized'}
    try:
        data = json.loads(body.decode('utf-8'))
        if not isinstance(data, dict): raise ValueError('not object')
    except (ValueError, UnicodeDecodeError):
        return 400, {'ok': False, 'error': 'invalid_json'}
    if path.startswith('/api/glory/'):
        import clan_transactions as econ
        try:
            if path == '/api/glory/state':
                return 200, {'ok': True, 'glory': econ.glory_state(uid)}
            if path == '/api/glory/migrate':
                result = econ.glory_migrate(uid, data.get('level'), data.get('progress'), data.get('diamonds'), data.get('op_id'))
            elif path == '/api/glory/claim':
                result = econ.glory_claim(uid, data.get('stage'), data.get('track'), data.get('op_id'))
            else:
                result = econ.glory_vip_buy(uid, data.get('op_id'))
            return 200, result
        except econ.EconomyError as exc:
            return 400, {'ok': False, 'error': str(exc)}
    economic = path in ('/api/clan/create', '/api/clan/cards/donate', '/api/clan/cards/request', '/api/promo/redeem', '/api/economy/register', '/api/economy/snapshot', '/api/economy/exchange', '/api/economy/tower', '/api/economy/battle/start', '/api/economy/battle/finish')
    if economic:
        # Experimental isolated server economy only. Never enable in production
        # until all game earnings, spending and progress are server-authoritative.
        if os.environ.get('EXPERIMENTAL_SERVER_ECONOMY') != '1':
            error = 'inventory_unavailable' if path == '/api/clan/cards/request' else 'economy_unavailable'
            return 503, {'ok': False, 'error': error}
        import clan_transactions as econ
        import server_rewards as rewards
        try:
            if path == '/api/economy/register': return 200, {'ok':True,'wallet':econ.register(uid)}
            if path == '/api/economy/snapshot': return 200, {'ok':True,'wallet':econ.snapshot(uid)}
            if path == '/api/promo/redeem':
                code = data.get('code')
                if not isinstance(code,str): raise econ.EconomyError('invalid_request')
                ok, reason, receipt = rewards.redeem(uid,code)
                if not ok: return 400, {'ok':False,'error':reason}
                return 200, {'ok':True,'reward':receipt,'wallet':econ.register(uid)}
            operation_id = data.get('op_id')
            if path == '/api/economy/tower': result=econ.tower_main(uid,data.get('card_id'),operation_id)
            elif path == '/api/economy/battle/start': result=econ.battle_start(uid,data.get('level'),data.get('started_at'),operation_id)
            elif path == '/api/economy/battle/finish': result=econ.battle_finish(uid,data.get('level'),data.get('stars'),data.get('score'),data.get('waves'),operation_id)
            elif path == '/api/economy/exchange': result=econ.exchange(uid,data.get('offer_id'),operation_id)
            elif path == '/api/clan/create':
                profile = {key: data.get(key) for key in ('description', 'emblem', 'type', 'required_trophies', 'region') if key in data}
                result=econ.create(uid,data.get('nick'),data.get('name'),operation_id,profile)
            elif path == '/api/clan/cards/request': result=econ.request_card(uid,data.get('nick'),data.get('card_id'),operation_id)
            else: result=econ.donate(uid,data.get('request_id'),operation_id)
            result['wallet'] = econ.snapshot(uid)
            return 200, result
        except econ.EconomyError as exc:
            return 400, {'ok':False,'error':str(exc)}
    # ------------------------------------------------------------------
    # Главное хранилище игры на PostgreSQL.
    # Эти маршруты работают без EXPERIMENTAL_SERVER_ECONOMY: сессии, прогресс,
    # профили, друзья, подарки и дуэли не зависят от серверной экономики.
    # ------------------------------------------------------------------
    game_routes = (
        '/api/session/touch', '/api/session/end', '/api/session/state',
        '/api/progress/save', '/api/progress/load',
        '/api/profile/save', '/api/profile/get', '/api/profile/deck', '/api/profile/top',
        '/api/friends/request', '/api/friends/accept', '/api/friends/decline',
        '/api/friends/remove', '/api/friends/list',
        '/api/gifts/send', '/api/gifts/inbox', '/api/gifts/claim',
        '/api/duel/send', '/api/duel/inbox', '/api/duel/delete',
        '/api/referral/bind', '/api/referral/sync', '/api/referral/claim',
        '/api/daily/state', '/api/daily/claim',
    )
    if path in game_routes:
        # Никакого тихого SQLite вместо настроенного PostgreSQL: иначе друзья
        # и прогресс окажутся в локальном файле и потеряются при деплое.
        if store._pg_dsn():
            store._init_db()
            if store._MODE != 'postgres':
                return 503, {'ok': False, 'error': 'database_unavailable'}
        else:
            return 503, {'ok': False, 'error': 'database_not_configured'}
        store.ensure_game_tables()
        try:
            if path == '/api/session/touch':
                state = store.session_touch(
                    uid,
                    data.get('device_id', ''),
                    data.get('device_name', ''),
                    data.get('platform', ''),
                )
                store.profile_upsert(uid, nick=str(data.get('nick', '') or ''))
                return 200, {'ok': True, 'data': state}
            if path == '/api/session/end':
                store.session_end(uid)
                return 200, {'ok': True}
            if path == '/api/session/state':
                return 200, {'ok': True, 'data': store.session_state(uid)}
            if path == '/api/progress/save':
                payload = data.get('payload')
                if not isinstance(payload, str) or not payload:
                    return 400, {'ok': False, 'error': 'invalid_payload'}
                revision = data.get('revision', -1)
                if isinstance(revision, bool) or not isinstance(revision, int):
                    revision = -1
                result = store.progress_put(uid, payload, str(data.get('device_id', '') or ''), revision)
                if not result.get('ok'):
                    return (409 if result.get('conflict') else 400), {'ok': False, **result}
                return 200, {'ok': True, 'revision': result['revision'], 'updated_at': result['updated_at']}
            if path == '/api/progress/load':
                return 200, {'ok': True, 'data': store.progress_get(uid)}
            if path == '/api/profile/save':
                result = store.profile_upsert(
                    uid,
                    nick=str(data.get('nick', '') or ''),
                    avatar_id=int(data.get('avatar_id', 0) or 0),
                    cosmetic_frame=str(data.get('cosmetic_frame', '') or ''),
                    cosmetic_title=str(data.get('cosmetic_title', '') or ''),
                    cosmetic_banner=str(data.get('cosmetic_banner', '') or ''),
                    friend_code=str(data.get('friend_code', '') or ''),
                    rating=int(data.get('rating', -1)) if str(data.get('rating', '')) != '' else -1,
                )
                return 200, {'ok': True, 'data': result.get('profile', {})}
            if path == '/api/profile/get':
                target = str(data.get('uid', '') or '').strip() or uid
                if data.get('code'):
                    return 200, {'ok': True, 'data': store.profile_find_by_code(str(data['code']))}
                if data.get('uids') is list:
                    return 200, {'ok': True, 'items': store.profile_batch(data['uids'])}
                return 200, {'ok': True, 'data': store.profile_get(target)}
            if path == '/api/profile/deck':
                if data.get('deck') is not None:
                    deck = data.get('deck')
                    if not isinstance(deck, list):
                        return 400, {'ok': False, 'error': 'invalid_deck'}
                    result = store.profile_deck_save(uid, deck, str(data.get('spell', '') or ''))
                    return 200, {'ok': True, 'data': result}
                return 200, {'ok': True, 'data': store.profile_deck_get(str(data.get('uid', '') or uid))}
            if path == '/api/profile/top':
                return 200, {'ok': True, 'items': store.profile_top(int(data.get('limit', 100) or 100))}
            if path == '/api/friends/request':
                ok, reason = store.friend_request_send(uid, str(data.get('to_uid', '')), str(data.get('nick', '') or ''))
                return (200 if ok else 400), {'ok': ok, 'reason': reason}
            if path == '/api/friends/accept':
                ok, reason = store.friend_request_accept(uid, str(data.get('from_uid', '')))
                return (200 if ok else 400), {'ok': ok, 'reason': reason}
            if path == '/api/friends/decline':
                ok, reason = store.friend_request_decline(uid, str(data.get('from_uid', '')))
                return (200 if ok else 400), {'ok': ok, 'reason': reason}
            if path == '/api/friends/remove':
                ok, reason = store.friend_remove(uid, str(data.get('other_uid', '')))
                return (200 if ok else 400), {'ok': ok, 'reason': reason}
            if path == '/api/friends/list':
                friends = store.friend_list(uid)
                pending = store.friend_request_list(uid)
                return 200, {
                    'ok': True,
                    'friends': store.profile_batch(friends),
                    'friend_uids': friends,
                    'incoming': pending['incoming'],
                    'outgoing': pending['outgoing'],
                }
            if path == '/api/gifts/send':
                ok, reason, extra = store.gift_send(
                    uid, str(data.get('nick', '') or ''), str(data.get('to_uid', '')),
                    str(data.get('gift_type', 'gold') or 'gold'),
                    int(data.get('gift_amount', 50) or 50),
                    str(data.get('gift_key', '') or ''),
                )
                return (200 if ok else 400), {'ok': ok, 'reason': reason, **extra}
            if path == '/api/gifts/inbox':
                return 200, {'ok': True, 'items': store.gift_inbox(uid, int(data.get('limit', 50) or 50))}
            if path == '/api/gifts/claim':
                ok, reason, extra = store.gift_claim(uid, int(data.get('gift_id', 0) or 0))
                return (200 if ok else 400), {'ok': ok, 'reason': reason, **extra}
            if path == '/api/duel/send':
                ok, reason, extra = store.duel_invite_send(
                    uid, str(data.get('nick', '') or ''), str(data.get('to_uid', '')),
                    str(data.get('mode', '') or ''), str(data.get('code', '') or ''),
                    str(data.get('invite_key', '') or ''),
                )
                return (200 if ok else 400), {'ok': ok, 'reason': reason, **extra}
            if path == '/api/duel/inbox':
                return 200, {'ok': True, 'items': store.duel_invite_inbox(uid)}
            if path == '/api/duel/delete':
                ok, reason = store.duel_invite_delete(uid, str(data.get('invite_key', '')))
                return (200 if ok else 400), {'ok': ok, 'reason': reason}
            if path == '/api/daily/state':
                migrate = data.get('migrate') if isinstance(data.get('migrate'), dict) else None
                return 200, {'ok': True, 'data': store.daily_state(uid, migrate=migrate)}
            if path == '/api/daily/claim':
                expect = data.get('day', -1)
                if isinstance(expect, bool) or not isinstance(expect, (int, float)):
                    expect = -1
                migrate = data.get('migrate') if isinstance(data.get('migrate'), dict) else None
                ok, reason, state = store.daily_claim(uid, int(expect), migrate=migrate)
                return (200 if ok else 400), {'ok': ok, 'reason': reason, 'data': state}
            if path == '/api/referral/bind':
                ok, reason = store.referral_bind(
                    uid,
                    str(data.get('inviter_uid', '') or ''),
                    str(data.get('invitee_nick', '') or 'Player'),
                )
                return (200 if ok else 400), ({'ok': True} if ok else {'ok': False, 'error': reason})
            if path == '/api/referral/sync':
                store.referral_sync(
                    uid,
                    str(data.get('nick', '') or 'Player'),
                    int(data.get('campaign_3stars', 0) or 0),
                    int(data.get('glory_level', 1) or 1),
                    int(data.get('pvp_wins', 0) or 0),
                )
                return 200, {'ok': True}
            if path == '/api/referral/claim':
                milestone_id = str(data.get('milestone_id', '') or '')
                ok, reason = store.referral_claim(uid, str(data.get('invitee_uid', '') or ''), milestone_id)
                if not ok:
                    return 400, {'ok': False, 'error': reason}
                # Награду начисляет сервер (chat_store.referral_claim); в ответе
                # отдаём состав выплаты, чтобы клиент показал именно её.
                return 200, {'ok': True, 'reward': store.referral_reward(milestone_id)}
        except (ValueError, TypeError):
            return 400, {'ok': False, 'error': 'invalid_input'}
        except Exception:
            return 500, {'ok': False, 'error': 'server_error'}

    if store._pg_dsn():
        store._init_db()
        if store._MODE != 'postgres':
            return 503, {'ok': False, 'error': 'database_unavailable'}
    def text(key, limit):
        v = data.get(key, '')
        if not isinstance(v, str) or len(v) > limit:
            raise ValueError('invalid_input')
        return v
    def cid_arg():
        cid = data.get('clan_id')
        if isinstance(cid, bool) or not isinstance(cid, int) or not 0 < cid < 2**63:
            raise ValueError('invalid_input')
        return cid

    def target_arg(key='target_uid'):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 128:
            raise ValueError('invalid_input')
        return value.strip()

    try:
        if path == '/api/clan/join': result = store.clan_join(uid, text('nick', 32), cid_arg())
        elif path == '/api/clan/leave': result = store.clan_leave(uid)
        elif path == '/api/clan/kick': result = store.clan_kick(uid, target_arg())
        elif path == '/api/clan/promote': result = store.clan_promote(uid, target_arg())
        elif path == '/api/clan/demote': result = store.clan_demote(uid, target_arg())
        elif path == '/api/clan/transfer': result = store.clan_transfer(uid, target_arg())
        elif path == '/api/clan/update': result = store.clan_update(uid, data)
        elif path == '/api/clan/requests':
            # Список заявок отдаёт /api/clan/my (только лидеру и офицерам),
            # здесь достаточно явного ответа, чтобы клиент не получал 404.
            return 200, {'ok': True, 'data': store.clan_my(uid)}
        elif path == '/api/clan/requests/resolve':
            accept = data.get('accept', True)
            if not isinstance(accept, bool):
                raise ValueError('invalid_input')
            result = store.clan_request_resolve(uid, target_arg(), accept)
        elif path == '/api/clan/invite': result = store.clan_invite(uid, target_arg(), text('nick', 32))
        elif path == '/api/clan/invites': return 200, {'ok': True, 'items': store.clan_invites_for(uid)}
        elif path == '/api/clan/invites/resolve':
            accept = data.get('accept', True)
            if not isinstance(accept, bool):
                raise ValueError('invalid_input')
            result = store.clan_invite_resolve(uid, cid_arg(), accept)
        elif path == '/api/clan/chat':
            since = data.get('since_id', 0)
            if isinstance(since, bool) or not isinstance(since, int) or since < 0:
                since = 0
            return 200, store.clan_chat_since(uid, since, int(data.get('limit', 100) or 100))
        elif path == '/api/clan/chat/send': result = store.clan_chat_send(uid, text('nick', 32), text('text', 400))
        elif path == '/api/clan/code':
            # POST-вариант: код и флаг «можно перевыпустить» для своего клана.
            info = store.clan_invite_code(uid)
            return (200 if info.get('ok') else 400), info
        elif path == '/api/clan/code/regenerate':
            ok_r, reason_r, code = store.clan_regenerate_code(uid)
            return (200 if ok_r else 400), {'ok': ok_r, 'error': reason_r, 'code': code}
        elif path == '/api/clan/find_by_code':
            code_q = data.get('code')
            if not isinstance(code_q, str) or len(code_q) > 32:
                raise ValueError('invalid_input')
            clan = store.clan_find_by_code(code_q)
            return (200, {'ok': True, 'clan': clan}) if clan else (404, {'ok': False, 'error': 'bad_code'})
        elif path == '/api/clan/join_by_code':
            code_q = data.get('code')
            if not isinstance(code_q, str) or len(code_q) > 32:
                raise ValueError('invalid_input')
            result = store.clan_join_by_code(uid, text('nick', 32), code_q)
        else:
            # Раньше любой необработанный маршрут молча уходил в «чат клана» и
            # возвращал 400 — так тихо ломались рейтинг и колода. Теперь честный 404.
            return 404, {'ok': False, 'error': 'not_found'}
        ok, reason = result
        # «Заявка отправлена» — не ошибка: игрок ждёт решения лидера.
        pending = reason == 'request_sent'
        return (200 if (ok or pending) else 400), {'ok': bool(ok or pending), 'error': reason, 'pending': pending}
    except (ValueError, TypeError, OverflowError):
        return 400, {'ok': False, 'error': 'invalid_input'}

async def _copy(reader, writer):
    try:
        while True:
            data = await reader.read(65536)
            if not data: break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.CancelledError):
        pass
    finally:
        try: writer.write_eof()
        except (OSError, RuntimeError, NotImplementedError): pass

async def _tunnel(reader, writer, upstream_port, raw):
    """Прокидываем сырой запрос в движок и обратно, пока одна из сторон не закроется."""
    upstream_reader, upstream_writer = await asyncio.open_connection('127.0.0.1', upstream_port)
    upstream_writer.write(raw); await upstream_writer.drain()
    a = asyncio.create_task(_copy(reader, upstream_writer)); b = asyncio.create_task(_copy(upstream_reader, writer))
    await asyncio.wait({a,b}, return_when=asyncio.FIRST_COMPLETED)
    for task in (a,b):
        if not task.done(): task.cancel()
    await asyncio.gather(a,b,return_exceptions=True)
    try: upstream_writer.close()
    except (OSError, RuntimeError): pass


async def handle(reader, writer, upstream_port, verify, store):
    upstream_writer = None
    try:
        raw = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), TIMEOUT)
        if len(raw) > MAX_HEADER:
            await _write_json(writer, 431, {'ok':False,'error':'headers_too_large'}); return
        lines = raw[:-4].split(b'\r\n')
        method, target, version = lines[0].decode('ascii').split(' ')
        if version not in ('HTTP/1.0','HTTP/1.1') or not target.startswith('/') or target.startswith('//'):
            raise ValueError('bad_request')
        headers = {}
        for line in lines[1:]:
            name, value = line.split(b':', 1)
            if not name or any(c <= 32 or c >= 127 for c in name): raise ValueError('bad_header')
            key = name.decode('ascii').lower()
            if key in headers: raise ValueError('duplicate_header')
            headers[key] = value.decode('latin-1').strip()
        if method == 'GET':
            await _tunnel(reader, writer, upstream_port, raw)
            upstream_writer = None
            return
        if method != 'POST':
            await _write_json(writer,405,{'ok':False,'error':'method_not_allowed'}); return
        body = b''
        length_s = headers.get('content-length')
        if 'transfer-encoding' in headers or length_s is None:
            raise ValueError('invalid_framing')
        if not length_s.isascii() or not length_s.isdigit(): raise ValueError('invalid_length')
        body_len = int(length_s)
        if body_len > body_limit_for(urlsplit(target).path):
            await _write_json(writer,413,{'ok':False,'error':'body_too_large'}); return
        if body_len:
            body = await asyncio.wait_for(reader.readexactly(body_len), TIMEOUT)
        if not urlsplit(target).path.startswith('/api/'):
            # Служебные маршруты (/restart, /healthz, /logs, ...) живут в самом
            # игровом движке, а не в шлюзе. Раньше такой POST обрывался здесь
            # («bad_request»/«content_type»), поэтому административный
            # перезапуск по HTTP был недоступен: он всегда отдавал 400.
            if body:
                # Движок принимает только запросы без тела: тело отбрасываем,
                # служебным маршрутам оно не нужно (токен идёт в query).
                keep = [lines[0]]
                for line in lines[1:]:
                    name = line.split(b':', 1)[0].strip().lower()
                    if name in (b'content-length', b'content-type', b'transfer-encoding'):
                        continue
                    keep.append(line)
                keep.append(b'Content-Length: 0')
                raw = b'\r\n'.join(keep) + b'\r\n\r\n'
                body = b''
            await _tunnel(reader, writer, upstream_port, raw + body)
            upstream_writer = None
            return
        if headers.get('content-type','').split(';',1)[0].strip().lower() != 'application/json':
            await _write_json(writer,415,{'ok':False,'error':'content_type'}); return
        status, value = await dispatch_post(urlsplit(target).path, headers, body, verify, store)
        await _write_json(writer,status,value)
    except (ValueError, UnicodeError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
        try: await _write_json(writer,400,{'ok':False,'error':'bad_request'})
        except (ConnectionError, OSError): pass
    except (ConnectionError, OSError):
        pass
    except Exception:
        try: await _write_json(writer,500,{'ok':False,'error':'server_error'})
        except (ConnectionError, OSError): pass
    finally:
        if upstream_writer is not None:
            upstream_writer.close()
        writer.close()
        try: await writer.wait_closed()
        except (ConnectionError, OSError): pass
