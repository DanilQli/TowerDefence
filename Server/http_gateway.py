"""Single-port HTTP POST gateway and transparent WebSocket/GET tunnel.

POST is terminated here; GET and WebSocket upgrade bytes are forwarded to the
loopback-only legacy server. Authentication derives UID solely from Firebase.
Economic mutation endpoints fail closed until an authoritative wallet and inventory
are integrated; promo redemption is an isolated, database-backed receipt flow.
"""
import asyncio
import json
import uuid
import os
from urllib.parse import urlsplit

MAX_HEADER = 16384
# Обычные запросы маленькие (клан, друзья, сессии) — им хватает 8 КБ.
MAX_BODY = 8192
# Progress API принимает JSON-строку с account snapshot; учитываем экранирование
# во внешнем JSON body. Нормализованный payload ограничен валидатором.
MAX_BODY_PROGRESS = 12_000_000
# Маршруты, которым разрешено тело больше MAX_BODY.
BIG_BODY_ROUTES = {'/api/progress/save'}
TIMEOUT = 15


def body_limit_for(path: str) -> int:
    """Предел тела запроса для конкретного маршрута."""
    return MAX_BODY_PROGRESS if path in BIG_BODY_ROUTES else MAX_BODY

async def _write_json(writer, status, value):
    body = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    reason = {200:'OK',400:'Bad Request',401:'Unauthorized',404:'Not Found',405:'Method Not Allowed',409:'Conflict',413:'Payload Too Large',415:'Unsupported Media Type',431:'Request Header Fields Too Large',500:'Internal Server Error',503:'Service Unavailable'}.get(status, 'Error')
    writer.write((f'HTTP/1.1 {status} {reason}\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n').encode('ascii') + body)
    await writer.drain()

