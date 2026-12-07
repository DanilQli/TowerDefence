"""Authoritative campaign wave counts.

Kept as a literal so the production server can validate a battle result
without shipping the whole level file. `Tests/server/test_waves_data.py`
fails if it ever drifts from Files/campaign_waves.json.
"""

LEVEL_WAVES = {
    1: 5,
    2: 6,
    3: 6,
    4: 7,
    5: 8,
    6: 8,
    7: 9,
    8: 10,
    9: 10,
    10: 12,
    11: 12,
    12: 13,
    13: 14,
    14: 14,
    15: 15,
    16: 16,
    17: 17,
    18: 17,
    19: 18,
    20: 19,
    21: 19,
    22: 20,
    23: 21,
    24: 21,
    25: 22,
    26: 23,
    27: 24,
    28: 24,
    29: 25,
    30: 26,
    31: 26,
    32: 27,
    33: 28,
    34: 28,
    35: 30,
    36: 30,
    37: 31,
    38: 32,
    39: 33,
    40: 34,
    41: 34,
    42: 35,
    43: 36,
    44: 36,
    45: 37,
    46: 38,
    47: 38,
    48: 39,
    49: 39,
    50: 40,
}

def seed(db):
    existing = db._exec('SELECT COUNT(*) FROM economy_waves', (), 'one')
    if existing and int(existing[0]): return
    for level, count in LEVEL_WAVES.items():
        db._exec('INSERT INTO economy_waves(level,waves) VALUES (%s,%s)', (level, count))
    db._commit()
