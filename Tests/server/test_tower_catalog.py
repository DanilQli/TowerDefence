"""The server's tower catalog must match the game's own DATA_TOWER.

If a tower is priced as one rarity on the client and another on the server, a
player sees one price in the shop and gets charged another. This test makes
that drift impossible to ship.
"""
import re, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'Server'))
import clan_transactions as ct


def _client_towers() -> dict:
    """Turret_N T1 -> rarity, parsed straight out of GameConstants.DATA_TOWER."""
    lines = (ROOT / 'Systems' / 'GameConstants.gd').read_text(encoding='utf-8').split('\n')
    start = next(i for i, l in enumerate(lines) if l.startswith('const DATA_TOWER = {'))
    depth, end = 0, None
    for i in range(start, len(lines)):
        depth += lines[i].count('{') - lines[i].count('}')
        if depth == 0:
            end = i
            break
    rows, cur, d = {}, None, 0
    for line in lines[start:end + 1]:
        m = re.match(r'\t(\d+): \{', line)
        if m and cur is None:
            cur = int(m.group(1)); rows[cur] = [line]; d = 1
            continue
        if cur is not None:
            rows[cur].append(line)
            d += line.count('{') - line.count('}')
            if d == 0:
                cur = None
    out = {}
    for index, body in rows.items():
        text = '\n'.join(body)
        out[f'Turret_{index + 1}T1'] = re.search(r'type = Rarity\.(\w+)', text).group(1).lower()
    return out


class TowerCatalogTests(unittest.TestCase):
    def test_every_client_tower_is_sellable_by_the_server(self):
        client = _client_towers()
        missing = sorted(set(client) - set(ct.RARITIES))
        self.assertEqual(missing, [], f'towers the server cannot sell: {missing}')

    def test_rarities_match_the_client(self):
        client = _client_towers()
        mismatched = {k: (v, ct.RARITIES.get(k)) for k, v in client.items() if ct.RARITIES.get(k) != v}
        self.assertEqual(mismatched, {})

    def test_no_phantom_towers_on_the_server(self):
        # The server used to sell Turret_20T1 while the game catalog stops at 19.
        client = _client_towers()
        extra = sorted(set(ct.RARITIES) - set(client))
        self.assertEqual(extra, [])

    def test_every_rarity_has_a_price_table(self):
        for rarity in set(ct.RARITIES.values()):
            self.assertIn(rarity, ct.TOWER_PRICES)
            self.assertGreater(ct.TOWER_PRICES[rarity]['open'], 0)


if __name__ == '__main__':
    unittest.main()
