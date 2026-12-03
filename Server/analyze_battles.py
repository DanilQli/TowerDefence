#!/usr/bin/env python3
"""Отчёт по данным о битвах: подсказывает, как править баланс PvP.

Источник — JSONL, который пишет pvp_server.py (по умолчанию ~/pvp_stats/battles.jsonl).

    python3 analyze_battles.py                    # по умолчанию ~/pvp_stats/battles.jsonl
    python3 analyze_battles.py battles.jsonl      # конкретный файл
    python3 analyze_battles.py --last 200         # только последние 200 битв

Что показывает:
  * сколько битв, как быстро они заканчиваются;
  * до какой волны в среднем доходит игрок (медиана и 90-й процентиль) —
    если медиана упирается в потолок волн, режим слишком лёгкий;
  * сколько HP остаётся у победителя и проигравшего — большой разрыв значит,
    что один из игроков почти не сопротивляется (дисбаланс или читерство);
  * долю битв, закончившихся по обрыву связи или античиту.
"""

import argparse
import json
import os
import statistics
import sys


def load_rows(path, limit=None):
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    if limit:
        rows = rows[-limit:]
    return rows


def percentile(values, q):
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
    return float(ordered[idx])


def report(rows):
    if not rows:
        return "Данных пока нет: битв не было или файл не найден."

    lines = []
    by_mode = {}
    for row in rows:
        by_mode.setdefault(str(row.get("mode", "classic")), []).append(row)

    lines.append(f"Всего битв: {len(rows)}")
    lines.append("")
    header = f"{'режим':<16}{'битв':>6}{'волна мед':>11}{'волна p90':>11}{'длит., с':>10}{'HP победа':>11}{'обрыв':>7}{'античит':>9}"
    lines.append(header)
    lines.append("-" * len(header))

    for mode in sorted(by_mode):
        group = by_mode[mode]
        waves = []
        winner_hp = []
        durations = []
        disconnects = 0
        anticheat = 0
        for row in group:
            players = row.get("players") or []
            wave_values = [int(p.get("max_wave", 0)) for p in players]
            if wave_values:
                waves.append(max(wave_values))
            winner_index = int(row.get("winner_index", -1))
            if 0 <= winner_index < len(players):
                winner_hp.append(int(players[winner_index].get("hp", 0)))
            durations.append(float(row.get("duration", 0.0)))
            reason = str(row.get("reason", ""))
            if reason in ("opponent_lost", "left_room", "opponent_left_lobby"):
                disconnects += 1
            if reason == "anticheat":
                anticheat += 1
        lines.append(
            f"{mode:<16}{len(group):>6}"
            f"{statistics.median(waves) if waves else 0:>11.0f}"
            f"{percentile(waves, 0.9):>11.0f}"
            f"{statistics.fmean(durations) if durations else 0:>10.0f}"
            f"{statistics.fmean(winner_hp) if winner_hp else 0:>11.0f}"
            f"{100.0 * disconnects / len(group):>6.0f}%"
            f"{100.0 * anticheat / len(group):>8.0f}%"
        )

    lines.append("")
    lines.append("Как читать:")
    lines.append("  • «волна мед» ниже потолка волн → бой не доходит до конца: рано заканчивается или")
    lines.append("    слишком тяжёлые волны в начале;")
    lines.append("  • «волна p90» почти равна медиане → у всех одинаковый результат, разнообразия нет;")
    lines.append("  • «HP победа» близко к 0 → победы на последнем HP, режим на грани;")
    lines.append("  • «обрыв» > 10% → проверяйте стабильность соединения, а не баланс;")
    lines.append("  • «античит» > 0 → в файле есть подозрительные матчи, смотрите detail-поля строк.")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Отчёт по данным о битвах PvP")
    parser.add_argument("file", nargs="?", default=os.path.join(os.path.expanduser("~"), "pvp_stats", "battles.jsonl"))
    parser.add_argument("--last", type=int, default=0, help="учитывать только последние N битв")
    args = parser.parse_args()

    rows = load_rows(args.file, args.last or None)
    print(report(rows))
    if not rows:
        print(f"\nОжидаемый путь: {args.file}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
