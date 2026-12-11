"""Сезоны «Пути славы»: календарные окна, сброс прогресса и сезонный зачёт.

Зачем: «Путь славы» — 50 этапов, которые проходились один раз и навсегда.
После прохождения прогрессия заканчивалась, и вернуться в режим было незачем.
Теперь путь разбит на месячные сезоны: в начале сезона опыт славы, уровень и
VIP-дорожка сбрасываются, а лучший за всё время уровень остаётся в профиле
как «лучший сезонный зачёт».

Почему сезон считается по календарю, а не «месяц с первого входа»:
- календарное окно можно посчитать на любом устройстве и проверить на сервере
  без чтения чужой строки — один и тот же номер сезона у всех игроков;
- сброс не нужно планировать задачей по таймеру: он происходит лениво, при
  первом обращении после смены месяца, и одинаково на всех инстансах.

Сброс выполняется в одной транзакции: обнулять опыт без чистки забранных
наград нельзя, иначе «награды уже получены» остались бы с прошлого сезона и
путь был бы пройден заново без наград.
"""

import time

import chat_store as db
import glory_table

# Номер сезона = месяцев с января 2026 года (UTC). Сезон 1 начинается
# 2026-01-01 00:00 UTC, сезон 2 — 2026-02-01 и так далее.
SEASON_EPOCH_YEAR = 2026
SEASON_EPOCH_MONTH = 1


def _utc_ym(ts: int) -> tuple[int, int]:
    stamp = time.gmtime(int(ts))
    return stamp.tm_year, stamp.tm_mon


def season_index(now: int | None = None) -> int:
    """Порядковый номер текущего сезона, начиная с 1."""
    year, month = _utc_ym(int(now if now is not None else time.time()))
    return (year - SEASON_EPOCH_YEAR) * 12 + (month - SEASON_EPOCH_MONTH) + 1


def season_bounds(index: int) -> tuple[int, int]:
    """Границы сезона в UNIX-времени: [начало, конец)."""
    months = max(0, int(index) - 1)
    year = SEASON_EPOCH_YEAR + months // 12
    month = SEASON_EPOCH_MONTH + months % 12
    start = int(time.mktime((year, month, 1, 0, 0, 0, 0, 0, 0))) - time.timezone
    end_months = months + 1
    end_year = SEASON_EPOCH_YEAR + end_months // 12
    end_month = SEASON_EPOCH_MONTH + end_months % 12
    end = int(time.mktime((end_year, end_month, 1, 0, 0, 0, 0, 0, 0))) - time.timezone
    return start, end


def season_info(now: int | None = None) -> dict:
    """Номер сезона, когда он начался и сколько осталось до сброса."""
    now = int(now if now is not None else time.time())
    index = season_index(now)
    start, end = season_bounds(index)
    return {
        'season': index,
        'started_at': start,
        'ends_at': end,
        # Секунды до сброса — клиент рисует из них таймер «до сброса: N д N ч».
        'seconds_left': max(0, end - now),
    }


def _commit() -> None:
    db._commit()


def _ensure_tables() -> None:
    # Подключение могло ещё не открываться: лёгкий /api/glory/season приходит
    # до первой записи в базу, а DDL без соединения невозможен.
    db._init_db()
    # Таблицу опыта создаёт модуль экономики, но сезон может спросить состояние
    # раньше его инициализации (например, лёгкий /api/glory/season), поэтому
    # создаём её здесь же: DDL идемпотентен.
    db._exec('CREATE TABLE IF NOT EXISTS economy_glory ('
             'uid TEXT PRIMARY KEY, xp BIGINT NOT NULL DEFAULT 0 CHECK (xp >= 0), '
             'migrated INTEGER NOT NULL DEFAULT 0 CHECK (migrated IN (0,1)), '
             'updated_at BIGINT NOT NULL DEFAULT 0)')
    db._exec('CREATE TABLE IF NOT EXISTS economy_glory_rewards ('
             'uid TEXT NOT NULL, stage INTEGER NOT NULL, track INTEGER NOT NULL, '
             'claimed_at BIGINT NOT NULL, PRIMARY KEY (uid, stage, track))')
    db._exec('CREATE TABLE IF NOT EXISTS economy_glory_vip ('
             'uid TEXT PRIMARY KEY, bought_at BIGINT NOT NULL, '
             'diamonds_paid INTEGER NOT NULL)')
    db._exec('CREATE TABLE IF NOT EXISTS glory_season_state ('
             'uid TEXT PRIMARY KEY, '
             'season INTEGER NOT NULL DEFAULT 0, '
             'best_level INTEGER NOT NULL DEFAULT 0 CHECK (best_level >= 0), '
             'best_season INTEGER NOT NULL DEFAULT 0, '
             'last_reset_at BIGINT NOT NULL DEFAULT 0)')
    # История сезонов: лучший уровень каждого месяца. Нужна, чтобы в профиле
    # показывать не одно число, а динамику и чтобы зачёт нельзя было потерять.
    db._exec('CREATE TABLE IF NOT EXISTS glory_season_history ('
             'uid TEXT NOT NULL, '
             'season INTEGER NOT NULL, '
             'level INTEGER NOT NULL DEFAULT 0 CHECK (level >= 0), '
             'xp BIGINT NOT NULL DEFAULT 0 CHECK (xp >= 0), '
             'closed_at BIGINT NOT NULL DEFAULT 0, '
             'PRIMARY KEY (uid, season))')
    _commit()


