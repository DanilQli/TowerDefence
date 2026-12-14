"""Server/server_log.py — общий сервисный логгер (slog).

Уровни: DEBUG/INFO/WARNING/ERROR. Всегда пишет в stderr; при заданной
переменной окружения PVP_LOG_FILE дублирует строку в этот файл
(тот же файл, что использует pvp_server для JSON-журнала).
"""
from __future__ import annotations

import os
import sys
import time

_LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40}
_MIN_LEVEL = _LEVELS.get(os.environ.get("SLOG_LEVEL", "INFO").upper(), 20)
_LOG_FILE = os.environ.get("PVP_LOG_FILE", "").strip()


def slog(tag: str, msg: str, level: str = "INFO") -> None:
    """Записать строку журнала уровня level с тегом tag."""
    lvl = level.upper()
    if _LEVELS.get(lvl, 20) < _MIN_LEVEL:
        return
    line = "[%s] [%s] [%s] %s" % (time.strftime("%Y-%m-%dT%H:%M:%S"), lvl, tag, msg)
    print(line, file=sys.stderr, flush=True)
    if _LOG_FILE:
        try:
            with open(_LOG_FILE, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
