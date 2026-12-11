# PvP-сервер Tower Defense

`pvp_server.py` — единственный сервер, который нужен игре: матчмейкинг публичных
режимов, приватные лобби по коду и релей боя. Работает на `websockets`.

```bash
pip install websockets
python3 pvp_server.py                 # 0.0.0.0:8765
python3 pvp_server.py --port 9000     # другой порт
python3 pvp_server.py --grace 10      # окно на возвращение в бой, секунды
```

Клиент игры стучится только в боевой адрес `wss://towerdefence.alwaysdata.net`
(alwaysdata, WebSocket по TLS). Запасного адреса на `127.0.0.1` в игре больше нет:
если сервер недоступен, игрок видит сообщение «Сервер не ответил» и поиск
завершается — никаких тихих попыток достучаться до локального порта.

Адрес можно переопределить без пересборки: переменная окружения `PVP_SERVER`
или файл `user://server.json` вида `{"url": "wss://…"}`. Так же поднимают тесты:
`Tests/run_online_tests.sh` экспортирует `PVP_SERVER=ws://127.0.0.1:8765`.

Облачный прогресс (Firebase): что включить в консоли Firebase, какие правила
опубликовать и как ведёт себя выбор «устройство / облако» — `Server/FIRESTORE_SETUP.md`,
правила — `Server/firestore.rules`.

Как развернуть сервер на alwaysdata — **`Server/DEPLOY_ALWAYSDATA.md`**
(SSH, venv, загрузка файлов, создание сайта типа WebSocket, проверка через `101`).
Какие ещё есть хостинги и их ограничения — `Server/HOSTING.md`.

Зависимости: `Server/requirements.txt` (`websockets>=14` — нужен новый API
`process_request`/`respond` для HTTP-эндпоинтов `/healthz` и `/stats`). На хостингах адрес и порт
приходят в переменных окружения `IP` и `PORT` — сервер слушает их сам, флаги
`--host/--port` нужны только для локального запуска.

## HTTP-фронт и /api/* (важно)

`pvp_server.py` поднимает **два слушателя в одном процессе**:

* `IP:PORT` (порт из окружения хостинга) — HTTP-фронт: `POST /api/*`, админка
  `/?token=…`, `/stats`, `/logs`, `/battles`, `/healthz`, `/restart`,
  а WebSocket-апгрейд прокидывается внутрь;
* `127.0.0.1:(PORT+1)` — сам WebSocket-движок (`websockets>=14`).

Причина: `websockets` 14+ принимает только HTTP-запросы **без тела** и молча
закрывает соединение, если в запросе есть `Content-Length > 0`. Через прокси
alwaysdata это выглядело как `502 Bad Gateway` на каждом `/api/*`-запросе
(промокод, клан, чат друзей, профиль, сессия), причём без строчки в логе
сервера. Теперь тело POST читает фронт (`http_gateway.front_handler`), а не
библиотека. Отключить фронт: `PVP_HTTP_FRONT=0`.

Маршруты `POST /api/*`:

| Маршрут | Что делает |
|---|---|
| `/api/session/login` | вход в аккаунт: запоминает устройство, отвечает `replaced` (один активный вход) |
| `/api/session/touch` | «я ещё тут»; `active=false` — аккаунт занят другим устройством |
| `/api/session/end`, `/api/session/state` | выход из игры / кто держит аккаунт |
| `/api/profile/get`, `/api/profile/save` | витрина: ник, аватар, рамка, **код друга** |
| `/api/clan/*`, `/api/promo/redeem`, `/api/chat/*`, `/api/referral/*` | клан, промокоды, чат друзей, рефералы |
| `/api/progress/*`, `/api/friends/*`, `/api/gifts/*`, `/api/duel/*`, `/api/daily/*` | прогресс, друзья, подарки, дуэли, ежедневные награды |

### Код друга в PostgreSQL

Витрина профиля живёт в `player_profiles`, и `friend_code` теперь **всегда
заполнен**: клиент присылает свой код (`#12345678`) при входе/активности, а если
кода нет, сервер выдаёт свободный сам (поиск идёт по таблице, занятый код
второму игроку не достаётся). Поиск: `POST /api/profile/get {"code": "#12345678"}`.

