import json, sys, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'Server'))
import waves

class WaveDataTests(unittest.TestCase):
    def test_matches_game_file(self):
        raw = json.loads((ROOT / 'Files' / 'campaign_waves.json').read_text(encoding='utf-8'))
        expected = {int(k.split('_')[1]): len(v['waves'] if isinstance(v, dict) else v) for k, v in raw.items()}
        self.assertEqual(waves.LEVEL_WAVES, expected)

if __name__ == '__main__':
    unittest.main()
