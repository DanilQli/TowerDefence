"""Серверная генерация волн (pvp_match.generate_wave) следует клиентским
правилам из Systems/WaveGenerator.gd:

  * врагов = min(28 + wave_number, 30);
  * случайные моменты спавна в окне WAVE_DURATION = 20 с, первый — сразу;
  * задержки неотрицательные, враги строго внутри окна;
  * босс после КАЖДОЙ волны, строго в конце окна (на t = 20);
  * BOSS_1 (окаменение) не раньше 8-й волны;
  * со20-й волны шанс второго босса, второй — не из запрещённых и не первый.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Server"))

import pvp_match  # noqa: E402

SAMPLE_WAVES = [1, 2, 3, 8, 19, 20, 21, 40]
EPS = 0.11


def _timing(wave: list) -> tuple[float, float | None]:
    """Симулирует спавн-код клиента: юнит выходит, затем ждёт свою задержку."""
    t = 0.0
    boss_time: float | None = None
    last_enemy_time = -1.0
    for unit, delay in wave:
        assert delay >= 0, f"negative delay on {unit}: {delay}"
        if str(unit).startswith("BOSS_"):
            if boss_time is None:
                boss_time = t
        else:
            last_enemy_time = t
        t += delay
    return last_enemy_time, boss_time


def test_count_window_and_boss_every_wave() -> None:
    for w in SAMPLE_WAVES:
        rng = random.Random(w * 7919)
        for _ in range(5):
            wave = pvp_match.generate_wave(w, rng)
            enemies = [u for u, _ in wave if str(u).startswith("Enemy_")]
            bosses = [u for u, _ in wave if str(u).startswith("BOSS_")]
            assert len(enemies) == min(28 + w, 30), (
                f"wave {w}: {len(enemies)} enemies, want {min(28 + w, 30)}"
            )
            assert len(bosses) >= 1, f"wave {w}: boss missing"
            # боссы — строго в конце массива, после всех врагов
            kinds = [str(u).split("_")[0] for u, _ in wave]
            assert kinds == ["Enemy"] * len(enemies) + ["BOSS"] * len(bosses), (
                f"wave {w}: bosses not at end"
            )
            last_enemy_time, boss_time = _timing(wave)
            assert boss_time is not None, f"wave {w}: boss never spawned"
            assert last_enemy_time < pvp_match.WAVE_DURATION, (
                f"wave {w}: last enemy at {last_enemy_time}"
            )
            assert abs(boss_time - pvp_match.WAVE_DURATION) <= EPS, (
                f"wave {w}: boss at {boss_time}, want {pvp_match.WAVE_DURATION}"
            )
            assert last_enemy_time < boss_time, f"wave {w}: enemy not before boss"


def test_wave_duration_constant() -> None:
    assert pvp_match.WAVE_DURATION == 20.0


def test_petrify_boss_gated_until_wave_8() -> None:
    for w in range(1, 8):
        rng = random.Random(w * 104729)
        for _ in range(10):
            wave = pvp_match.generate_wave(w, rng)
            names = [u for u, _ in wave]
            assert "BOSS_1" not in names, f"wave {w}: BOSS_1 before wave 8"


def test_double_boss_rules() -> None:
    seen_pair = False
    for seed in range(300):
        rng = random.Random(seed)
        wave = pvp_match.generate_wave(25, rng)
        bosses = [u for u, _ in wave if str(u).startswith("BOSS_")]
        if len(bosses) == 2:
            seen_pair = True
            first, second = bosses
            assert first != second, "second boss must differ from first"
            assert second not in pvp_match.DOUBLE_BOSS_BANNED, (
                f"second boss {second} in banned list"
            )
            # оба в конце окна (задержки0)
            _, boss_time = _timing(wave)
            assert boss_time is not None and abs(boss_time - pvp_match.WAVE_DURATION) <= EPS
            break
    assert seen_pair, "double boss never appeared across300 seeds"


def test_no_double_boss_before_wave_20() -> None:
    for w in range(1, 20):
        rng = random.Random(w * 31)
        for _ in range(5):
            wave = pvp_match.generate_wave(w, rng)
            bosses = [u for u, _ in wave if str(u).startswith("BOSS_")]
            assert len(bosses) == 1, f"wave {w}: {len(bosses)} bosses before wave20"
