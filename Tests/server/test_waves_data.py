"""Server/waves.py LEVEL_WAVES не должен разъезжаться с Files/campaign_waves.json.

Ровно то, что обещает docstring в Server/waves.py.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Server"))

import waves  # noqa: E402


def test_level_waves_match_campaign_json() -> None:
    data = json.loads((ROOT / "Files" / "campaign_waves.json").read_text(encoding="utf-8"))
    assert len(data) == 50, f"campaign levels: {len(data)}"
    assert len(waves.LEVEL_WAVES) == 50, f"LEVEL_WAVES: {len(waves.LEVEL_WAVES)}"
    for level, count in sorted(waves.LEVEL_WAVES.items()):
        key = f"level_{level}"
        assert key in data, f"missing {key} in campaign_waves.json"
        json_count = len(data[key]["waves"])
        assert json_count == count, (
            f"level {level}: campaign_waves.json={json_count} waves, "
            f"Server/waves.py LEVEL_WAVES={count}"
        )