def _ensure_glory_row(uid: str) -> None:
    if not db._exec('SELECT 1 FROM economy_glory WHERE uid=%s', (uid,), 'one'):
        db._exec('INSERT INTO economy_glory(uid,xp,migrated,updated_at) '
                 'VALUES (%s,0,1,0)', (uid,))
        _commit()


def _record_best(uid: str, season: int, level: int, xp: int, now: int) -> None:
    """Запоминает лучший уровень сезона в истории и в сводке игрока."""
    row = db._exec('SELECT level FROM glory_season_history WHERE uid=%s AND season=%s',
                   (uid, season), 'one')
    if row is None:
        db._exec('INSERT INTO glory_season_history(uid,season,level,xp,closed_at) '
                 'VALUES (%s,%s,%s,%s,%s)', (uid, season, level, xp, now))
    elif int(row[0]) < level:
        db._exec('UPDATE glory_season_history SET level=%s, xp=%s, closed_at=%s '
                 'WHERE uid=%s AND season=%s', (level, xp, now, uid, season))
    state = db._exec('SELECT best_level FROM glory_season_state WHERE uid=%s',
                     (uid,), 'one')
    if state is None:
        db._exec('INSERT INTO glory_season_state(uid,season,best_level,best_season,last_reset_at) '
                 'VALUES (%s,%s,%s,%s,0)', (uid, season, level, season if level else 0))
    elif int(state[0]) < level:
        db._exec('UPDATE glory_season_state SET best_level=%s, best_season=%s '
                 'WHERE uid=%s', (level, season, uid))


def rollover_if_needed(uid: str, now: int | None = None) -> dict:
    """Сбрасывает путь славы, если месяц сменился. Возвращает состояние сезона.

    Вызывается из glory_state/glory_claim и при начислении опыта, то есть
    перед любой операцией с Пути славы. Поэтому «просроченный» прогресс
    невозможно использовать даже на инстансе, который не перезапускался
    с начала месяца.
    """
    now = int(now if now is not None else time.time())
    index = season_index(now)
    _ensure_tables()
    _ensure_glory_row(uid)
    state = db._exec('SELECT season, best_level, best_season FROM glory_season_state '
                     'WHERE uid=%s', (uid,), 'one')
    if state is None:
        db._exec('INSERT INTO glory_season_state(uid,season,best_level,best_season,last_reset_at) '
                 'VALUES (%s,%s,0,0,%s)', (uid, index, now))
        return dict(season_info(now), reset=False, best_level=0, best_season=0)

    current, best_level, best_season = int(state[0]), int(state[1]), int(state[2])
    if current >= index:
        return dict(season_info(now), reset=False, best_level=best_level,
                    best_season=best_season)

    # Смена сезона: фиксируем результат прошлого, затем обнуляем путь.
    xp_row = db._exec('SELECT xp FROM economy_glory WHERE uid=%s', (uid,), 'one')
    old_xp = int(xp_row[0]) if xp_row else 0
    old_level, _progress = glory_table.level_from_xp(old_xp)
    _record_best(uid, current, old_level, old_xp, now)

    db._exec('UPDATE economy_glory SET xp=0, updated_at=%s WHERE uid=%s', (now, uid))
    db._exec('DELETE FROM economy_glory_rewards WHERE uid=%s', (uid,))
    # VIP покупается на сезон: в новом месяце дорожка снова закрыта.
    db._exec('DELETE FROM economy_glory_vip WHERE uid=%s', (uid,))
    db._exec('UPDATE glory_season_state SET season=%s, last_reset_at=%s WHERE uid=%s',
             (index, now, uid))
    return dict(season_info(now), reset=True, best_level=max(best_level, old_level),
                best_season=best_season or current)


def season_summary(uid: str, now: int | None = None) -> dict:
    """Состояние сезона для экрана: таймер, лучший зачёт и история."""
    with db._LOCK:
        info = rollover_if_needed(uid, now)
    history = db._exec('SELECT season, level FROM glory_season_history '
                       'WHERE uid=%s ORDER BY season DESC LIMIT 12', (uid,), 'all') or []
    info['history'] = [{'season': int(row[0]), 'level': int(row[1])} for row in history]
    return info
