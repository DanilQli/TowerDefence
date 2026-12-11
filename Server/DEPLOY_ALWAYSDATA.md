# PvP-сервер на alwaysdata — пошаговая инструкция

Итоговый адрес, который будет использовать игра:

```
wss://towerdefence.alwaysdata.net
```

Сервер — обычный Python-процесс (`Server/pvp_server.py`), который слушает адрес и порт,
выданные хостингом в переменных окружения `IP` и `PORT`. alwaysdata принимает WebSocket
соединения на 443 порту, сам добавляет TLS (`wss://`) и проксирует их в наш процесс.

Данные аккаунта (из письма alwaysdata):

| Параметр | Значение |
|---|---|
| Аккаунт | `towerdefence` |
| Почта | `towerdefenceapp@gmail.com` |
| Панель | https://admin.alwaysdata.com |
| SSH / SFTP | `ssh-towerdefence.alwaysdata.net`, порт `22`, логин `towerdefence` |
| Сайт по умолчанию | `towerdefence.alwaysdata.net` (тип PHP, папка `~/www`) |

---

## Важно: какие файлы нужны серверу

Сервер работает как HTTP-фронт + WebSocket-движок в одном процессе:

| Файл | Зачем |
|---|---|
| `pvp_server.py` | WebSocket игры, матчмейкинг, HTTP-фронт (`/api/*`, админка, `/restart`) |
| `http_gateway.py` | обработчики `POST /api/*`: профиль, сессии, друзья, клан, прогресс |
| `chat_store.py` | всё хранилище PostgreSQL: чат, профили, сессии, кланы, промокоды |
| `clan_transactions.py`, `server_rewards.py` | серверная экономика (маршруты `/api/economy/*`, промокоды) |
| `requirements.txt` | зависимости (`websockets>=14`, `psycopg2-binary`) |

**Все шесть файлов должны лежать в одной папке** (`~/pvp`): `pvp_server.py`
импортирует `http_gateway` и `chat_store` оттуда же. Если на сервере нет
`http_gateway.py`, `/api/*` будет отвечать только базовыми маршрутами.

`Server/update_server.bat` заливает их все одной командой.

### HTTP-фронт (обязательно)

Начиная с этой версии `pvp_server.py` сам поднимает HTTP-фронт на `IP:PORT`
хостинга, а WebSocket-движок слушает loopback на `PORT+1`. Причина: `websockets`
14+ **не читает тело** POST-запроса и молча закрывает соединение, а прокси
alwaysdata из-за этого отвечал `502 Bad Gateway` на каждый `/api/*-запрос`
(промокод, клан, чат, профиль). Всегдаdata проксирует только один порт из
переменной `PORT`, поэтому фронт и движок живут в одном процессе.

Переменные (обычно менять не нужно):

| Переменная | По умолчанию | Что делает |
|---|---|---|
| `PVP_HTTP_FRONT` | `1` | `0` — выключить фронт (вернуться к схеме «один websockets-сервер») |
| `PVP_INTERNAL_PORT` | `PORT+1` | порт внутреннего WebSocket-движка (loopback) |
| `PVP_WS_DEBUG` | `0` | `1` — подробный лог HTTP/WebSocket-слоя |
| `PVP_SESSION_ACTIVE_WINDOW` | `300` | сколько секунд аккаунт считается «активным» на устройстве |

---

## 0. Что нужно сделать один раз: пароль и SSH

1. Зайдите в панель https://admin.alwaysdata.com (почта и пароль, выбранные при регистрации).
2. **Profile → Password** — смените пароль на длинный, если ещё не сделали: он же
   используется для SSH/SFTP.
3. **Remote access → SSH** — убедитесь, что SSH включён (по умолчанию включён).
   Опционально добавьте свой публичный ключ — тогда пароль спрашивать не будет.
4. **Environment → Python** — выберите версию 3.11+ (например 3.12). Это версия,
   которую запускает команда `python`. **Важно:** в alwaysdata команда `python3` может
   отсутствовать — используйте `python` (или полный путь из `Environment → Python`).