Старые базы обновляются автоматически: `_ensure_profile_columns()` досоздаёт
недостающие колонки через `ALTER TABLE` и уникальный индекс по `friend_code`.

### Один активный вход

Таблица `player_sessions` (uid → device_id, session_id, last_seen). При входе
`/api/session/login` с другого устройства возвращает `replaced: true` и
`previous_device`; прежнее устройство при следующей проверке получает
`active: false` и само выходит из аккаунта. Окно активности —
`PVP_SESSION_ACTIVE_WINDOW` (по умолчанию 300 с). Firestore-поле
`active_session_id` остаётся вторичным путём.

## Что умеет сервер сейчас

| Возможность | Как это выглядит |
|---|---|
| **Версия протокола** | Клиент первым шлёт `hello {v, build, token, nick}`; сервер отвечает `hello_ok {v, auth, my_id}`. Если версия клиента ниже минимальной — `update_required` и закрытие с кодом `4406`: старый клиент честно узнаёт, что игру надо обновить, вместо странных ошибок. Пока `PVP_ALLOW_LEGACY_CLIENTS=1`, сборки без `hello` обслуживаются как гости |
| **Аутентификация** | `hello.token` — Firebase ID-token. Сервер проверяет его через `accounts:lookup` (нужен `PVP_FIREBASE_API_KEY`), кэширует результат 10 минут и выдаёт стабильный `my_id` вида `u_<uid>`. Один аккаунт — одно активное соединение: старое закрывается кодом `4402` |
| **Гости** | Без токена игрок входит как `g_<uuid>`; отключается переменной `PVP_ALLOW_GUESTS=0`, а `PVP_REQUIRE_AUTH=1` пускает только с токеном |
| **Античит** | Сервер сам проверяет `update_state`: числа в разумных пределах, волна не откатывается и не прыгает (`PVP_AC_MAX_WAVE_JUMP`), не больше `PVP_AC_MAX_TOWERS` башен, частота `spell_cast` ограничена, а `game_over` может объявить только сам проигравший. Нарушение → `anticheat_warning {reason, strikes, limit}` и состояние не пересылается сопернику; после `PVP_AC_STRIKES` (3) — дисквалификация, победа честному, сокет закрывается кодом `4403` |
| **Защита** | `max_size` на пакет (`PVP_MAX_MSG_BYTES`), token bucket на частоту сообщений (`PVP_MAX_MSG_PER_SEC`), лимиты `PVP_MAX_CLIENTS` и (по желанию) `PVP_MAX_PER_IP`, ответы `server_full`/`too_many_connections`/`payload_too_large` |
| **Наблюдаемость** | HTTP `GET /healthz` → `200 ok`; `GET /stats` → JSON: онлайн, комнаты, очереди, счётчики, агрегаты по режимам. Логи — по строке на событие (`PVP_LOG_JSON=1` для JSON), раз в `PVP_LOG_HEARTBEAT` секунд — строка `heartbeat` |
| **Аккуратное завершение** | SIGTERM/SIGINT → всем игрокам `close(1012, "server_restart")`, в лог `shutdown_done` — при перезапуске сайта на alwaysdata игроки получают понятный код, а не обрыв |
| **Горячий перезапуск** | SIGHUP (поле alwaysdata «Signal … hot restart»): сокеты закрываются, затем `execv` — тот же процесс, тот же порт, свежий код и чистое состояние |
| **IPv6 и адрес** | Слушает `IP` из окружения; если переменной нет — `::` (IPv6, требование alwaysdata) **и** `0.0.0.0` для локальных прогонов; порт — из `PORT` (по умолчанию `8765`) |
| **Баланс по данным** | Каждая битва пишется в `~/pvp_stats/battles.jsonl`: режим, длительность, максимальная волна, остаток HP, число башен и заклинаний, причина финала. Отчёт — `python3 Server/analyze_battles.py` |

### Переменные окружения

