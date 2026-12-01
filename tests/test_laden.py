import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import shipdata  # noqa: E402


class TestLaden(unittest.TestCase):
    def test_full_hold_shortens_the_jump(self):
        r = shipdata.laden_range(21.37, 410.2, 32.0, 32)
        self.assertAlmostEqual(r, 21.37 * 442.2 / 474.2, places=2)
        self.assertLess(r, 21.37)

    def test_empty_hold_or_missing_data(self):
        self.assertEqual(shipdata.laden_range(21.37, 410.2, 32.0, 0), 21.37)
        self.assertIsNone(shipdata.laden_range(None, 410.2, 32.0, 32))
        self.assertEqual(shipdata.laden_range(21.37, None, 32.0, 32), 21.37)


if __name__ == "__main__":
    unittest.main()