async def dispatch_post(path, headers, body, verify, store):
    routes = {
        '/api/clan/join', '/api/clan/leave', '/api/clan/kick', '/api/clan/promote',
        '/api/clan/chat/send', '/api/clan/cards/request', '/api/clan/create',
        # Вкладка «Участники» и приглашения между игроками.
        # Просмотр: свой клан (вкладка «Участники») и поиск клана.
        '/api/clan/my', '/api/clan/search',
        '/api/clan/demote', '/api/clan/transfer', '/api/clan/update',
        '/api/clan/requests', '/api/clan/requests/resolve',
        '/api/clan/invite', '/api/clan/invites', '/api/clan/invites/resolve',
        '/api/clan/chat',
            '/api/clan/code/regenerate', '/api/clan/join_by_code',
            # Дружеский чат и аналитика: клиентские POST-ы, которые раньше
            # получали 404 — хранилище было готово, роуты добавлены позже.
            '/api/chat/conversations', '/api/chat/messages',
            '/api/chat/read', '/api/chat/send',
            '/api/analytics/event',
        '/api/clan/cards/donate', '/api/promo/redeem', '/api/economy/register', '/api/economy/snapshot', '/api/economy/exchange', '/api/economy/tower',
        '/api/economy/battle/start', '/api/economy/battle/finish',
        # Главное хранилище игры на PostgreSQL (замена коллекций Firestore).
        '/api/session/touch', '/api/session/end', '/api/session/state', '/api/session/login',
        '/api/progress/save', '/api/progress/load',
        '/api/profile/save', '/api/profile/get', '/api/profile/deck', '/api/profile/top',
        '/api/friends/request', '/api/friends/accept', '/api/friends/decline',
        '/api/friends/remove', '/api/friends/list',
        '/api/gifts/send', '/api/gifts/inbox', '/api/gifts/claim',
        '/api/duel/send', '/api/duel/inbox', '/api/duel/delete',
        # Реферальные награды: без этих маршрутов POST-ы клиента получали 404,
        # поэтому бонус за код друга и награды за вехи не начислялись никогда.
        '/api/referral/bind', '/api/referral/sync', '/api/referral/claim',
        # Статус приглашений (прогресс, друзья, факт привязки кода) — панель
        # «Приглашение» без него не знает, вводить код или уже поздно.
        '/api/referral/status',
        '/api/daily/state', '/api/daily/claim',
        # Путь славы, VIP и сундуки. Эти маршруты доступны всегда: сервер сам
        # считает уровень и прогресс по опыту и сам помнит забранные награды,
        # иначе клиент остаётся единственным источником правды.
        '/api/glory/state', '/api/glory/claim', '/api/glory/vip', '/api/glory/migrate',
        # Сезон пути славы: таймер до сброса, лучший зачёт и история месяцев.
        '/api/glory/season',
        # Общий рейтинг игроков: раньше жил в Firestore, теперь в PostgreSQL.
        '/api/leaderboard/top', '/api/leaderboard/push',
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
    if path == '/api/promo/redeem':
        # Promo claims are safe to expose independently of the experimental
        # economy: reward values come only from promo_codes, and the server writes
        # an idempotent receipt in the same PostgreSQL transaction. Never let a
        # production claim silently fall back to a local SQLite file.
        code = data.get('code')
        if not isinstance(code, str) or not code.strip():
            return 400, {'ok': False, 'error': 'invalid_request'}
        if not store._pg_dsn():
            return 503, {'ok': False, 'error': 'database_not_configured'}
        store._init_db()
        if store._MODE != 'postgres':
            return 503, {'ok': False, 'error': 'database_unavailable'}
        try:
            import server_rewards as rewards
            ok, reason, receipt = rewards.redeem(uid, code)
            if not ok:
                status = 409 if reason in ('already_redeemed', 'legacy_redemption', 'limit_reached') else 400
                return status, {'ok': False, 'error': reason}
            if not isinstance(receipt, dict):
                return 503, {'ok': False, 'error': 'database_unavailable'}
            # Normalize the API contract expected by clients. server_rewards
            # stores compact ledger fields (gold/diamonds/cards/skins).
            reward = {
                'code': str(receipt.get('code', code)).strip().upper(),
                'reward_gold': int(receipt.get('gold', receipt.get('reward_gold', 0)) or 0),
                'reward_diamonds': int(receipt.get('diamonds', receipt.get('reward_diamonds', 0)) or 0),
                'reward_cards': receipt.get('cards', receipt.get('reward_cards', {})),
                'reward_cosmetics': receipt.get('skins', receipt.get('reward_cosmetics', [])),
            }
            if bool(receipt.get('already_redeemed', False)):
                reward['already_redeemed'] = True
            return 200, {'ok': True, 'reward': reward}
        except Exception:
            # Do not leak SQL details, DSNs, or credentials into client responses.
            return 503, {'ok': False, 'error': 'database_unavailable'}

    if path.startswith('/api/glory/'):
        import clan_transactions as econ
        try:
            if path == '/api/glory/state':
                return 200, {'ok': True, 'glory': econ.glory_state(uid)}
            if path == '/api/glory/season':
                # Отдельный лёгкий маршрут: экран рисует таймер до сброса,
                # не дёргая полное состояние пути славы.
                import glory_seasons
                return 200, {'ok': True, 'season': glory_seasons.season_summary(uid)}
            if path == '/api/glory/migrate':
                result = econ.glory_migrate(uid, data.get('level'), data.get('progress'), data.get('diamonds'), data.get('op_id'))
            elif path == '/api/glory/claim':
                result = econ.glory_claim(uid, data.get('stage'), data.get('track'), data.get('op_id'))
            else:
                result = econ.glory_vip_buy(uid, data.get('op_id'))
            return 200, result
        except econ.EconomyError as exc:
            return 400, {'ok': False, 'error': str(exc)}
    economic = path in ('/api/clan/create', '/api/clan/cards/donate', '/api/clan/cards/request', '/api/economy/register', '/api/economy/snapshot', '/api/economy/exchange', '/api/economy/tower', '/api/economy/battle/start', '/api/economy/battle/finish')
    if economic:
        # Experimental isolated server economy only. Never enable in production
        # until all game earnings, spending and progress are server-authoritative.
        if os.environ.get('EXPERIMENTAL_SERVER_ECONOMY') != '1':
            error = 'inventory_unavailable' if path == '/api/clan/cards/request' else 'economy_unavailable'
            return 503, {'ok': False, 'error': error}
        import clan_transactions as econ
        try:
            if path == '/api/economy/register': return 200, {'ok':True,'wallet':econ.register(uid)}
            if path == '/api/economy/snapshot': return 200, {'ok':True,'wallet':econ.snapshot(uid)}
            operation_id = data.get('op_id')
            if path == '/api/clan/create' and not isinstance(operation_id, str):
                # Уникальный id операции нужен серверной экономике для защиты от
                # повторов. Старый клиент его не присылает — создаём сами: при
                # обрыве сети и повторе игрок получит уже созданный клан, а не
                # второй списанный взнос (повтор с другим id отсекает сама
                # economy по фингерпринту «action+name+ник»).
                operation_id = 'clan-create-' + uuid.uuid4().hex
            if path in ('/api/clan/cards/request', '/api/clan/cards/donate') and not isinstance(operation_id, str):
                # Старый клиент op_id не шлёт — генерируем серверный на вызов:
                # повтор после обрыва у request отсекает кулдаун 8 часов, у
                # donate — лимит с одной заявки. Новый клиент шлёт свой op_id
                # и получает идемпотентность по economy_receipts. Без этого
                # clan_transactions._begin отвечал invalid_operation и запрос
                # карты из игры вообще не работал.
                operation_id = 'clan-op-' + uuid.uuid4().hex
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
        '/api/session/touch', '/api/session/end', '/api/session/state', '/api/session/login',
        '/api/progress/save', '/api/progress/load',
        '/api/profile/save', '/api/profile/get', '/api/profile/deck', '/api/profile/top',
        '/api/friends/request', '/api/friends/accept', '/api/friends/decline',
        '/api/friends/remove', '/api/friends/list',
        '/api/gifts/send', '/api/gifts/inbox', '/api/gifts/claim',
        '/api/duel/send', '/api/duel/inbox', '/api/duel/delete',
        '/api/referral/bind', '/api/referral/sync', '/api/referral/claim',
        # Статус приглашений (прогресс, друзья, факт привязки кода) — панель
        # «Приглашение» без него не знает, вводить код или уже поздно.
        '/api/referral/status',
        '/api/daily/state', '/api/daily/claim',
        '/api/leaderboard/top', '/api/leaderboard/push',
    )
    if path in game_routes:
        # Никакого тихого SQLite вместо настроенного PostgreSQL: иначе друзья
        # и прогресс окажутся в локальном файле и потеряются при деплое.
        if store._pg_dsn():
            store._init_db()
            if store._MODE != 'postgres':
                return 503, {'ok': False, 'error': 'database_unavailable'}
        elif os.environ.get('CHAT_ALLOW_SQLITE', '0') != '1':
            # В бою и в проде — только PostgreSQL. SQLite разрешается явно
            # (CHAT_ALLOW_SQLITE=1) для локальных прогонов и автотестов.
            return 503, {'ok': False, 'error': 'database_not_configured'}
        else:
            store._init_db()
        store.ensure_game_tables()
        try:
            if path == '/api/session/login':
                # Вход в аккаунт: сервер запоминает устройство и говорит, занят
                # ли аккаунт другим устройством (один активный вход).
                store.profile_touch(
                    uid,
                    str(data.get('nick', '') or ''),
                    data.get('avatar_id') or None,
                    str(data.get('frame_id', '') or ''),
                    str(data.get('friend_code', '') or ''),
                )
                state = store.session_login(
                    uid,
                    data.get('device_id', ''),
                    data.get('device_name', ''),
                    data.get('platform', ''),
                )
                return 200, {'ok': True, 'data': state, 'active': state.get('active', True)}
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
                revision = data.get('revision')
                if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
                    return 400, {'ok': False, 'error': 'invalid_revision'}
                result = store.progress_put(uid, payload, str(data.get('device_id', '') or ''), revision)
                if not result.get('ok'):
                    return (409 if result.get('conflict') else 400), {'ok': False, **result}
                return 200, {'ok': True, 'revision': result['revision'], 'updated_at': result['updated_at'],
                             'stored_keys': result.get('stored_keys', []),
                             'filtered_local_only': bool(result.get('filtered_local_only', False))}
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
                if isinstance(data.get('uids'), list):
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
            if path == '/api/leaderboard/top':
                # Топ по рейтингу + своя строка. limit ограничиваем на сервере,
                # чтобы клиент не мог запросить всю таблицу одним запросом.
                try:
                    limit = int(data.get('limit', 100))
                except (TypeError, ValueError):
                    limit = 100
                board = store.leaderboard_top(limit, uid)
                return 200, {'ok': True, 'data': board}
            if path == '/api/leaderboard/push':
                # Свою строку клиент обновляет после боя или смены ника.
                # Рейтинг и число побед сервер PvP пишет сам, поэтому из
                # клиентского запроса их не берём — иначе их можно накрутить.
                # Из клиентского запроса берём только витрину (ник, аватар,
                # косметику). Рейтинг и счётчики побед пишет сам PvP-сервер
                # по итогам боя — накрутить их запросом нельзя.
                profile = store.profile_get(uid) or {}
                try:
                    profile_rating = int(profile.get('rating', 0) or 0)
                except (TypeError, ValueError):
                    profile_rating = 0
                store.leaderboard_upsert(
                    uid,
                    nick=str(profile.get('nick', '') or data.get('nick', ''))[:64],
                    avatar_id=int(profile.get('avatar_id', 1) or 1),
                    cosmetic_frame=str(profile.get('cosmetic_frame', '') or ''),
                    cosmetic_title=str(profile.get('cosmetic_title', '') or ''),
                    # Игроки, игравшие до перехода на PostgreSQL, сохраняют
                    # свой рейтинг при первом же обновлении карточки.
                    rating_if_empty=profile_rating,
                )
                return 200, {'ok': True, 'data': store.leaderboard_top(100, uid)}
            if path == '/api/daily/claim':
                expect = data.get('day', -1)
                if isinstance(expect, bool) or not isinstance(expect, (int, float)):
                    expect = -1
                migrate = data.get('migrate') if isinstance(data.get('migrate'), dict) else None
                ok, reason, state = store.daily_claim(uid, int(expect), migrate=migrate)
                return (200 if ok else 400), {'ok': ok, 'reason': reason, 'data': state}
            if path == '/api/referral/status':
                return 200, {'ok': True, 'data': store.referral_status(uid)}
            if path == '/api/referral/bind':
                # Код друга активируется ОДИН раз. Награду (5 алмазов + 1 редкая
                # карта) выдаём только при первой привязке: журнал
                # referral_bind_rewards помнит факт выдачи, поэтому повторный
                # запрос с любого устройства вернёт already_bound и без награды.
                inviter = str(data.get('inviter_uid', '') or '')
                ok, reason, extra = store.referral_bind(
                    uid, inviter, str(data.get('invitee_nick', '') or 'Player'),
                )
                if not ok:
                    return 400, {'ok': False, 'error': reason}
                reward: dict = {}
                if store.referral_register_bind(uid, inviter):
                    reward = store.referral_bind_reward()
                return 200, {'ok': True, 'reward': reward, 'first_time': bool(reward)}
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
    elif os.environ.get('CHAT_ALLOW_SQLITE', '0') != '1':
        return 503, {'ok': False, 'error': 'database_not_configured'}
    else:
        store._init_db()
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
        # Дружеский чат: маршруты фронтенда. Хранилище (friend_messages,
        # make_chat_id, счётчик unread) уже есть в chat_store — добавлены роуты.
        if path == '/api/chat/messages':
            peer = text('peer_uid', 128).strip()
            if not peer:
                raise ValueError('invalid_input')
            limit = data.get('limit', 50)
            if isinstance(limit, bool) or not isinstance(limit, int):
                limit = 50
            return 200, {'ok': True, 'items': store.get_messages(uid, peer, limit)}
        if path == '/api/chat/send':
            # store.send_message сам валидирует участников (нельзя писать
            # себе) и обрезает текст по MAX_MESSAGE_LEN.
            try:
                message = store.send_message(uid, text('to_uid', 128),
                                             text('text', 4000),
                                             text('from_nick', 64))
            except ValueError as exc:
                return 400, {'ok': False, 'error': str(exc) or 'invalid_input'}
            return 200, {'ok': True, 'message': message}
        if path == '/api/chat/read':
            peer = text('peer_uid', 128).strip()
            if not peer:
                raise ValueError('invalid_input')
            store.mark_read(uid, peer)
            return 200, {'ok': True}
        if path == '/api/chat/conversations':
            limit = data.get('limit', 20)
            if isinstance(limit, bool) or not isinstance(limit, int):
                limit = 20
            return 200, {'ok': True, 'items': store.get_conversations(uid, limit)}
        # Аналитика: пакет из локальной очереди клиента. Порог 100 —
        # защита от раздувания: очередь клиента режет батчи по 25.
        # Логика (валидация, обрезка props) — серверная, клиентским данным не доверяем.
        if path == '/api/analytics/event':
            raw_events = data.get('events')
            if not isinstance(raw_events, list) or not raw_events:
                return 400, {'ok': False, 'error': 'invalid_events'}
            clean: list[tuple[str, str, int]] = []
            for e in raw_events[:100]:
                if not isinstance(e, dict):
                    continue
                name = str(e.get('name', '') or '').strip()[:64]
                if not name:
                    continue
                props = e.get('props', {})
                if not isinstance(props, dict):
                    props = {}
                try:
                    props_s = json.dumps(props, ensure_ascii=False,
                                         separators=(',', ':'))
                except (TypeError, ValueError):
                    props_s = '{}'
                if len(props_s) > 4096:
                    props_s = json.dumps(
                        {'_truncated': True, 'size': len(props_s)},
                        separators=(',', ':'),
                    )
                try:
                    ts = int(e.get('ts', 0) or 0)
                except (TypeError, ValueError):
                    ts = 0
                clean.append((name, props_s, ts))
            if not clean:
                return 400, {'ok': False, 'error': 'no_valid_events'}
            stored = store.analytics_insert(
                uid, str(data.get('platform', '') or ''), clean)
            return 200, {'ok': True, 'stored': stored}
        if path == '/api/clan/my':
            # Свой клан: участники, заявки, приглашения — одна вкладка «Участники».
            return 200, {'ok': True, 'data': store.clan_my(uid)}
        if path == '/api/clan/search':
            # Параметры клиента: q / type / region / max_trophies. Пустые type и
            # region означают «все типы» и «любой регион», -1 — без лимита трофеев.
            def _search_arg(key, limit=64):
                value = data.get(key, '')
                return str(value)[:limit] if isinstance(value, (str, int)) else ''
            try:
                max_trophies = int(data.get('max_trophies', -1))
            except (TypeError, ValueError):
                max_trophies = -1
            items = store.clan_search(_search_arg('q'), _search_arg('type', 16),
                                      _search_arg('region', 16), max_trophies)
            return 200, {'ok': True, 'items': items}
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