Полный список с пояснениями — в шапке `Server/pvp_server.py`. Самые нужные:
`PVP_GRACE_SECONDS`, `PVP_FIREBASE_API_KEY`, `PVP_REQUIRE_AUTH`,
`PVP_ALLOW_GUESTS`, `PVP_STATS_TOKEN`, `PVP_AC_STRIKES`, `PVP_LOG_FILE`; `IP` и `PORT`
подставляет сам хостинг (alwaysdata даёт IPv6-адрес и порт `8100`).

### Наблюдаемость

- `GET /healthz` — `ok` (без токена), для мониторинга;
- `GET /` и `/admin` — живая админ-панель: кто онлайн, кто в поиске, какие бои идут,
  лобби, режимы боёв со статистикой, история боёв, журнал (обновление каждые 2 с);
- `GET /stats` — то же в JSON; `GET /battles?limit=N` — история боёв из JSONL;
- `GET /logs?lines=N` — хвост журнала; `POST /restart` — hot restart (нужен `PVP_STATS_TOKEN`);
- свой журнал в файл: `PVP_LOG_FILE=/home/towerdefence/pvp_logs/server.log`.

Обновление файлов на сервере — `Server/update_server.bat` (спрашивает только пароль).

### Подбор соперников (рейтинг)

У каждого игрока есть рейтинг Эло. Новый аккаунт начинает с `PVP_RATING_START=0`
и **ниже нуля не опускается** (`PVP_RATING_MIN=0`). Уровень славы в стартовый
рейтинг не входит: очки даёт только бой. Рейтинг считается один — на сервере;
клиент принимает его как есть и зеркалит в профиль. Очки за бой:
победа `+20…+30` (`PVP_RATING_WIN_MIN/MAX`), поражение `−15…−23`
(`PVP_RATING_LOSS_MIN/MAX`). Внутри диапазона двигают два фактора: сила соперника
(апсет ценится) и **длительность боя** — за долгую победу дают больше, за долгое
поражение снимают меньше. Вес времени `PVP_RATING_TIME_WEIGHT=0.4`, границы
«быстрый/долгий бой» — `PVP_RATING_TIME_FAST_S=180` и `PVP_RATING_TIME_LONG_S=900`.
Ничья — 0.

**Общий рейтинг игроков живёт в Firebase** (коллекция `leaderboard`, документ на
аккаунт: ник, аватар, рейтинг, уровень, победы). Клиент пишет туда своё число
(его считает сервер и присылает в `hello_ok`/`game_finished`), а читают все экраны:
окно «Весь рейтинг» и карточка на вкладке «Лидеры». Так список, профиль друга и
своя карточка всегда совпадают. Сообщение ниже сервер отдаёт для панели `/stats`
и для отладки — игра его больше не использует.

WebSocket-сообщения `leaderboard` больше нет: игра общий рейтинг из него не берёт
(его отдают Firebase и `/stats`), поэтому и код на сервере убран — осталась только
функция `leaderboard_payload()` для панели.

Пары собираются по силе, а не «первый пришёл — первый сыграл»: из очереди
выбирается пара с наименьшим разрывом рейтинга, которая проходит по окну.
Окно `PVP_MATCH_WINDOW=120` сразу после входа в поиск и растёт на
`PVP_MATCH_WINDOW_GROWTH=80` за каждую секунду ожидания (потолок
`PVP_MATCH_MAX_WINDOW=1500`). Если за `PVP_MATCH_FORCE_AFTER=30` секунд ровной пары
нет, игрок попадает к ближайшему по силе — чтобы не висеть в поиске. Очередь
пересматривается фоновым матчмейкером каждые `PVP_MATCH_TICK=2` секунды, поэтому
пара находится и без «толчка» от нового игрока. Дуэли по коду рейтинг не учитывают.