5. **Firebase → Project settings → General → Web API Key** — понадобится для проверки
   ID-token на сервере (шаг 5, переменная `PVP_FIREBASE_API_KEY`).

---

## 1. Подключиться по SSH

В терминале на компьютере:

```bash
ssh towerdefence@ssh-towerdefence.alwaysdata.net
```

Первый раз спросит `yes` на отпечаток ключа, затем пароль из панели.
Если SSH не работает, есть веб-терминал: https://ssh-towerdefence.alwaysdata.net

Проверьте окружение:

```bash
pwd                 # /home/towerdefence
python --version    # 3.12.x
```

---

## 2. Подготовить папку и виртуальное окружение

```bash
mkdir -p ~/pvp
python -m venv ~/venv
~/venv/bin/pip install --upgrade pip
~/venv/bin/pip install "websockets>=14"
~/venv/bin/python -c "import websockets; print(websockets.__version__)"
```

Виртуальное окружение обязательно: системный Python на alwaysdata общий, ставить пакеты
в него нельзя.

---

## 3. Загрузить файлы сервера

Нужны два файла из проекта:

- `Server/pvp_server.py` — сам сервер;
- `Server/requirements.txt` — список зависимостей (для справки и обновлений).

**Вариант А — из терминала (проще всего).** На своём компьютере, из папки проекта:

```bash
scp Server/pvp_server.py Server/requirements.txt \
    towerdefence@ssh-towerdefence.alwaysdata.net:~/pvp/
```

**Вариант Б — через SFTP-клиент** (WinSCP, FileZilla, Cyberduck):
протокол SFTP, хост `ssh-towerdefence.alwaysdata.net`, порт 22, логин `towerdefence`,
пароль из панели → скопировать файлы в `/home/towerdefence/pvp`.

**Автоматически — двойным щелчком** по `Server/update_server.bat`: он сам заливает
`pvp_server.py`, `analyze_battles.py`, `requirements.txt`, проверяет синтаксис на
сервере, перезапускает его через `/restart` и проверяет `/healthz`. Спрашивает только
пароль от сервера. Токен можно не вводить каждый раз — положите рядом
`server_update.ini` с одной строкой:

```
set "TOKEN=ваш_PVP_STATS_TOKEN"
```

**Перетаскивание мышью** (как в PythonAnywhere) в alwaysdata работает только внутри
SFTP/FTP-клиента: в FileZilla слева «Local site», справа «Remote site» — файлы
перетаскиваются и заменяют старые с подтверждением. В самой веб-панели файлового
менеджера нет, поэтому браузерного drag&drop там не будет.

**Вариант В — прямо в SSH-сессии** (если файл опубликован по ссылке):

```bash
cd ~/pvp
curl -L -o pvp_server.py "https://ссылка_на_файл"
```

После загрузки:

```bash
ls -l ~/pvp
```

---

## 4. Быстрая проверка, что сервер вообще стартует

В SSH-сессии (это ручной тест, порт не тот, что даёт хостинг, — просто проверка кода):

```bash
cd ~/pvp
~/venv/bin/python pvp_server.py --host 127.0.0.1 --port 9000
```

Должно напечатать (формат — одна строка на событие):

```
[12:00:00] warn message=PVP_FIREBASE_API_KEY не задан — аутентификация по Firebase выключена
[12:00:00] server_started host=127.0.0.1 port=9000 protocol=2 require_auth=False allow_guests=True grace=20.0 stats_file=/home/towerdefence/pvp_stats/battles.jsonl
```

Проверить в соседнем окне SSH (по умолчанию сервер слушает и IPv6, и IPv4):

```bash
curl -s http://127.0.0.1:9000/healthz            # → ok
curl -s -g -6 "http://[::1]:9000/healthz"        # → ok (IPv6, как в проде)
curl -s http://127.0.0.1:9000/stats | head -30
```

Проверить hot restart, не трогая панель:

```bash
kill -HUP $(pgrep -f "pvp/pvp_server.py" | head -1)
sleep 1; curl -s http://127.0.0.1:9000/healthz    # снова ok
```

В логе будет `shutdown_begin reason=restart` → `restart_exec` → `server_started`.

Остановить: `Ctrl+C`. Если вместо этого `ModuleNotFoundError: websockets` — вернитесь к шагу 2
(пакет должен стоять в `~/venv`, а запускать нужно именно `~/venv/bin/python`).

---

## 5. Создать сайт в панели (главный шаг)

Панель → **Web → Sites** → **Add a site**.

1. **Addresses**: `towerdefence.alwaysdata.net`

   ⚠️ Если панель пишет «The following domains have an incorrect format: towerdefence» —
   значит введено только имя аккаунта. Нужно **полное доменное имя с точкой**:
   `towerdefence.alwaysdata.net` (без `https://`, без `/` в конце, без пробелов).
   Для домена всегдаdata адрес уже существует, добавлять его в **Domains** не требуется.
2. **Type**: `User program` — **если в списке типов нет «WebSocket»**

   В свежей панели alwaysdata отдельного типа «WebSocket» действительно может не быть:
   его заменил **User program** («запустить любой веб-сервер»). Это то, что нам нужно —
   alwaysdata сам поднимает наш процесс, даёт ему свой `IP`/`PORT` и проксирует
   WebSocket-апгрейд на него по HTTPS.

   ⚠️ **Не выбирайте «Python WSGI»**: это uWSGI, он рассчитан на короткие
   запрос-ответ и долгое соединение WebSocket не держит — игра будет отваливаться.
   «Static files» и «PHP» тоже не подходят (WebSocket они не проксируют).
3. **Program command** — ровно эта строка (без `--host`/`--port`):

   ```
   /home/towerdefence/venv/bin/python /home/towerdefence/pvp/pvp_server.py
   ```

   Панель поясняет: «программа должна слушать HTTP по IPv6 на `::` (или на адресе из
   переменной `IP`) и на порту из переменной `PORT`». Наш сервер так и делает:
   берёт `IP` из окружения, а если переменной нет — биндится на `::` (IPv6) и
   дополнительно на `0.0.0.0` (чтобы работало и локально). Порт берётся из `PORT`
   (в панели он обычно `8100`). Поэтому `--host`/`--port` указывать не нужно.
4. **Working directory**: `/home/towerdefence/pvp`
5. **Signal to send to your program to perform a hot restart** — выберите **`SIGHUP`**.

   Сервер этот сигнал поддерживает по-настоящему: закрывает сокеты игрокам
   (`close(1012)`), пишет в лог `shutdown_begin reason=restart` и перезапускает
   сам себя через `execv` — тот же процесс, тот же порт, свежий файл и чистое
   состояние. Если поле оставить пустым, alwaysdata просто остановит и запустит
   процесс заново — результат тот же, только чуть медленнее.
6. **Environment** — сюда добавляются переменные из таблицы ниже
   (`PVP_FIREBASE_API_KEY`, `PVP_STATS_TOKEN` и т.д.). `IP`/`PORT` добавлять не надо,
   их подставляет сам хостинг.
7. Остальные секции формы — значения ниже (§5.1), затем **Add**.

### 5.1. Все поля формы «Add a site» — что выбирать