# --------------------------------------------------------------- HTTP-фронт --
# Весь HTTP (POST /api/*, GET-админка, WebSocket-апгрейд) обслуживает один
# фронт-сервер. Websockets 14+ принимает только HTTP-запросы без тела и на
# Content-Length > 0 молча закрывает соединение — именно это давало
# 502 Bad Gateway на каждый /api/-запрос (промокоды, кланы, чат, профиль).
# Поэтому фронт — обычный asyncio-сервер: он сам читает тело, сам отвечает на
# /api/* и прокидывает WebSocket-апгрейд во внутренний PvP-сервер на loopback.
import hmac
import http as _http


def _reason(status: int) -> str:
    try:
        return _http.HTTPStatus(status).phrase
    except Exception:
        return "OK"


async def _write(connection, status: int, body: bytes, content_type: str) -> None:
    head = (
        f"HTTP/1.1 {status} {_reason(status)}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    connection.write(head + body)
    try:
        await connection.drain()
    except (ConnectionError, OSError):
        pass


async def _read_request(reader, writer):
    """Читает start-line и заголовки. Возвращает (method, target, headers) или None."""
    try:
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), TIMEOUT)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError) as exc:
        if os.environ.get("PVP_FRONT_TRACE") == "1":
            print(f"[front] header read failed: {type(exc).__name__}", flush=True)
        return None
    lines = raw[:-4].split(b"\r\n")
    if not lines:
        return None
    try:
        method, target, version = lines[0].decode("ascii").split(" ")
    except (ValueError, UnicodeDecodeError):
        return None
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if b":" not in line:
            continue
        name, value = line.split(b":", 1)
        headers[name.decode("latin-1").strip().lower()] = value.decode("latin-1").strip()
    return method.upper(), target, headers