Рейтинги аккаунтов лежат в `PVP_RATING_FILE` (по умолчанию
`~/pvp_stats/ratings.json`) и переживают перезапуск; гостевые записи живут только
в памяти. Аккаунт попадает в файл **сразу при входе** (не только после боя), вместе
с ником и уровнем славы: на alwaysdata процесс останавливается, когда сайт
простаивает, и раньше из-за этого общий рейтинг схлопывался до одного игрока —
«1 место из 1» у каждого. Перед выдачей таблицы сервер сверяет `mtime` файла и
доливает в память игроков, которых нет в текущем процессе (`reload_ratings_if_changed`),
поэтому общий рейтинг одинаков в любом процессе и после перезапуска. Клиент
регистрируется на сервере сразу после входа в аккаунт (не только при открытии
рейтинга или боя) — так в таблицу попадают все зарегистрированные игроки. Таблица лидеров и рейтинг каждого игрока видны в панели (`/stats` →
`leaderboard`, `players[].rating`), а игроку его рейтинг приходит в `hello_ok` и
`match_found`; клиент сразу переписывает его в Firebase.

### Генерация волн

Сервер сам генерирует набор волн для каждой комнаты по её id
(`generate_waves(room_id)`, 40 волн) — поэтому каждая сессия уникальна, а у обоих
игроков волны одинаковые. Правила те же, что в клиенте (`Systems/WaveGenerator.gd`):
окаменение (`BOSS_1`) не раньше 8-й волны; после 25-й волны с шансом 30% выходят
два босса, вторым не идут `BOSS_1`, `BOSS_4`, `BOSS_7`, `BOSS_11`, `BOSS_13`.
Дальше 40-й волны клиент продолжает генерацию сам — тоже по сиду комнаты.

### Протокол (клиент → сервер)

`hello`, `find_match {mode, host}`, `cancel_search`, `ready`, `update_state`,
`spell_cast`, `game_over {loser_id}` (только свой id), `leave_room`,
`rejoin {room_id, player_id}`, `ping`/`heartbeat`.

### Протокол (сервер → клиент)

`hello_ok`, `update_required`, `auth_failed`, `match_found`, `lobby_state`,
`lobby_not_found`/`lobby_closed` (причины: `no_lobby`, `host_left`, `expired`,
`lobby_full`, `code_busy`, `bad_code`), `game_start`, `opponent_state`,
`opponent_spell_cast`, `opponent_disconnected`/`opponent_reconnected`,
`rejoin_ok`/`rejoin_failed`, `game_finished {winner_id, reason}` (`reason`:
`game_over`, `base_destroyed`, `opponent_lost`, `left_room`,
`opponent_left_lobby`, `anticheat`), `anticheat_warning`, `search_timeout`,
`server_full`, `too_many_connections`, `payload_too_large`, `pong`.

## Что было не так в прежней версии сервера

| Проблема | Следствие | Как исправлено |
|---|---|---|
| `normalize_mode()` сводил любой неизвестный режим к `classic` | Приватные лобби (`duel:XXXXXX`) и режим `modifiers` попадали в общую очередь classic: игроки из лобби могли встретить случайного соперника | Режим сохраняется как есть, `duel:CODE` идёт в отдельную очередь на каждый код |
| Лобби нигде не хранились | Гость входил в код, которого уже нет, и висел в поиске вечно | Реестр `LOBBIES`: хост регистрирует лобби, гость получает `lobby_not_found` |
| Выход хоста ничего не сообщал | Второй игрок ждал призрака | `lobby_closed`/`lobby_not_found` с причиной (`host_left`, `no_lobby`, `expired`, `lobby_full`, `code_busy`) |
| Не было релея `spell_cast` | Заклинания соперника не отображались | Добавлена трансляция `opponent_spell_cast` |
| Обрыв связи = мгновенная победа соперника | Один потерянный пакет убивал бой | Окно `GRACE_SECONDS` (по умолчанию 20 с) + `rejoin` |
| Не было уборки «мусора» | Отключившиеся клиенты копились в очередях | `sweeper()` чистит очереди, лобби и протухшие записи |

## Жизненный цикл приватного лобби

1. **Хост**: `find_match {mode: "duel:ABC123", host: true}`
   → сервер создаёт `LOBBIES["ABC123"]` и ставит хоста в очередь `duel:ABC123`;
   ответ `lobby_state {code, waiting: true}`.
2. **Гость**: `find_match {mode: "duel:ABC123", host: false}`
   → если лобби нет / хост уже ушёл / код занят — ответ
   `lobby_not_found {code, reason}` и гость **не** остаётся в очереди;
   если лобби живо — оба игрока получают `match_found` (хост `player_index = 0`).