| Секция | Поле | Значение | Почему |
|---|---|---|---|
| — | **Addresses** | `towerdefence.alwaysdata.net` | полное доменное имя, иначе ошибка формата |
| — | **Type** | `User program` | единственный тип, который поднимает наш процесс и проксирует WebSocket |
| — | **Program command** | `/home/towerdefence/venv/bin/python /home/towerdefence/pvp/pvp_server.py` | сервер сам берёт `IP` (IPv6) и `PORT` из окружения |
| — | **Working directory** | `/home/towerdefence/pvp` | там лежит `pvp_server.py` |
| — | **Signal … hot restart** | `SIGHUP` | сервер поддерживает: закрывает сокеты и поднимается заново тем же процессом |
| — | **Environment** | `PVP_FIREBASE_API_KEY=…` и др. по желанию | `IP`/`PORT` добавлять не нужно |
| **SSL** | **Force HTTPS** | выключено (можно включить позже) | игра всегда ходит по `wss://`; редирект `301` только мешает ручным проверкам через `ws://`/`http://` |
| **WAF** | **Profile** | **`None`** | WAF режет нестандартные запросы (в т.ч. апгрейд до WebSocket) и добавляет задержку — для игрового сервера он вреден |
| **WAF** | Rules / Paths / IP to exclude | оставить пустыми | не нужны при `Profile = None` |
| **Cache** | **Enable the cache** | выключено | кэш нужен статике; `/stats` и `/healthz` должны отдавать живое состояние |
| **Cache** | **Maximum TTL** | `3600` (по умолчанию, не используется) | — |
| **Logs** | **Log line format type** | по умолчанию (или `Common`) | `Filename` пустой = общий журнал `~/admin/logs/http/` |
| **Advanced** | **Idle time** | **`0`** | иначе процесс остановят после 30 минут простоя, и первый игрок будет ждать «холодного старта» |
| **Advanced** | **Exclude the path** (trim path) | выключено | адрес без пути; включать только в варианте `/wss` (см. ниже) |

### Важно про адрес «/» и PHP-заглушку

При регистрации alwaysdata уже создал сайт типа **PHP** на адресе
`towerdefence.alwaysdata.net` — именно он отдаёт страницу «This website is hosted by
alwaysdata». Один адрес с одним путём не может принадлежать двум сайтам, поэтому:

- **либо** удалите этот PHP-сайт (Web → Sites → у сайта PHP → Delete) и создайте
  WebSocket-сайт на том же адресе — тогда адрес игры `wss://towerdefence.alwaysdata.net`;
- **либо** оставьте PHP-сайт и создайте WebSocket-сайт на адресе
  `towerdefence.alwaysdata.net/wss` с включённым **Trim path** — тогда адрес игры
  `wss://towerdefence.alwaysdata.net/wss`
  (в этом случае в `Systems/NetworkManager.gd` в `SOCKET_URL` нужно дописать `/wss`).

Рекомендуется первый вариант: меньше настроек, адрес без пути.

### Если панель ругается, что адрес уже занят

`towerdefence.alwaysdata.net` при регистрации отдан сайту типа **PHP**
(страница «This website is hosted by alwaysdata»). Один адрес с одним путём не может
принадлежать двум сайтам — см. раздел ниже.

### Переменные окружения (по желанию)

Там же, в настройках сайта, можно добавить:

| Переменная | Смысл | По умолчанию |
|---|---|---|
| `PVP_GRACE_SECONDS` | сколько секунд даётся игроку на переподключение в бою | `20` |
| `PVP_FIREBASE_API_KEY` | Web API Key проекта Firebase — включает проверку ID-token | не задана |
| `PVP_REQUIRE_AUTH` | `1` — пускать только с аккаунтом (само включается, если задан ключ) | `0` |
| `PVP_ALLOW_GUESTS` | `0` — запретить игру без аккаунта | `1` |
| `PVP_STATS_TOKEN` | если задан, панель `/`, `/stats` и `/logs` открываются только по `?token=…` | не задан |
| `PVP_LOG_FILE` | свой файл журнала, например `/home/towerdefence/pvp_logs/server.log` | не задан |
| `PVP_AC_STRIKES` | сколько нарушений античита до дисквалификации | `3` |
| `PVP_MAX_CLIENTS` | максимум одновременных соединений | `400` |
| `PVP_LOG_JSON` | `1` — логи в JSON (удобно для сборщиков логов) | `0` |

Полный список — в шапке `Server/pvp_server.py`.

---

## 6. Проверка, что WebSocket живой

С любого компьютера (не обязательно из SSH):

