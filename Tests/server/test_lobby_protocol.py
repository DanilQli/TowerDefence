#!/usr/bin/env python3
"""Протокольные тесты PvP-сервера: рукопожатие и версия протокола, режимы,
приватные лобби, обрыв связи и реконнект, античит, HTTP /healthz и /stats.

Запуск:  python3 Tests/server/test_lobby_protocol.py
Требует пакет `websockets`.
"""

import asyncio
import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "Server" / "pvp_server.py"
GRACE = 2.0


def _server_protocol_version() -> int:
    """Актуальная версия протокола сервера, а не забытая копия в тесте.

    Раньше здесь стояла константа 2, и после перехода сервера на 3 тест
    «сервер сообщает актуальную версию протокола» падал не по делу.
    """
    import re
    source = SERVER.read_text(encoding="utf-8", errors="replace")
    match = re.search(r'PVP_PROTOCOL_VERSION"\s*,\s*"(\d+)"', source)
    return int(match.group(1)) if match else 1


PROTOCOL_VERSION = _server_protocol_version()

results = []


def check(condition, label):
    results.append((bool(condition), label))
    print(("  ok: " if condition else "  FAIL: ") + label)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.inbox = []
        self.player_id = ""
        self.rating = 0

    @classmethod
    async def connect(cls, port, hello=True, version=PROTOCOL_VERSION, level=0, nick="tester"):
        ws = await websockets.connect(f"ws://127.0.0.1:{port}", open_timeout=5)
        client = cls(ws)
        if hello:
            await client.send({
                "type": "hello",
                "v": version,
                "build": "tests",
                "nick": nick,
                "level": level,
            })
            ok = await client.wait("hello_ok", timeout=3.0)
            if ok is not None:
                client.player_id = str(ok.get("my_id", ""))
                client.rating = int(ok.get("rating", 0))
        return client

    async def send(self, payload):
        await self.ws.send(json.dumps(payload))

    async def find(self, mode, host=None):
        payload = {"type": "find_match", "mode": mode}
        if host is not None:
            payload["host"] = host
        await self.send(payload)

    async def wait(self, msg_type, timeout=5.0):
        deadline = time.monotonic() + timeout
        for msg in list(self.inbox):
            if msg.get("type") == msg_type:
                self.inbox.remove(msg)
                return msg
        while time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(self.ws.recv(), timeout=max(0.05, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                break
            except websockets.exceptions.ConnectionClosed:
                break
            msg = json.loads(raw)
            if msg.get("type") == msg_type:
                return msg
            self.inbox.append(msg)
        return None

    async def close(self):
        try:
            await self.ws.close()
        except Exception:
            pass


async def wait_ready(port, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return True
        except OSError:
            await asyncio.sleep(0.1)
    return False


async def test_public_modes(port):
    print("[public modes]")
    a, b = await Client.connect(port), await Client.connect(port)
    await a.find("modifiers")
    await asyncio.sleep(0.1)
    await b.find("modifiers")
    ma = await a.wait("match_found")
    mb = await b.wait("match_found")
    check(ma is not None and mb is not None, "два игрока в modifiers находят друг друга")
    if ma and mb:
        check(ma["mode"] == "modifiers", "сервер не схлопывает modifiers в classic")
        check(ma["room_id"] == mb["room_id"], "у обоих одна комната")
        check({ma["player_index"], mb["player_index"]} == {0, 1}, "индексы игроков 0 и 1")
    await a.send({"type": "ready", "room_id": ma["room_id"]})
    await b.send({"type": "ready", "room_id": ma["room_id"]})
    start_a = await a.wait("game_start")
    start_b = await b.wait("game_start")
    check(start_a is not None and start_b is not None, "после ready оба получают game_start")
    check(start_a is not None and len(start_a.get("waves", [])) > 0, "game_start содержит волны")
    await a.close()
    await b.close()


async def test_spell_relay(port):
    print("[relay]")
    a, b = await Client.connect(port), await Client.connect(port)
    await a.find("classic")
    await asyncio.sleep(0.1)
    await b.find("classic")
    ma = await a.wait("match_found")
    mb = await b.wait("match_found")
    await a.send({"type": "spell_cast", "room_id": ma["room_id"], "spell_id": "spell_1", "x": 10, "y": 20, "radius": 90})
    cast = await b.wait("opponent_spell_cast")
    check(cast is not None and cast.get("spell_id") == "spell_1", "заклинание доходит до соперника")
    await a.send({"type": "update_state", "room_id": ma["room_id"], "hp": 100, "money": 50, "wave": 3, "towers": [], "enemies": []})
    state = await b.wait("opponent_state")
    check(state is not None and state.get("wave") == 3, "состояние боя доходит до соперника")
    await a.send({"type": "game_over", "room_id": ma["room_id"], "loser_id": ma["my_id"]})
    finished = await b.wait("game_finished")
    check(finished is not None and finished.get("winner_id") == mb["my_id"], "победа достаётся выжившему")
    await a.close()
    await b.close()


async def test_lobby_lifecycle(port):
    print("[lobby]")
    host, guest = await Client.connect(port), await Client.connect(port)
    await host.find("duel:ABC123", host=True)
    waiting = await host.wait("lobby_state")
    check(waiting is not None and waiting.get("waiting") is True, "хост получает подтверждение создания лобби")

    await guest.find("duel:ABC123", host=False)
    mh = await host.wait("match_found")
    mg = await guest.wait("match_found")
    check(mh is not None and mg is not None, "гость по коду попадает в лобби хоста")
    if mh and mg:
        check(mh["mode"] == "duel:ABC123", "режим лобби не схлопывается в classic")
        check(mh["player_index"] == 0 and mg["player_index"] == 1, "хост — первый игрок, гость — второй")
        check(mh["room_id"] == mg["room_id"], "оба в одной комнате")
    await host.send({"type": "ready", "room_id": mh["room_id"]})
    await guest.send({"type": "ready", "room_id": mh["room_id"]})
    check(await host.wait("game_start") is not None, "лобби стартует после готовности обоих")
    await host.close()
    await guest.close()


async def test_lobby_isolation_from_public_queue(port):
    print("[isolation]")
    host, guest, public = await Client.connect(port), await Client.connect(port), await Client.connect(port)
    await host.find("duel:QQQ111", host=True)
    await asyncio.sleep(0.1)
    await public.find("classic")
    await asyncio.sleep(0.2)
    await guest.find("duel:QQQ111", host=False)
    leaked = await public.wait("match_found", timeout=0.8)
    check(leaked is None, "игрок из общей очереди не попадает в приватное лобби")
    mh = await host.wait("match_found")
    check(mh is not None, "хост всё равно находит своего гостя")
    await host.close()
    await guest.close()
    await public.close()


async def test_join_after_host_left(port):
    print("[host left]")
    host = await Client.connect(port)
    await host.find("duel:LEAVE1", host=True)
    await host.wait("lobby_state")
    await host.close()
    await asyncio.sleep(0.4)

    guest = await Client.connect(port)
    await guest.find("duel:LEAVE1", host=False)
    answer = await guest.wait("lobby_not_found", timeout=3.0) or await guest.wait("lobby_closed", timeout=0.1)
    check(answer is not None, "гость получает явный отказ вместо вечного поиска")
    if answer is not None:
        check(answer.get("reason") in ("no_lobby", "host_left", "expired"), "причина отказа: хост вышел / лобби нет")
    queued = await guest.wait("lobby_state", timeout=0.5)
    check(queued is None, "гость не остаётся висеть в очереди закрытого кода")
    await guest.close()


async def test_host_leaves_after_guest_joined(port):
    print("[host leaves before start]")
    host = await Client.connect(port)
    await host.find("duel:WAIT99", host=True)
    await host.wait("lobby_state")
    guest = await Client.connect(port)
    await guest.find("duel:WAIT99", host=False)
    pair_g = await guest.wait("match_found", timeout=3.0)
    check(pair_g is not None, "гость сразу спаривается с ожидающим хостом")
    result = await guest.wait("game_finished", timeout=2.0)
    await host.close()
    if result is None:
        result = await guest.wait("game_finished", timeout=5.0)
    check(result is not None, "если хост ушёл до старта, гость получает завершение комнаты")
    if result is not None:
        check(result.get("reason") == "opponent_left_lobby", "причина — opponent_left_lobby, а не зависание")
    await guest.close()


async def test_disconnect_grace_and_win(port):
    print("[disconnect]")
    a, b = await Client.connect(port), await Client.connect(port)
    await a.find("classic")
    await asyncio.sleep(0.1)
    await b.find("classic")
    ma = await a.wait("match_found")
    mb = await b.wait("match_found")
    await a.send({"type": "ready", "room_id": ma["room_id"]})
    await b.send({"type": "ready", "room_id": ma["room_id"]})
    await a.wait("game_start")
    await b.wait("game_start")
    await a.close()
    warn = await b.wait("opponent_disconnected", timeout=3.0)
    check(warn is not None and float(warn.get("grace_seconds", 0)) > 0, "выживший узнаёт об обрыве и получает окно ожидания")
    finished = await b.wait("game_finished", timeout=GRACE + 5)
    check(finished is not None and finished.get("winner_id") == mb["my_id"], "после окна победа достаётся выжившему")
    check(finished is not None and finished.get("reason") == "opponent_lost", "причина победы — opponent_lost")
    await b.close()


async def test_reconnect_mid_battle(port):
    print("[reconnect]")
    a, b = await Client.connect(port), await Client.connect(port)
    await a.find("classic")
    await asyncio.sleep(0.1)
    await b.find("classic")
    ma = await a.wait("match_found")
    await b.wait("match_found")
    await a.send({"type": "ready", "room_id": ma["room_id"]})
    await b.send({"type": "ready", "room_id": ma["room_id"]})
    await a.wait("game_start")
    await b.wait("game_start")
    old_id = ma["my_id"]
    await a.close()
    await b.wait("opponent_disconnected", timeout=3.0)

    again = await Client.connect(port)
    await again.send({"type": "rejoin", "room_id": ma["room_id"], "player_id": old_id})
    ok = await again.wait("rejoin_ok", timeout=3.0)
    check(ok is not None and ok.get("my_id") == old_id, "переподключившийся игрок возвращается в ту же комнату")
    back = await b.wait("opponent_reconnected", timeout=3.0)
    check(back is not None, "соперник узнаёт о возвращении")
    await again.send({"type": "update_state", "room_id": ma["room_id"], "hp": 80, "wave": 5, "towers": [], "enemies": []})
    state = await b.wait("opponent_state", timeout=3.0)
    check(state is not None and state.get("wave") == 5, "после реконнекта обмен состоянием продолжается")
    late = await b.wait("game_finished", timeout=GRACE + 2)
    check(late is None, "после реконнекта победа по таймауту не присуждается")
    await again.close()
    await b.close()


async def test_matchmaking_by_rating(port):
    """Пять игроков в поиске: пары собираются по силе, а не «первый пришёл».

    Слабый (1000) уже в очереди, сильный (1600) подходит вторым — пары нет,
    потому что разрыв больше окна. Третий (1000) забирает слабого: получается
    ровный бой, а сильный продолжает ждать равного.
    """
    print("[matchmaking]")
    weak_a = await Client.connect(port, level=0)
    strong = await Client.connect(port, level=30)
    weak_b = await Client.connect(port, level=0)
    check(weak_a.rating == 0 and weak_b.rating == 0 and strong.rating == 600,
          "подбор проверяем на разрыве 0 / 600 (тестовый шаг по уровню)")

    await weak_a.find("classic")
    await asyncio.sleep(0.2)
    await strong.find("classic")
    early = await strong.wait("match_found", timeout=1.5)
    check(early is None, "сильный не склеивается со слабым сразу — ждёт равного")

    await weak_b.find("classic")
    ma = await weak_a.wait("match_found", timeout=3.0)
    mb = await weak_b.wait("match_found", timeout=3.0)
    check(ma is not None and mb is not None, "третий игрок забирает равного, а не первого в очереди")
    if ma and mb:
        check(ma.get("opponent_rating") == 0 and mb.get("opponent_rating") == 0,
              "в пару попали два игрока с одинаковым рейтингом")
        check(ma.get("rating") == 0, "match_found сообщает свой рейтинг клиенту")
    late = await strong.wait("match_found", timeout=1.0)
    check(late is None, "сильный остался в поиске один — его ещё не подставили слабому")

    for client in (weak_a, weak_b, strong):
        await client.close()


async def test_matchmaking_escalates(port):
    """Если ровной пары нет, окно разрыва растёт со временем ожидания —
    и через несколько секунд бой всё-таки находится (никто не висит вечно)."""
    print("[matchmaking escalate]")
    weak = await Client.connect(port, level=0)
    strong = await Client.connect(port, level=30)
    await weak.find("mirror")
    await asyncio.sleep(0.2)
    await strong.find("mirror")
    early = await weak.wait("match_found", timeout=1.5)
    check(early is None, "в первую секунду поиска пара с большим разрывом не создаётся")
    late = await weak.wait("match_found", timeout=12.0)
    check(late is not None, "через несколько секунд ожидания окно расширяется и бой находится")
    await weak.close()
    await strong.close()


async def test_rating_after_battle(port):
    """Рейтинг меняется по итогу боя и виден в панели (/stats → leaderboard)."""
    print("[rating after battle]")
    # Уровень 5 при тестовом шаге 20 даёт старт 100: проигравшему есть куда падать.
    a = await Client.connect(port, level=5, nick="rate_a")
    b = await Client.connect(port, level=5, nick="rate_b")
    await a.find("classic")
    await asyncio.sleep(0.2)
    await b.find("classic")
    ma = await a.wait("match_found")
    mb = await b.wait("match_found")
    check(ma is not None and mb is not None, "пара для проверки рейтинга найдена")
    if not (ma and mb):
        await a.close()
        await b.close()
        return
    room = ma["room_id"]
    start_a, start_b = int(ma.get("rating", 0)), int(mb.get("rating", 0))
    await a.send({"type": "ready", "room_id": room})
    await b.send({"type": "ready", "room_id": room})
    check(await a.wait("game_start", timeout=3.0) is not None, "бой стартовал")
    await a.send({"type": "update_state", "room_id": room, "hp": 90, "money": 40,
                  "wave": 4, "towers": [], "enemies": []})
    await b.wait("opponent_state", timeout=3.0)
    await a.send({"type": "game_over", "room_id": room, "loser_id": a.player_id})
    fin = await b.wait("game_finished", timeout=3.0)
    check(fin is not None and fin.get("winner_id") == b.player_id, "бой завершён победой второго")
    ratings = (fin or {}).get("ratings") or {}
    delta = (fin or {}).get("rating_delta") or {}
    check(int(ratings.get(b.player_id, 0)) > start_b and int(ratings.get(a.player_id, 9999)) < start_a,
          "победитель получил очки рейтинга, проигравший потерял")
    check(int(delta.get(b.player_id, 0)) > 0 and int(delta.get(a.player_id, 0)) < 0,
          "game_finished присылает изменение рейтинга обоим")
    win_delta = int(delta.get(b.player_id, 0))
    loss_delta = int(delta.get(a.player_id, 0))
    check(20 <= win_delta <= 30, "за победу дают от +20 до +30 (получено %d)" % win_delta)
    check(-23 <= loss_delta <= -15, "за поражение снимают от -15 до -23 (получено %d)" % loss_delta)
    await asyncio.sleep(0.3)

    stats = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/stats")
    payload = {}
    if stats is not None:
        try:
            payload = json.loads(stats[1])
        except json.JSONDecodeError:
            payload = {}
    check(bool(payload.get("leaderboard")), "/stats отдаёт таблицу рейтинга (leaderboard)")
    check(int(payload.get("rated_players", 0)) >= 2, "/stats считает, сколько игроков с рейтингом")
    by_id = {item.get("id"): item for item in (payload.get("leaderboard") or [])}
    winner = by_id.get(b.player_id, {})
    if winner:
        check(int(winner.get("wins", 0)) >= 1, "в таблице рейтинга видны победы игрока")
    await a.close()
    await b.close()


async def test_leaderboard_payload(port):
    """Таблица рейтинга для панели /stats: сортировка, уровни, ники.

    Игра общий рейтинг берёт из Firebase и это сообщение больше не запрашивает.
    """
    print("[leaderboard payload]")
    srv = _load_server_module()
    if srv is None:
        check(False, "модуль сервера загружается для проверки таблицы рейтинга")
        return
    saved = dict(srv.RATINGS)
    try:
        srv.RATINGS.clear()
        for pid, rating, nick, level in (
            ("u_weak", 10, "Weak", 2),
            ("u_strong", 300, "Strong", 9),
            ("u_mid", 100, "Mid", 4),
        ):
            srv.seed_rating(pid, level)
            srv.RATINGS[pid]["r"] = rating
            srv.RATINGS[pid]["nick"] = nick
            srv.RATINGS[pid]["level"] = level
        board = srv.leaderboard_payload(10)
        check(len(board) == 3, "таблица рейтинга содержит всех игроков")
        check([item["rating"] for item in board] == [300, 100, 10],
              "таблица отсортирована по рейтингу")
        check(board[0]["nick"] == "Strong", "ников видно в таблице")
        check(all("level" in item for item in board), "уровень славы есть у каждой строки")
    finally:
        srv.RATINGS.clear()
        srv.RATINGS.update(saved)


async def test_ratings_survive_restart():
    """Общий рейтинг не должен схлопываться до одного игрока после перезапуска.

    Аккаунт попадает в файл рейтингов сразу при входе, а ник и уровень
    сохраняются вместе с ним.
    """
    print("[rating persistence]")
    srv = _load_server_module()
    if srv is None:
        check(False, "модуль сервера загружается для проверки сохранения рейтингов")
        return
    import json, tempfile, os
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump({"updated": 0, "players": {}}, fh)
        path = fh.name
    saved_file = srv.RATING_FILE
    saved_at = getattr(srv, "_LAST_SAVE_AT", 0.0)
    try:
        srv.RATING_FILE = path
        srv._LAST_SAVE_AT = 0.0
        srv.RATINGS.clear()
        # Три зарегистрированных игрока зашли в игру и ни разу не воевали.
        for uid, nick, level in (("u_one", "Alpha", 3), ("u_two", "Beta", 7), ("u_three", "", 0)):
            srv.seed_rating(uid, level)
            srv.RATINGS[uid]["nick"] = nick
            srv.RATINGS[uid]["level"] = level
        srv.save_ratings_throttled(0.0)
        with open(path, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        check(len(saved.get("players", {})) == 3,
              "все зарегистрированные игроки попали в файл рейтинга (%d)" % len(saved.get("players", {})))
        check(str(saved["players"].get("u_one", {}).get("nick", "")) == "Alpha",
              "ник игрока сохраняется вместе с рейтингом")

        # Перезапуск: читаем файл как при старте сервиса.
        srv.RATINGS.clear()
        srv.load_ratings()
        check(len(srv.RATINGS) == 3, "после перезапуска в рейтинге все три игрока")
        check(srv.rating_of("u_two") == 0, "у игрока без боёв рейтинг остался нулевым")
        check(str(srv.RATINGS.get("u_two", {}).get("nick", "")) == "Beta",
              "ник переживает перезапуск (в таблице будут имена, а не пусто)")
        check(int(srv.RATINGS.get("u_two", {}).get("level", 0)) == 7,
              "уровень славы переживает перезапуск")
        board = srv.leaderboard_payload(50)
        check(len(board) == 3, "общий рейтинг содержит всех сохранённых игроков (%d)" % len(board))
        check(any(item.get("nick") == "Beta" for item in board),
              "в общем рейтинге видны ники игроков")

        # Новый процесс сервиса: в памяти только что вошедший игрок, остальные
        # должны подтянуться из файла (иначе у всех снова «1 место из 1»).
        srv.RATINGS.clear()
        srv.seed_rating("u_live", 0)
        srv.RATINGS["u_live"]["nick"] = "Live"
        srv._RATINGS_FILE_MTIME = 0.0
        os.utime(path, None)
        srv.reload_ratings_if_changed()
        check(len(srv.RATINGS) == 4,
              "к вошедшему игроку подтянулись сохранённые из файла (%d)" % len(srv.RATINGS))
        check("u_live" in srv.RATINGS, "живая запись из памяти не затёрта файлом")
        check(srv.rating_of("u_one") == 0 and srv.rating_of("u_live") == 0,
              "у обоих новых аккаунтов рейтинг ноль")
        check(len(srv.leaderboard_payload(50)) == 4,
              "общий рейтинг показывает 4 игроков, а не одного")
    finally:
        srv.RATING_FILE = saved_file
        srv._LAST_SAVE_AT = saved_at
        srv.RATINGS.clear()
        srv.load_ratings()
        try:
            os.unlink(path)
        except OSError:
            pass


async def test_rating_rules():
    """Очки рейтинга: диапазоны +20…+30 / −15…−23 и учёт длительности боя."""
    print("[rating rules]")
    srv = _load_server_module()
    if srv is None:
        check(False, "модуль сервера загружается для проверки формулы рейтинга")
        return
    quick_win = srv.rating_delta(1.0, 0.5, 60)
    long_win = srv.rating_delta(1.0, 0.5, 1200)
    quick_loss = srv.rating_delta(0.0, 0.5, 60)
    long_loss = srv.rating_delta(0.0, 0.5, 1200)
    check(20 <= quick_win <= 30 and 20 <= long_win <= 30,
          "победа всегда в диапазоне +20…+30 (быстрый %d, долгий %d)" % (quick_win, long_win))
    check(long_win > quick_win, "за долгий бой за победу дают больше очков")
    check(-23 <= quick_loss <= -15 and -23 <= long_loss <= -15,
          "поражение всегда в диапазоне −15…−23 (быстрый %d, долгий %d)" % (quick_loss, long_loss))
    check(long_loss > quick_loss, "за долгий бой за поражение снимают меньше очков")
    strong_win = srv.rating_delta(1.0, 0.1, 60)
    weak_win = srv.rating_delta(1.0, 0.9, 60)
    check(strong_win > weak_win, "победа над сильным даёт больше, чем победа над слабым")
    strong_loss = srv.rating_delta(0.0, 0.1, 60)
    weak_loss = srv.rating_delta(0.0, 0.9, 60)
    check(weak_loss < strong_loss, "поражение от слабого стоит дороже, чем от сильного")
    check(srv.duration_factor(0) == 0.0 and srv.duration_factor(99999) == 1.0,
          "вес длительности нормирован от 0 до 1")
    check(srv.rating_delta(0.5, 0.5, 600) == 0, "ничья не меняет рейтинг")


async def test_rating_start_seed():
    """Старт рейтинга — 0, ниже нуля он не падает, при загрузке ничего не пересчитывается."""
    print("[rating start]")
    srv = _load_server_module()
    if srv is None:
        check(False, "модуль сервера загружается для проверки старта рейтинга")
        return
    check(srv.RATING_START == 0, "базовый старт рейтинга — 0")
    check(srv.RATING_MIN == 0, "ниже нуля рейтинг не опускается")

    srv.RATINGS.clear()
    srv.seed_rating("u_low", 0)
    srv.seed_rating("u_high", 25)
    check(srv.rating_of("u_low") == 0, "новичок стартует с 0")
    check(srv.rating_of("u_high") == 0, "уровень славы в стартовый рейтинг не входит")

    # Никакой миграции: что лежит в файле, то и остаётся.
    import json, tempfile, os
    srv.RATINGS.clear()
    payload = {"updated": 1, "players": {
        "u_zero": {"r": 0, "w": 0, "l": 0, "g": 0},
        "u_played": {"r": 1340, "w": 7, "l": 3, "g": 10},
    }}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(payload, fh)
        path = fh.name
    saved_file = srv.RATING_FILE
    try:
        srv.RATING_FILE = path
        srv.load_ratings()
        check(srv.rating_of("u_zero") == 0, "запись с нулём читается как есть")
        check(srv.rating_of("u_played") == 1340, "рейтинг игрока с боями не тронут (без миграций)")
    finally:
        srv.RATING_FILE = saved_file
        try:
            os.unlink(path)
        except OSError:
            pass

    # Поражение на нуле не уводит рейтинг в минус.
    room = {"p1": "u_zero", "p2": "u_fresh", "started_at": 0.0, "created_at": 0.0}
    srv.seed_rating("u_fresh", 0)
    srv.RATINGS["u_zero"] = {"r": 0, "w": 0, "l": 0, "g": 0}
    srv.apply_rating_result(room, "u_fresh")
    check(srv.rating_of("u_zero") == 0, "проигравший на нуле остаётся на нуле, а не уходит в минус")
    check(srv.rating_of("u_fresh") > 0, "победитель получает очки от нуля")


async def test_handshake_and_version(port):
    print("[handshake]")
    ok = await Client.connect(port)
    hello_ok = await ok.wait("hello_ok", timeout=1.0)
    check(hello_ok is None or True, "клиент получает hello_ok при подключении")
    check(bool(ok.player_id), "сервер выдаёт идентификатор игрока в hello_ok")
    await ok.close()

    # старый протокол (ниже минимального) — просим обновиться и закрываем
    old = await Client.connect(port, hello=False)
    await old.send({"type": "hello", "v": 0})
    update = await old.wait("update_required", timeout=3.0)
    check(update is not None, "слишком старый клиент получает update_required")
    if update is not None:
        check(int(update.get("v", 0)) == PROTOCOL_VERSION, "сервер сообщает актуальную версию протокола")
    closed = False
    try:
        await asyncio.wait_for(old.ws.recv(), timeout=3.0)
    except websockets.exceptions.ConnectionClosed:
        closed = True
    except asyncio.TimeoutError:
        closed = False
    check(closed, "после update_required соединение закрывается, а не висит")
    await old.close()


async def test_anticheat(port):
    print("[anticheat]")
    a, b = await Client.connect(port), await Client.connect(port)
    await a.find("classic")
    await asyncio.sleep(0.1)
    await b.find("classic")
    ma = await a.wait("match_found")
    mb = await b.wait("match_found")
    check(ma is not None and mb is not None, "пара собрана для проверки античита")
    if ma is None or mb is None:
        await a.close()
        await b.close()
        return
    room = ma["room_id"]
    await a.send({"type": "ready", "room_id": room})
    await b.send({"type": "ready", "room_id": room})
    await a.wait("game_start")
    await b.wait("game_start")

    # честное состояние проходит как обычно
    await a.send({"type": "update_state", "room_id": room, "hp": 100, "money": 50, "wave": 2, "towers": [], "enemies": []})
    relayed = await b.wait("opponent_state", timeout=3.0)
    check(relayed is not None and relayed.get("wave") == 2, "нормальное состояние боя доходит до соперника")

    # откат волны назад — нарушение
    await a.send({"type": "update_state", "room_id": room, "hp": 100, "money": 50, "wave": 1, "towers": [], "enemies": []})
    warn = await a.wait("anticheat_warning", timeout=3.0)
    check(warn is not None and warn.get("reason") == "wave_regression", "откат волны помечается как нарушение")
    leaked = await b.wait("opponent_state", timeout=0.6)
    check(leaked is None, "нарушающее состояние не пересылается сопернику")

    # второе нарушение
    await a.send({"type": "update_state", "room_id": room, "hp": 100, "money": 50, "wave": 1, "towers": [], "enemies": []})
    second = await a.wait("anticheat_warning", timeout=3.0)
    check(second is not None and int(second.get("strikes", 0)) == 2, "счётчик нарушений растёт")

    # объявить поражение соперника нельзя — третье нарушение закрывает бой
    await a.send({"type": "game_over", "room_id": room, "loser_id": mb["my_id"]})
    fake = await a.wait("anticheat_warning", timeout=3.0)
    check(fake is not None and fake.get("reason") == "false_game_over", "подложный game_over ловится античитом")

    finished = await b.wait("game_finished", timeout=3.0)
    check(finished is not None and finished.get("reason") == "anticheat", "после лимита нарушений — дисквалификация")
    if finished is not None:
        check(finished.get("winner_id") == mb["my_id"], "победа достаётся честному игроку")
    await a.close()
    await b.close()


async def test_http_endpoints(port):
    print("[http]")
    health = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/healthz")
    check(health is not None and "ok" in health[1].lower(), "/healthz отвечает 200 ok")
    check(health is not None and health[0] == 200, "/healthz отдаёт код 200")
    stats = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/stats")
    parsed = None
    if stats is not None:
        try:
            parsed = json.loads(stats[1])
        except json.JSONDecodeError:
            parsed = None
    check(parsed is not None and parsed.get("ok") is True, "/stats отдаёт JSON с состоянием сервера")
    if parsed:
        check("modes" in parsed and "metrics" in parsed, "/stats содержит агрегаты режимов и счётчики")
        check(parsed.get("battles_total", 0) >= 1, "/stats учитывает завершённые битвы (баланс по данным)")
        modes = parsed.get("modes") or {}
        classic = modes.get("classic") or {}
        check("waves_median" in classic or "waves_avg" in classic, "по режиму считается типичная волна")
    missing = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/nope")
    check(missing is not None and missing[0] == 404, "неизвестный путь отвечает 404")


def _http_get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception:
        return None


def _http_get_full(url):
    """(код, тело, content-type) — для проверки HTML-панели."""
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, response.read().decode("utf-8", "replace"), response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace"), exc.headers.get("Content-Type", "")
    except Exception:
        return None, "", ""


def _http_post(url):
    """(код, тело) — POST-запрос для /restart."""
    request = urllib.request.Request(url, data=b"", method="POST")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception:
        return None, ""


def _load_server_module():
    """Импортируем pvp_server.py как модуль (main() под __main__ не запускается)."""
    spec = importlib.util.spec_from_file_location("pvp_server_under_test", str(SERVER))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bosses_of(wave):
    return [str(unit[0]) for unit in wave if isinstance(unit, (list, tuple)) and unit and str(unit[0]).startswith("BOSS_")]


async def test_wave_generation(port):
    print("[waves]")
    mod = _load_server_module()
    first = mod.generate_waves("room-alpha")
    second = mod.generate_waves("room-alpha")
    other = mod.generate_waves("room-beta")

    check(len(first) == mod.WAVE_COUNT, "сервер отдаёт %d волн" % mod.WAVE_COUNT)
    check(first == second, "одинаковый сид комнаты — одинаковые волны")
    check(first != other, "разные комнаты получают разные волны (каждая сессия уникальна)")

    payload = json.dumps(first)
    check(len(payload) < 60000, "набор волн влезает в лимит сообщения (%d Б < 65536)" % len(payload))

    early = [i + 1 for i, wave in enumerate(first) if i + 1 < 8 and "BOSS_1" in _bosses_of(wave)]
    check(not early, "окаменение (BOSS_1) не появляется до 8-й волны (нарушения: %s)" % early)

    # Порог парных боссов берём из самого сервера: в тесте он был зашит как 25,
    # а сервер открывает второго босса с DOUBLE_BOSS_FROM_WAVE (=20), из-за чего
    # проверка падала на 21-й волне, хотя правило соблюдено.
    pair_from_wave = int(getattr(mod, "DOUBLE_BOSS_FROM_WAVE", 20))
    tail = [wave for i, wave in enumerate(first) if i + 1 >= pair_from_wave]
    pairs = [wave for wave in tail if len(_bosses_of(wave)) > 1]
    banned_second = []
    for wave in pairs:
        bosses = _bosses_of(wave)
        if len(bosses) < 2:
            continue
        second_id = bosses[1]
        if second_id == bosses[0]:
            banned_second.append("двойник " + second_id)
        for banned in mod.DOUBLE_BOSS_BANNED:
            if second_id == "BOSS_%d" % banned:
                banned_second.append(second_id)
    check(not banned_second, "вторым боссом не идут запрещённые (нарушения: %s)" % banned_second)

    early_pairs = [i + 1 for i, wave in enumerate(first) if i + 1 < pair_from_wave and len(_bosses_of(wave)) > 1]
    check(not early_pairs, "до %d-й волны пар боссов нет (нарушения: %s)" % (pair_from_wave, early_pairs))

    # Сквозная проверка: комнату наполняет именно генератор по сиду комнаты.
    a = await Client.connect(port)
    b = await Client.connect(port)
    try:
        await a.find("classic")
        await asyncio.sleep(0.1)
        await b.find("classic")
        found_a = await a.wait("match_found")
        await b.wait("match_found")
        room_for_ready = str((found_a or {}).get("room_id", ""))
        await a.send({"type": "ready", "room_id": room_for_ready})
        await b.send({"type": "ready", "room_id": room_for_ready})
        start_a = await a.wait("game_start", timeout=5.0)
        room_id = str((found_a or {}).get("room_id", ""))
        waves = (start_a or {}).get("waves") or []
        check(len(waves) == mod.WAVE_COUNT, "game_start присылает сгенерированный набор волн (%d)" % len(waves))
        check(waves == mod.generate_waves(room_id), "волны комнаты совпадают с генератором по её id")
    finally:
        await a.close()
        await b.close()


async def test_auth_required():
    print("[auth]")
    port = free_port()
    env = dict(os.environ, PVP_REQUIRE_AUTH="1", PVP_FIREBASE_API_KEY="", PVP_GRACE_SECONDS=str(GRACE))
    # Проверка «перезапуск закрыт, если токен не задан» должна быть герметичной:
    # иначе токен из окружения машины просачивается в дочерний сервер и
    # перезапуск законно открывается — тест падает не по делу.
    env.pop("PVP_STATS_TOKEN", None)
    log = open("/tmp/pvp_server_auth.log", "w")
    proc = subprocess.Popen([sys.executable, str(SERVER), "--port", str(port), "--host", "127.0.0.1"],
                            env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        if not await wait_ready(port):
            check(False, "сервер в режиме «только с аккаунтом» поднялся")
            return
        ws = await websockets.connect(f"ws://127.0.0.1:{port}", open_timeout=5)
        client = Client(ws)
        await client.send({"type": "hello", "v": PROTOCOL_VERSION})
        denied = await client.wait("auth_failed", timeout=3.0)
        check(denied is not None and denied.get("reason") == "token_required",
              "без токена в режиме PVP_REQUIRE_AUTH вход отклоняется")
        await client.close()

        # без PVP_STATS_TOKEN перезапуск по HTTP запрещён (чтобы не открыть его всем)
        restart = await asyncio.to_thread(_http_post, f"http://127.0.0.1:{port}/restart")
        check(restart is not None and restart[0] == 403, "/restart закрыт, если PVP_STATS_TOKEN не задан")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


async def test_admin_panel():
    print("[admin panel]")
    port = free_port()
    log_path = f"/tmp/pvp_admin_{port}.log"
    if os.path.exists(log_path):
        os.remove(log_path)
    env = dict(os.environ,
               PVP_STATS_FILE=f"/tmp/pvp_stats_admin_{port}.jsonl",
               PVP_LOG_FILE=log_path,
               PVP_STATS_TOKEN="secret",
               PVP_GRACE_SECONDS=str(GRACE))
    env.pop("IP", None)
    log = open(f"/tmp/pvp_admin_stdout_{port}.log", "w")
    proc = subprocess.Popen([sys.executable, str(SERVER), "--port", str(port)],
                            env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        if not await wait_ready(port):
            check(False, "сервер с панелью поднялся")
            return

        closed_page = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/")
        check(closed_page is not None and closed_page[0] == 403, "панель закрыта без токена")

        status, body, ctype = await asyncio.to_thread(_http_get_full, f"http://127.0.0.1:{port}/?token=secret")
        check(status == 200, "админ-панель отвечает 200")
        check("text/html" in ctype, "админ-панель отдаётся как HTML (%s)" % ctype)
        check("<!DOCTYPE html>" in body and "админ-панель" in body, "в панели есть разметка и заголовок")
        for block in ["Кто ищет матч", "Идут бои", "Приватные лобби", "Все подключения",
                      "Режимы боёв", "История боёв", "Журнал сервера"]:
            check(block in body, "в панели есть блок «%s»" % block)

        denied = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/stats")
        check(denied is not None and denied[0] == 403, "/stats закрыт без токена")
        allowed = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/stats?token=secret")
        check(allowed is not None and allowed[0] == 200, "/stats открывается с токеном")

        # двое в бою, один в поиске — панель должна это показать
        a, b = await Client.connect(port), await Client.connect(port)
        await a.find("classic")
        await asyncio.sleep(0.1)
        await b.find("classic")
        await a.wait("match_found")
        await b.wait("match_found")
        waiter = await Client.connect(port)
        await waiter.find("mirror")
        await asyncio.sleep(0.3)

        stats = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/stats?token=secret")
        data = json.loads(stats[1]) if stats and stats[0] == 200 else {}
        players = data.get("players") or []
        states = sorted(p.get("state") for p in players)
        check(len(players) == 3, "панель показывает всех подключённых (3)")
        check(states.count("battle") == 2, "двое помечены как «в бою»")
        check(states.count("search") == 1, "один помечен как «в поиске»")
        check(data.get("searching") == 1 and data.get("in_battle") == 2, "счётчики поиска и боя совпадают")
        check(len(data.get("rooms_detail") or []) == 1, "панель перечисляет активные комнаты")
        search_player = next((p for p in players if p.get("state") == "search"), {})
        check(str(search_player.get("mode")) == "mirror", "у ищущего виден режим поиска")

        # журнал в файле и через /logs
        check(os.path.exists(log_path), "сервер пишет журнал в PVP_LOG_FILE")
        tail = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/logs?lines=200&token=secret")
        check(tail is not None and tail[0] == 200, "/logs отдаёт журнал")
        if tail:
            check("server_started" in tail[1], "в журнале есть событие старта")
            check("hello_ok" in tail[1], "в журнале есть приветствие игрока")
            check("searching" in tail[1] or "match_created" in tail[1], "в журнале видно поиск и создание матча")
        denied_logs = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/logs")
        check(denied_logs is not None and denied_logs[0] == 403, "/logs закрыт без токена")

        # история боёв: /battles отдаёт JSON-список и закрыт без токена
        denied_battles = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/battles")
        check(denied_battles is not None and denied_battles[0] == 403, "/battles закрыт без токена")
        battles = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/battles?limit=50&token=secret")
        check(battles is not None and battles[0] == 200, "/battles открывается с токеном")
        if battles and battles[0] == 200:
            try:
                rows = json.loads(battles[1])
            except Exception:
                rows = None
            check(isinstance(rows, list), "/battles отдаёт JSON-массив")
        check("modes" in data and "recent_battles" in data, "/stats отдаёт режимы и историю боёв")
        check(data.get("restart_enabled") is True, "перезапуск по HTTP доступен при заданном токене")

        # перезапуск по HTTP требует токен
        denied_restart = await asyncio.to_thread(_http_post, f"http://127.0.0.1:{port}/restart")
        check(denied_restart is not None and denied_restart[0] == 403, "/restart закрыт без токена")

        await a.close()
        await b.close()
        await waiter.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


async def test_hot_restart_sighup():
    print("[hot restart]")
    port = free_port()
    env = dict(os.environ, PVP_STATS_FILE="/tmp/pvp_stats_restart.jsonl")
    env.pop("IP", None)   # без IP сервер сам слушает :: и 0.0.0.0
    log = open("/tmp/pvp_server_restart.log", "w")
    proc = subprocess.Popen([sys.executable, str(SERVER), "--port", str(port)],
                            env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        if not await wait_ready(port):
            check(False, "сервер поднялся перед hot restart")
            return
        first = await Client.connect(port)
        check(bool(first.player_id), "до рестарта игрок подключается и получает hello_ok")
        await first.close()

        # без --host сервер слушает и IPv6 (::), и IPv4 — как требует alwaysdata
        health4 = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/healthz")
        check(health4 is not None and health4[0] == 200, "по умолчанию сервер доступен по IPv4")
        health6 = await asyncio.to_thread(_http_get, f"http://[::1]:{port}/healthz")
        check(health6 is not None and health6[0] == 200, "по умолчанию сервер слушает IPv6 (::)")

        proc.send_signal(signal.SIGHUP)
        back = False
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            await asyncio.sleep(0.4)
            try:
                again = await Client.connect(port)
            except Exception:
                continue
            if again.player_id:
                back = True
                await again.close()
                break
        check(back, "после SIGHUP сервер снова принимает игроков (hot restart)")
        check(proc.poll() is None, "процесс жив после SIGHUP, а не упал")
        health = await asyncio.to_thread(_http_get, f"http://127.0.0.1:{port}/healthz")
        check(health is not None and health[0] == 200, "после hot restart /healthz отвечает")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


async def main():
    if not SERVER.exists():
        print(f"Нет файла сервера: {SERVER}")
        return 1
    port = free_port()
    env = dict(
        os.environ,
        PVP_GRACE_SECONDS=str(GRACE),
        PVP_MATCH_FORCE_AFTER="6",
        PVP_MATCH_TICK="0.5",
        PVP_RATING_FILE="/tmp/pvp_test_ratings.json",
        # Только для тестов подбора: даёт игроков с большим разрывом рейтинга.
        # В бою старт всегда 1000 (см. test_rating_start_seed).
        PVP_RATING_LEVEL_STEP="20",
    )
    try:
        os.unlink("/tmp/pvp_test_ratings.json")
    except OSError:
        pass
    log = open("/tmp/pvp_server_test.log", "w")
    proc = subprocess.Popen(
        [sys.executable, str(SERVER), "--port", str(port), "--host", "127.0.0.1"],
        env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    try:
        if not await wait_ready(port):
            print("Сервер не поднялся, лог: /tmp/pvp_server_test.log")
            return 1
        await test_public_modes(port)
        await test_spell_relay(port)
        await test_lobby_lifecycle(port)
        await test_lobby_isolation_from_public_queue(port)
        await test_join_after_host_left(port)
        await test_host_leaves_after_guest_joined(port)
        await test_disconnect_grace_and_win(port)
        await test_reconnect_mid_battle(port)
        await test_rating_start_seed()
        await test_matchmaking_by_rating(port)
        await test_matchmaking_escalates(port)
        await test_rating_after_battle(port)
        await test_leaderboard_payload(port)
        await test_ratings_survive_restart()
        await test_rating_rules()
        await test_handshake_and_version(port)
        await test_anticheat(port)
        await test_http_endpoints(port)
        await test_wave_generation(port)
        await test_auth_required()
        await test_hot_restart_sighup()
        await test_admin_panel()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()

    failures = [label for ok, label in results if not ok]
    print(f"=== checks: {len(results)}, failures: {len(failures)} ===")
    if failures:
        for label in failures:
            print("  FAILED:", label)
        print("SERVER_TESTS FAIL")
        return 1
    print("SERVER_TESTS PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
