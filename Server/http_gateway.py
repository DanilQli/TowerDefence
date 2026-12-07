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
MAX_BODY = 8192
TIMEOUT = 15

async def _write_json(writer, status, value):
    body = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    reason = {200:'OK',400:'Bad Request',401:'Unauthorized',404:'Not Found',405:'Method Not Allowed',413:'Payload Too Large',415:'Unsupported Media Type',431:'Request Header Fields Too Large',500:'Internal Server Error',503:'Service Unavailable'}.get(status, 'Error')
    writer.write((f'HTTP/1.1 {status} {reason}\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n').encode('ascii') + body)
    await writer.drain()

async def dispatch_post(path, headers, body, verify, store):
    routes = {
        '/api/clan/join', '/api/clan/leave', '/api/clan/kick', '/api/clan/promote',
        '/api/clan/chat/send', '/api/clan/cards/request', '/api/clan/create',
        '/api/clan/cards/donate', '/api/promo/redeem', '/api/economy/register', '/api/economy/snapshot', '/api/economy/exchange', '/api/economy/tower', '/api/economy/battle/start', '/api/economy/battle/finish',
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
            elif path == '/api/clan/create': result=econ.create(uid,data.get('nick'),data.get('name'),operation_id)
            elif path == '/api/clan/cards/request': result=econ.request_card(uid,data.get('nick'),data.get('card_id'),operation_id)
            else: result=econ.donate(uid,data.get('request_id'),operation_id)
            result['wallet'] = econ.snapshot(uid)
            return 200, result
        except econ.EconomyError as exc:
            return 400, {'ok':False,'error':str(exc)}
    if store._pg_dsn():
        store._init_db()
        if store._MODE != 'postgres':
            return 503, {'ok': False, 'error': 'database_unavailable'}
    def text(key, limit):
        v = data.get(key, '')
        if not isinstance(v, str) or len(v) > limit:
            raise ValueError('invalid_input')
        return v
    try:
        if path == '/api/clan/join':
            cid = data.get('clan_id')
            if isinstance(cid, bool) or not isinstance(cid, int) or not 0 < cid < 2**63: raise ValueError('invalid_input')
            result = store.clan_join(uid, text('nick', 32), cid)
        elif path == '/api/clan/leave': result = store.clan_leave(uid)
        elif path == '/api/clan/kick': result = store.clan_kick(uid, text('target_uid', 128))
        elif path == '/api/clan/promote': result = store.clan_promote(uid, text('target_uid', 128))
        else: result = store.clan_chat_send(uid, text('nick', 32), text('text', 400))
        ok, reason = result
        return (200 if ok else 400), {'ok': bool(ok), 'error': reason}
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
            upstream_reader, upstream_writer = await asyncio.open_connection('127.0.0.1', upstream_port)
            upstream_writer.write(raw); await upstream_writer.drain()
            a = asyncio.create_task(_copy(reader, upstream_writer)); b = asyncio.create_task(_copy(upstream_reader, writer))
            await asyncio.wait({a,b}, return_when=asyncio.FIRST_COMPLETED)
            for task in (a,b):
                if not task.done(): task.cancel()
            await asyncio.gather(a,b,return_exceptions=True)
            return
        if method != 'POST':
            await _write_json(writer,405,{'ok':False,'error':'method_not_allowed'}); return
        if 'transfer-encoding' in headers or 'content-length' not in headers:
            raise ValueError('invalid_framing')
        length_s = headers['content-length']
        if not length_s.isascii() or not length_s.isdigit(): raise ValueError('invalid_length')
        length = int(length_s)
        if length > MAX_BODY:
            await _write_json(writer,413,{'ok':False,'error':'body_too_large'}); return
        if headers.get('content-type','').split(';',1)[0].strip().lower() != 'application/json':
            await _write_json(writer,415,{'ok':False,'error':'content_type'}); return
        body = await asyncio.wait_for(reader.readexactly(length), TIMEOUT)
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
