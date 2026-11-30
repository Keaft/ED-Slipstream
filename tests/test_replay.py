import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from edslipstream import replay  # noqa: E402


def journal(folder: Path, events: list[dict], name="Journal.2026-01-01T000000.01.log") -> str:
    folder.mkdir(parents=True, exist_ok=True)
    base = [{"timestamp": "2026-01-01T00:00:00Z", "event": "Fileheader", "part": 1},
            {"timestamp": "2026-01-01T00:00:01Z", "event": "Commander", "Name": "Tester", "FID": "F1"},
            {"timestamp": "2026-01-01T00:00:02Z", "event": "LoadGame", "Commander": "Tester", "Ship": "python", "Credits": 1000}]
    (folder / name).write_text("\n".join(json.dumps(e) for e in base + events) + "\n")
    return name


def run(folder: Path, name: str, wait=20):
    r = replay.Replay(folder, {})
    r.start(name, speed=60)
    seen, t0 = [], time.time()
    while time.time() - t0 < wait and r.running:
        s = r.lines_for({"show": {"rate": True}})
        if s:
            seen.extend(l["text"] for l in s["lines"])
        time.sleep(0.02)
    s = r.lines_for({"show": {"rate": True}})
    if s:
        seen.extend(l["text"] for l in s["lines"])
    return r, seen


class TestReplay(unittest.TestCase):
    def test_scan_then_kill_popups(self):
        d = Path(tempfile.mkdtemp())
        name = journal(d, [
            {"timestamp": "2026-01-01T00:01:00Z", "event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3, "Bounty": 90000,
             "Faction": "Pirates", "PilotName_Localised": "Jane Example", "Ship": "anaconda", "Ship_Localised": "Anaconda"},
            {"timestamp": "2026-01-01T00:01:05Z", "event": "Bounty", "Target": "anaconda", "TotalReward": 90000, "VictimFaction": "Pirates"}])
        r, seen = run(d, name)
        try:
            self.assertIn("Jane Example · Anaconda", seen)
            self.assertIn("Bounty 90,000 cr · Pirates", seen)
            self.assertIn("Killed Jane Example · Anaconda", seen)
            self.assertTrue(any(t.startswith("Bounty 90,000 cr acquired · pending") for t in seen))
            self.assertIsNone(r.error)
        finally:
            r.stop()
        self.assertFalse(r.active)
        self.assertIsNone(r.dir)                                  # the scratch folder is gone

    def test_mission_kill_popup(self):
        d = Path(tempfile.mkdtemp())
        name = journal(d, [
            {"timestamp": "2026-01-01T00:00:10Z", "event": "MissionAccepted", "MissionID": 7, "Name": "Mission_Massacre", "Faction": "Ellis Union",
             "TargetFaction": "Pirates", "TargetType": "$MissionUtil_FactionTag_Pirate;", "TargetType_Localised": "Pirates", "KillCount": 3,
             "Reward": 3000000, "Expiry": "2999-01-01T00:00:00Z", "DestinationSystem": "Sol"},
            {"timestamp": "2026-01-01T00:00:20Z", "event": "Bounty", "Target": "python", "TotalReward": 5000, "VictimFaction": "Pirates"},
            {"timestamp": "2026-01-01T00:00:30Z", "event": "Bounty", "Target": "python", "TotalReward": 5000, "VictimFaction": "Pirates"}])
        r, seen = run(d, name)
        r.stop()
        self.assertTrue(any(t.startswith("Mission kill") for t in seen))
        self.assertTrue(any(t.startswith("   Ellis Union #1  1/3  2 to go") for t in seen), seen)
        self.assertTrue(any(t.startswith("   Ellis Union #1  2/3  1 to go") for t in seen), seen)

    def test_only_journal_names(self):
        d = Path(tempfile.mkdtemp())
        journal(d, [])
        with self.assertRaises(ValueError):
            replay.Replay(d, {}).start("../../etc/passwd")
        self.assertEqual([f["name"] for f in replay.list_journals(d)], ["Journal.2026-01-01T000000.01.log"])


if __name__ == "__main__":
    unittest.main()