3. **Хост вышел, гость уже в лобби**: гость получает
   `game_finished {winner_id: гость, reason: "opponent_left_lobby"}`.
4. **Хост нажал «Выйти из лобби»**: `cancel_search` → `lobby_closed {reason: "host_left"}`
   для ожидающего гостя.
5. **Хост создал лобби и не дождался**: лобби умирает вместе с соединением хоста
   либо по TTL (`LOBBY_TTL_SECONDS`, 5 минут) — второй игрок получит
   `lobby_not_found`, а на экране лобби появится «Это лобби больше не существует».
6. **Бой пошёл**: комната удаляется вместе с лобби при `game_finished`.

Лобби и комнаты живут **в памяти процесса**: перезапуск сервера закрывает все
активные лобби (для них это «лобби больше не существует»). Диск/Firebase не
используются — Firestore отвечает только за аккаунты, друзей и приглашения
на дуэль, а не за состояние боёв.

## Обрыв связи в бою

```
игрок отвалился → сопернику: opponent_disconnected {grace_seconds}
                → таймер GRACE_SECONDS
игрок вернулся  → rejoin {room_id, player_id} → rejoin_ok (+ opponent_reconnected)
таймер истёк   → game_finished {winner_id: выживший, reason: "opponent_lost"}
```

Клиент сам делает до трёх попыток переподключения (по 2 секунды) и показывает
баннер «Связь потеряна. Переподключаемся…». Если вернуться не удалось —
предлагает выйти в меню и не трогает рейтинг.

## Протокол

### Клиент → сервер

| Сообщение | Поля |
|---|---|
| `find_match` | `mode` (`classic`/`mirror`/`modifiers`/`duel:CODE`), `host` (только для лобби) |
| `cancel_search` | `mode` (необязательно) |
| `ready` | `room_id` |
| `update_state` | `room_id`, `hp`, `money`, `wave`, `towers`, `enemies`, `effects` |
| `spell_cast` | `room_id`, `spell_id`, `x`, `y`, `radius`, `from_x`, `from_y` |
| `game_over` | `room_id`, `loser_id` |
| `leave_room` | `room_id` — «я выхожу осознанно», соперник сразу получает победу |
| `rejoin` | `room_id`, `player_id` (свой прежний id) |
| `ping` | — (держит очередь и лобби живыми) |

### Сервер → клиент

| Сообщение | Поля |
|---|---|
| `match_found` | `room_id`, `player_index`, `opponent_id`, `my_id`, `mode` |
| `lobby_state` | `code`, `waiting`, `guest_present` |
| `lobby_not_found` | `code`, `reason` |
| `lobby_closed` | `code`, `reason` |
| `game_start` | `mode`, `waves` |
| `opponent_state` | `hp`, `money`, `wave`, `towers`, `enemies`, `effects` |
| `opponent_spell_cast` | `spell_id`, `x`, `y`, `radius`, `from_x`, `from_y` |
| `opponent_disconnected` | `room_id`, `grace_seconds` |
| `opponent_reconnected` | `room_id` |
| `rejoin_ok` / `rejoin_failed` | `room_id`, `player_index`, `opponent_id`, `my_id`, `mode`, `started`, `waves`, `opponent_state` / `reason` |
| `game_finished` | `winner_id`, `reason` (`game_over`, `base_destroyed`, `opponent_lost`, `left_room`, `opponent_left_lobby`) |
| `search_timeout` | — (игрок провисел в очереди дольше `QUEUE_TTL_SECONDS`) |
| `pong` | `ts` |

## Тесты

```bash
# Серверная часть без Godot (SQLite во временной папке, без PostgreSQL):
python3 Tests/server/test_api_sessions.py

# Клиентская часть (нужен Godot 4.4):
GODOT_BIN=/path/to/godot ./Tests/run_api_fix_tests.sh
```


```bash
python3 Tests/server/test_lobby_protocol.py
```

Проверяют: разделение режимов, приватные лобби и их закрытие, изоляцию от общей
очереди, релей состояния и заклинаний, победу по обрыву и успешный реконнект
(30 проверок). Скрипт сам поднимает сервер на свободном порту и гасит его.