```bash
curl -i -N --http1.1 \
  -H "Connection: Upgrade" \
  -H "Upgrade: websocket" \
  -H "Sec-WebSocket-Version: 13" \
  -H "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==" \
  https://towerdefence.alwaysdata.net
```

Ожидаемый ответ — первая строка `HTTP/1.1 101 Switching Protocols` и заголовки
`Upgrade: websocket`. Это значит, что TLS, прокси и наш процесс работают.

Если ответ `502`/`503` или соединение висит:

1. **Web → Sites →** ваш сайт → иконка 📄 **Logs** — там видно `Traceback`;
2. **Advanced → Processes → Web** — запущен ли процесс;
3. чаще всего причины: неверная команда (нет `/home/towerdefence/venv/bin/python`),
   пакет `websockets` не в venv, адрес сайта не совпадает с тем, что вы проверяете.

Дополнительно проверьте HTTP-эндпоинты (это же и есть мониторинг):

```bash
curl -s https://towerdefence.alwaysdata.net/healthz     # → ok
curl -s https://towerdefence.alwaysdata.net/stats | head -40
```

`/stats` показывает онлайн, комнаты, очереди, счётчики и агрегаты по режимам
(средняя/медианная волна, длительность, остаток HP) — по ним и правится баланс.

### Админ-панель и журналы

| Адрес | Что даёт |
|---|---|
| `https://towerdefence.alwaysdata.net/` | **живая панель**: кто онлайн, кто ищет матч, какие бои идут (волна и HP у каждого), открытые лобби, последние бои, журнал. Обновляется сама каждые 2 с |
| `/stats` | то же в JSON — для скриптов (`curl …/stats?token=…`) |
| `/logs?lines=200` | последние строки журнала |
| `/battles?limit=200` | история боёв из JSONL — переживает перезапуски |
| `/healthz` | `ok` — проверка живости (работает без токена) |

**Как включить журнал в файл** (2 минуты): панель alwaysdata → **Web → Sites** →
ваш сайт → вкладка **Environment** → поле *Name* / *Value* → добавьте
`PVP_LOG_FILE` = `/home/towerdefence/pvp_logs/server.log` → **Add** → **Restart** в
списке сайтов. Каталог `pvp_logs` создаётся сам (`update_server.bat` тоже его делает).
Проверка: `ls -l ~/pvp_logs/` — должен появиться `server.log`.

Свой журнал (рекомендуется) — добавьте в **Environment** сайта:

```
PVP_LOG_FILE=/home/towerdefence/pvp_logs/server.log
```

**Как закрыть панель от посторонних:** в том же **Environment** добавьте
`PVP_STATS_TOKEN` = любая длинная строка → **Restart**. После этого `/`, `/admin`,
`/stats`, `/logs`, `/battles`, `/restart` отвечают только с `?token=…` (без него — 403);
`/healthz` остаётся открытым, им пользуется мониторинг. Ссылка для себя:
`https://towerdefence.alwaysdata.net/?token=ваша_строка`.

Тогда все события (`connected`, `hello_ok`, `searching`, `match_created`,
`game_started`, `anticheat_warning`, `battle_finished`, `heartbeat`) пишутся в файл
JSON-строками, доступным становятся `/logs` и смотреть их можно так:

```bash
tail -f ~/pvp_logs/server.log
grep search ~/pvp_logs/server.log | tail -20
grep battle_finished ~/pvp_logs/server.log | tail -20
```

Перезапуск по HTTP (тот же «hot restart», но без SSH и без панели):

```bash
curl -X POST https://towerdefence.alwaysdata.net/restart?token=ВАШ_ТОКЕН
```

`/restart` работает только при заданном `PVP_STATS_TOKEN` (иначе 403) — иначе кто
угодно мог бы перезапускать сервер. В панели для этого есть кнопка «Перезапустить».

Файл ротируется сам при 5 МБ (`server.log.1`). Если `PVP_LOG_FILE` не задан, журнал
виден только в stdout процесса — панель Logs сайта и `~/admin/logs/sites/`.