async def _proxy_raw(reader, writer, raw: bytes, upstream_port: int) -> None:
    """Прокидывает уже прочитанные байты во внутренний сервер и обратно."""
    try:
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", upstream_port)
    except (ConnectionError, OSError):
        await _write(writer, 503, b'{"ok":false,"error":"upstream_unavailable"}',
                     "application/json; charset=utf-8")
        return
    up_writer.write(raw)
    try:
        await up_writer.drain()
    except (ConnectionError, OSError):
        pass
    a = asyncio.create_task(_copy(reader, up_writer))
    b = asyncio.create_task(_copy(up_reader, writer))
    await asyncio.wait({a, b}, return_when=asyncio.FIRST_COMPLETED)
    for task in (a, b):
        if not task.done():
            task.cancel()
    await asyncio.gather(a, b, return_exceptions=True)
    for closer in (up_writer, writer):
        try:
            closer.close()
        except (OSError, RuntimeError):
            pass



async def _read_chunked_body(reader, limit: int) -> bytes:
    """Читает тело в Transfer-Encoding: chunked.

    Прокси alwaysdata присылает POST именно так. Раньше фронт искал только
    Content-Length, отвечал 400/обрывал соединение, и игрок видел 502 Bad
    Gateway на КАЖДОМ /api/-запросе с телом. Здесь тело дочитывается
    полностью (с пределом limit), и только потом формируется ответ.
    """
    total = bytearray()
    while True:
        try:
            line = await asyncio.wait_for(reader.readuntil(b"\r\n"), TIMEOUT)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
            return bytes(total)
        size_token = line.strip().split(b";", 1)[0]
        try:
            size = int(size_token, 16)
        except ValueError:
            return bytes(total)
        if size == 0:
            # Завершающий блок: дочитываем необязательные трейлеры до пустой строки.
            while True:
                try:
                    trailer = await asyncio.wait_for(reader.readuntil(b"\r\n"), TIMEOUT)
                except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
                    break
                if trailer in (b"\r\n", b""):
                    break
            return bytes(total)
        if len(total) + size > limit:
            raise ValueError("body_too_large")
        try:
            total += await asyncio.wait_for(reader.readexactly(size), TIMEOUT)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError):
            return bytes(total)
        # CRLF после блока данных.
        try:
            await asyncio.wait_for(reader.readexactly(2), TIMEOUT)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError):
            return bytes(total)