Из игры проверить можно так: экран PvP → поиск матча. В логах сайта появится
`connected session=<uuid>` и `hello_ok player=g_<uuid> auth=guest` (или `auth=firebase`).

---

## 7. Адрес в игре

Уже прописан в `Systems/NetworkManager.gd`:

```gdscript
const SOCKET_URL: String = "wss://towerdefence.alwaysdata.net"
```

Плюс появились переопределения без пересборки (полезно для отладки):

- переменная окружения: `PVP_SERVER=ws://192.168.1.10:8765 ./game`
- файл `user://server.json` (на ПК: `~/.local/share/godot/app_userdata/<проект>/server.json`):

  ```json
  {"url": "ws://192.168.1.10:8765"}
  ```

Локального фолбэка на `ws://127.0.0.1:8765` в игре **больше нет**: если сервер
недоступен, игрок получает сообщение «Сервер не ответил», а не тихую попытку
подключиться к localhost. Для локальной отладки адрес задаётся явно — `PVP_SERVER`
(так же поступают тесты) или `user://server.json`.

После экспорта APK адрес зашит в сборку: при смене сервера нужен новый APK
(или переопределение через `server.json`, но на Android туда попасть сложнее).

---

## 8. Обновление сервера в будущем

```bash
# на компьютере: загрузить новую версию
scp Server/pvp_server.py towerdefence@ssh-towerdefence.alwaysdata.net:~/pvp/

# в SSH: перезапустить сайт (он подхватит новый файл)
cd ~/pvp && touch pvp_server.py
```

Если перезапуск не произошёл — в панели **Web → Sites** у сайта есть кнопка
**Restart**. Боевой сервер хранит всё состояние в памяти: перезапуск = активные бои
обрываются, это нормально (лобби/очереди существуют секунды-минуты). По SIGTERM
сервер рассылает игрокам `close(1012)` и пишет `shutdown_done`; по **SIGHUP**
(сигнал горячего перезапуска в панели) делает то же самое и сразу поднимается заново
через `execv` — обновление без простоя панели.

### Баланс по накопленным данным

Каждая битва дописывается строкой в `~/pvp_stats/battles.jsonl`
(режим, длительность, максимальная волна, остаток HP, башни, заклинания, причина).
Отчёт:

```bash
scp Server/analyze_battles.py towerdefence@ssh-towerdefence.alwaysdata.net:~/pvp/
# в SSH:
~/venv/bin/python ~/pvp/analyze_battles.py            # или --last 200
```

Смотрите на медиану волны (низкая = режим заканчивается рано), разрыв HP у
победителя и проигравшего (большой = дисбаланс), долю обрывов и срабатываний
античита.

---

## 9. Ограничения и что стоит знать

- **Один процесс на аккаунт**: все игроки обслуживаются одним `asyncio`-процессом —
  этого хватает на сотни одновременных матчей (обмен маленькими JSON-пакетами).
- **Состояние в памяти**: при рестарте сайта комнаты и очереди пропадают. Для
  долгоживущих сущностей (рейтинг, статистика) нужна БД — на alwaysdata есть
  PostgreSQL/MySQL, можно добавить позже.
- **Аутентификации нет**: сейчас любой, кто знает адрес, может подключиться и искать
  матч. Для публичного запуска стоит передавать Firebase ID-token и проверять его на
  сервере (см. `IDEAS.md`, пункт «Защита сервера»).
- **Бесплатный тариф** не гарантирует SLA, но для теста и игры с друзьями подходит.

---

## Шпаргалка команд

```bash
ssh towerdefence@ssh-towerdefence.alwaysdata.net          # вход
scp Server/pvp_server.py towerdefence@ssh-towerdefence.alwaysdata.net:~/pvp/
cd ~/pvp && ~/venv/bin/python pvp_server.py --port 9000    # локальный тест
touch ~/pvp/pvp_server.py                                  # перезапуск сайта
```