async def front_handler(reader, writer, upstream_port, verify, store, token: str = "") -> None:
    """Один HTTP-запрос: /api/* → шлюз, WebSocket → PvP-сервер, /restart → сигнал."""
    parsed = await _read_request(reader, writer)
    if parsed is None:
        writer.close()
        return
    method, target, headers = parsed
    raw_head = (f"{method} {target} HTTP/1.1\r\n" +
                "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n").encode("latin-1")

    upgrade = headers.get("upgrade", "").lower()
    if upgrade == "websocket":
        await _proxy_raw(reader, writer, raw_head, upstream_port)
        return

    path = urlsplit(target).path
    if method == "POST" and path.startswith("/api/"):
        limit = body_limit_for(path)
        chunked = "chunked" in headers.get("transfer-encoding", "").lower()
        body = b""
        if chunked:
            try:
                body = await _read_chunked_body(reader, limit)
            except ValueError:
                await _write(writer, 413, b'{"ok":false,"error":"body_too_large"}',
                             "application/json; charset=utf-8")
                writer.close()
                return
        else:
            length = headers.get("content-length", "")
            if not length.isdigit():
                # Тело без длины: HTTP/1.0-стиль «до закрытия» — читаем, что есть.
                try:
                    body = await asyncio.wait_for(reader.read(limit), TIMEOUT)
                except (asyncio.TimeoutError, OSError):
                    body = b""
            else:
                body_len = int(length)
                if body_len > limit:
                    await _write(writer, 413, b'{"ok":false,"error":"body_too_large"}',
                                 "application/json; charset=utf-8")
                    writer.close()
                    return
                try:
                    body = await asyncio.wait_for(reader.readexactly(body_len), TIMEOUT) if body_len else b""
                except (asyncio.IncompleteReadError, asyncio.TimeoutError):
                    writer.close()
                    return
        if headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            await _write(writer, 415, b'{"ok":false,"error":"content_type"}',
                         "application/json; charset=utf-8")
            writer.close()
            return
        status, value = await dispatch_post(path, headers, body, verify, store)
        await _write(writer, status, json.dumps(value, ensure_ascii=False).encode("utf-8"),
                     "application/json; charset=utf-8")
        writer.close()
        return

    if method == "GET" and path.rstrip("/") == "/api/clan/search":
        # Клиент ищет клан обычным GET со строкой запроса; тело у GET нет,
        # поэтому параметры (q/type/region) разбираем из URL.
        from urllib.parse import parse_qs
        params = {k: v[0] for k, v in parse_qs(target.split("?", 1)[1] if "?" in target else "").items()}
        query = {"authorization": headers.get("authorization", "")}
        status, value = await dispatch_post(path, query,
                                           json.dumps(params).encode("utf-8"), verify, store)
        await _write(writer, status, json.dumps(value, ensure_ascii=False).encode("utf-8"),
                     "application/json; charset=utf-8")
        writer.close()
        return

    if path.rstrip("/") == "/restart" and token:
        query = (target.split("?", 1)[1] if "?" in target else "")
        given = ""
        for part in query.split("&"):
            if part.startswith("token="):
                given = part[6:]
        if not hmac.compare_digest(given, token):
            await _write(writer, 403, b"forbidden\n", "text/plain; charset=utf-8")
            writer.close()
            return
        # Перезапуск делает сам PvP-сервер: прокидываем ему запрос как есть.
        await _proxy_raw(reader, writer, raw_head, upstream_port)
        return

    # Всё остальное (админка, /stats, /logs, /healthz, favicon) — во внутренний сервер.
    await _proxy_raw(reader, writer, raw_head, upstream_port)


async def start_front(host: str, port: int, upstream_port: int, verify, store,
                      token: str = "") -> asyncio.Server:
    """Поднимает HTTP-фронт. Адрес и порт — те, что дал хостинг."""
    store._init_db()

    async def _client(reader, writer):
        try:
            await front_handler(reader, writer, upstream_port, verify, store, token)
        except (ConnectionError, OSError):
            pass
        except Exception as exc:  # один запрос не должен ронять фронт
            print(f"[gateway] request failed: {exc}")
            try:
                writer.close()
            except (OSError, RuntimeError):
                pass

    return await asyncio.start_server(_client, host, port)
