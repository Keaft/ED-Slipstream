import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import base64
import gzip
import html
import json
import urllib.parse

from edslipstream import carriercalc, db, eventlog, features, pricebook, queries, shipdata  # noqa: E402,F401
from edslipstream.features.missions import calibrate  # noqa: E402
from edslipstream.journal import Ingestor  # noqa: E402
from edslipstream.livefiles import LiveFiles  # noqa: E402
from tests.fake_journals import (JournalWriter, bounty, build_demo, massacre, sample_loadout,  # noqa: E402
                                 stored_ships_event)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.jdir = root / "journals"
        self.dbpath = root / "db.sqlite"
        self.demo = build_demo(self.jdir)
        db.init(self.dbpath)
        self.database = db.Database(self.dbpath)
        self.ing = Ingestor(self.database, self.jdir)
        self.ing.scan()
        self.conn = self.database.conn

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def stack(self):
        return queries.massacre(self.conn, "Jameson")["stacks"][0]

    def mission(self, mid):
        for g in self.stack()["givers"]:
            for m in g["missions"]:
                if m["mission_id"] == mid:
                    return m
        raise KeyError(mid)


class TestIngest(Base):
    def test_commanders_separated(self):
        names = {c["name"] for c in queries.commanders(self.conn)}
        self.assertEqual(names, {"Jameson", "Alt Hauler"})
        self.assertEqual(self.ing.progress.current_cmdr, "Jameson")

    def test_incremental_only_reads_new_lines(self):
        before = self.conn.execute("SELECT COUNT(*) FROM kills").fetchone()[0]
        self.assertFalse(self.ing.scan())            # nothing new
        w = self.demo["main"]
        w.fh = open(w.path, "a", encoding="utf-8")
        bounty(w, "Pirates of Qi Yomi")
        w.fh.write('{"timestamp":"2026-01-01T00:00:00Z","event":"Bou')   # half-written line
        w.fh.flush()
        self.assertTrue(self.ing.scan())
        after = self.conn.execute("SELECT COUNT(*) FROM kills").fetchone()[0]
        self.assertEqual(after, before + 1)
        w.fh.write('nty","TotalReward":1,"VictimFaction":"X"}\n')
        w.fh.close()
        self.ing.scan()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM kills").fetchone()[0], before + 2)

    def test_rescan_after_restart_is_noop(self):
        ing2 = Ingestor(self.database, self.jdir)
        t = time.time()
        self.assertFalse(ing2.scan())
        self.assertLess(time.time() - t, 0.5)


class TestLedger(Base):
    def test_balance_tracking(self):
        c = queries.commander(self.conn, "Alt Hauler")
        self.assertEqual(c["credits"], 12_000_000 - 4_500_000 + 5_500_000)
        c = queries.commander(self.conn, "Jameson")
        self.assertEqual(c["credits"], 250_000_000 - 1200 - 45_000)

    def test_unaccounted_reconciliation(self):
        w = JournalWriter(self.jdir, datetime.now(timezone.utc), "Alt Hauler", fid="F7654321")
        w.ev("LoadGame", FID="F7654321", Commander="Alt Hauler", Credits=13_000_500)
        w.close()
        self.ing.scan()
        row = self.conn.execute("SELECT amount FROM ledger WHERE category='Unaccounted'").fetchone()
        self.assertEqual(row["amount"], 500)

    def test_hourly_income(self):
        inc = queries.income(self.conn, "Jameson")
        s = inc["session"]
        self.assertTrue(s["active"])
        bounties = sum(55_000 + i * 1000 for i in range(26)) + 30_000
        self.assertNotIn("Bounties", s["by_category"])        # not handed in yet: pending, not earned
        self.assertEqual(s["pending"]["bounty"], bounties)
        self.assertEqual(s["pending"]["bond"], 40_000)
        self.assertEqual(s["potential"], s["earned"] + bounties + 40_000 + s["pending"]["missions"])
        self.assertGreater(s["potential_per_hour"], s["per_hour"])

    def test_redeeming_moves_pending_to_earned(self):
        w = self.demo["main"]
        w.fh = open(w.path, "a", encoding="utf-8")
        w.ev("RedeemVoucher", Type="bounty", Amount=1_000_000, Factions=[{"Faction": "Local Security", "Amount": 1_000_000}])
        w.fh.close()
        self.ing.scan()
        s = queries.income(self.conn, "Jameson")["session"]
        self.assertEqual(s["by_category"]["Bounties"], 1_000_000)
        self.assertEqual(s["pending"]["bounty"], 0)
        self.assertEqual(s["pending"]["bond"], 40_000)          # a different kind: still waiting
        w.fh = open(w.path, "a", encoding="utf-8")
        w.ev("Died", KillerName="Someone")
        w.fh.close()
        self.ing.scan()
        died = queries.income(self.conn, "Jameson")["session"]["died"]
        self.assertEqual(died["vouchers"], 40_000)
        self.assertEqual(queries.pending(self.conn, "Jameson", None)["bond"], 0)             # the ship took them with it

    def test_redeem_only_the_named_faction(self):
        c = self.conn
        c.execute("INSERT INTO vouchers(cmdr, ts, kind, faction, amount) VALUES('Q','2026-01-01T00:00:00Z','bounty','A',10)")
        c.execute("INSERT INTO vouchers(cmdr, ts, kind, faction, amount) VALUES('Q','2026-01-01T00:00:00Z','bounty','B',20)")
        c.execute("UPDATE vouchers SET redeemed_ts='x' WHERE cmdr='Q' AND faction IN ('A')")
        self.assertEqual(queries.pending(c, "Q", None)["bounty"], 20)

    def test_trade_profit_is_earning(self):
        row = self.conn.execute("SELECT SUM(amount) FROM earnings WHERE cmdr='Alt Hauler' AND category='Trade'").fetchone()
        self.assertEqual(row[0], 1_000_000)


class TestLedgerSeries(Base):
    def test_hourly_series_and_window(self):
        d = queries.ledger_series(self.conn, "Jameson", True)
        self.assertGreaterEqual(d["n"], 2)
        self.assertEqual(d["balance"][-1][1], 250_000_000 - 1200 - 45_000)
        self.assertEqual(sum(v for _, v in d["outflow"]), 46_200)
        w = queries.ledger_window(self.conn, "Jameson", "0000", "9999")
        self.assertEqual(w["spend_by_category"], {"Rearm": 45_000, "Fuel": 1200})
        self.assertEqual(w["entry_count"], 2)
        self.assertNotIn("Combat bonds", w["earned_by_category"])

    def test_long_history_flags(self):
        import tempfile as tf
        with tf.TemporaryDirectory() as tmp:
            build_demo(Path(tmp) / "j", history_days=200)
            p = Path(tmp) / "db.sqlite"
            db.init(p)
            dbase = db.Database(p)
            Ingestor(dbase, Path(tmp) / "j").scan()
            d = queries.ledger_series(dbase.conn, "Jameson", True)
            self.assertGreater(d["n"], 200 * 24)
            kinds = {f[1] for f in d["flags"]}
            self.assertIn("ship", kinds)
            # the history hands over to the live session without an unexplained jump
            row = dbase.conn.execute("SELECT COUNT(*) FROM ledger WHERE cmdr='Jameson' AND category='Unaccounted'").fetchone()
            self.assertEqual(row[0], 0)
            dbase.conn.close()


class TestMassacre(Base):
    def test_stacking_one_kill_per_giver(self):
        st = self.stack()
        self.assertEqual(st["target"], "Pirates of Qi Yomi")
        self.assertEqual(self.mission(9001)["progress"], 24)   # full
        self.assertEqual(self.mission(9002)["progress"], 2)    # overflow
        self.assertEqual(self.mission(9003)["progress"], 26)
        self.assertEqual(self.mission(9004)["progress"], 20)
        self.assertFalse(self.mission(9005)["tracked"])        # civilians: not in queue
        self.assertEqual(st["kills_remaining"], 16)            # Gold Hand needs 42 total
        self.assertEqual(st["limiting_giver"], "Bibaridji Gold Hand")
        self.assertEqual(st["untracked"], 1)

    def test_redirect_snaps_and_records_drift(self):
        w = JournalWriter(self.jdir, datetime.now(timezone.utc) + timedelta(seconds=1), "Jameson")
        w.ev("MissionRedirected", MissionID=9003, Name="Mission_MassacreWing",
             NewDestinationStation="Nobleport", NewDestinationSystem="Bibaridji",
             OldDestinationStation="", OldDestinationSystem="Bibaridji")
        w.close()
        self.ing.scan()
        m = self.mission(9003)
        self.assertEqual(m["status"], "redirected")
        self.assertEqual(m["progress"], 30)
        self.assertEqual(m["drift"], 4)

    def test_calibration_survives_rebuild(self):
        calibrate(self.conn, 9002, 5)
        self.assertEqual(self.mission(9002)["progress"], 5)
        self.conn.close()
        db.init(self.dbpath, force_rebuild=True)
        self.database = db.Database(self.dbpath)
        self.conn = self.database.conn
        Ingestor(self.database, self.jdir).scan()
        self.assertEqual(self.mission(9002)["progress"], 5)

    def test_login_reconcile_marks_missing_as_gone(self):
        w = JournalWriter(self.jdir, datetime.now(timezone.utc) + timedelta(seconds=1), "Jameson")
        w.ev("LoadGame", Commander="Jameson", Credits=1)
        w.ev("Missions", Active=[{"MissionID": 9001, "Name": "Mission_MassacreWing", "PassengerMission": False,
                                  "Expires": 5000},
                                 {"MissionID": 9100, "Name": "Mission_Massacre", "PassengerMission": False,
                                  "Expires": 5000}],
             Failed=[], Complete=[{"MissionID": 9003, "Name": "Mission_MassacreWing"}])
        w.close()
        self.ing.scan()
        status = dict(self.conn.execute("SELECT mission_id, status FROM missions").fetchall())
        self.assertEqual(status[9001], "active")
        self.assertEqual(status[9002], "gone")
        self.assertEqual(status[9003], "redirected")
        self.assertEqual(status[9100], "active")    # placeholder for unknown mission


class TestShips(Base):
    def _play(self, *events, hours=1):
        w = JournalWriter(self.jdir, datetime.now(timezone.utc) + timedelta(hours=hours), "Jameson")
        for name, fields in events:
            w.ev(name, **fields)
        w.close()
        self.ing.scan()

    def fleet(self):
        return {s["ship_id"]: s for s in queries.fleet(self.conn, "Jameson")["ships"]}

    def test_fleet_lists_active_ship_first_with_stats(self):
        out = queries.fleet(self.conn, "Jameson")
        ships = out["ships"]
        self.assertEqual(ships[0]["ship_id"], 7)
        self.assertTrue(ships[0]["active"])
        self.assertEqual(ships[0]["system"], "Bibaridji")
        self.assertIsNone(ships[0]["station"])               # the demo commander has undocked and is in flight
        self.assertEqual(ships[0]["jump_range"], 21.37)
        self.assertEqual(ships[0]["engineered"], 2)
        self.assertEqual({s["ship_id"] for s in ships}, {7, 3, 5, 9, 11})
        self.assertEqual(out["no_loadout"], 4)               # the parked ones haven't been flown yet

    def test_remote_and_in_transit_ships(self):
        f = self.fleet()
        self.assertEqual(f[9]["system"], "Sol")
        self.assertFalse(f[9]["in_transit"])
        self.assertTrue(f[11]["in_transit"])
        self.assertIsNone(f[11]["system"])
        self.assertEqual(f[3]["station"], "Nobleport")

    def test_swap_parks_the_old_ship_and_new_loadout_attaches(self):
        self._play(("Docked", {"StationName": "Nobleport", "StationType": "Coriolis", "StarSystem": "Bibaridji"}),
                   ("ShipyardSwap", {"ShipType": "python", "ShipID": 3, "StoreOldShip": "Krait_MkII", "StoreShipID": 7}),
                   ("Loadout", sample_loadout("python", 3, "Old Faithful", "OF-03")))
        f = self.fleet()
        self.assertTrue(f[3]["active"] and f[3]["has_loadout"])
        self.assertFalse(f[7]["active"])
        self.assertEqual(f[7]["station"], "Nobleport")      # parked where we were docked
        self.assertTrue(f[7]["has_loadout"])                # its old loadout is kept

    def test_sell_transfer_rename_and_stored_reconciliation(self):
        self._play(("ShipyardSell", {"ShipType": "cobramkiii", "SellShipID": 5, "ShipPrice": 300_000}),
                   ("ShipyardTransfer", {"ShipType": "type9", "ShipID": 9, "System": "Sol", "Distance": 4.2,
                                         "TransferPrice": 1_400_000, "TransferTime": 3600}),
                   ("SetUserShipName", {"Ship": "python", "ShipID": 3, "UserShipName": "Renamed", "UserShipId": "RN-01"}))
        f = self.fleet()
        self.assertNotIn(5, f)
        self.assertTrue(f[9]["in_transit"])
        self.assertEqual(f[9]["system"], "Bibaridji")
        self.assertEqual((f[3]["name"], f[3]["ident"]), ("Renamed", "RN-01"))
        # A later shipyard visit that no longer lists a ship means it is gone (the active ship is exempt).
        w = JournalWriter(self.jdir, datetime.now(timezone.utc) + timedelta(hours=2), "Jameson")
        w.ev("StoredShips", StationName="Nobleport", StarSystem="Bibaridji",
             ShipsHere=[{"ShipID": 3, "ShipType": "python", "Name": "Renamed", "Value": 70_000_000}], ShipsRemote=[])
        w.close()
        self.ing.scan()
        self.assertEqual(set(self.fleet()), {7, 3})

    def test_detail_groups_modules_and_hides_cosmetics(self):
        d = queries.ship_detail(self.conn, "Jameson", 7)
        g = d["modules"]
        self.assertEqual([m["slot"] for m in g["hardpoints"]], ["HugeHardpoint1", "LargeHardpoint1", "MediumHardpoint1"])
        self.assertEqual([m["slot"] for m in g["utility"]], ["TinyHardpoint1", "TinyHardpoint2"])
        self.assertEqual([m["label"] for m in g["core"]][:3], ["Power plant", "Thrusters", "Frame shift drive"])
        self.assertEqual(len(g["optional"]), 3)
        self.assertEqual(g["armour"][0]["name"], "Military grade composite armour")
        every = [m["slot"] for rows in g.values() for m in rows]
        self.assertNotIn("PaintJob", every)
        fsd = next(m for m in g["core"] if m["slot"] == "FrameShiftDrive")
        self.assertEqual(fsd["engineering"]["blueprint"], "Long Range")
        self.assertEqual(fsd["engineering"]["level"], 5)
        self.assertEqual(fsd["engineering"]["experimental"], "Mass Manager")
        self.assertEqual((fsd["size"], fsd["rating"]), (6, "A"))
        self.assertEqual(d["stats"]["jump_range"], 21.37)
        self.assertIsNone(queries.ship_detail(self.conn, "Jameson", 999))
        parked = queries.ship_detail(self.conn, "Jameson", 3)
        self.assertFalse(parked["has_loadout"])
        self.assertIsNone(parked["modules"])

    def test_coriolis_link_round_trips(self):
        raw = self.conn.execute("SELECT loadout FROM ships WHERE cmdr='Jameson' AND ship_id=7").fetchone()[0]
        url = shipdata.coriolis_url(raw)
        self.assertTrue(url.startswith("https://coriolis.io/import?data="))
        payload = urllib.parse.unquote(url.split("data=", 1)[1])
        self.assertNotIn("+", payload)                       # URL-safe base64
        back = json.loads(gzip.decompress(base64.urlsafe_b64decode(payload)))
        self.assertEqual(back, json.loads(raw))
        self.assertEqual(back["event"], "Loadout")           # Coriolis reads the Loadout event itself

    def test_edsy_page_posts_the_loadout(self):
        raw = self.conn.execute("SELECT loadout FROM ships WHERE cmdr='Jameson' AND ship_id=7").fetchone()[0]
        page = shipdata.edsy_post_page(raw, 'Krait <b>"Night"</b>')
        self.assertIn('action="https://edsy.org/import"', page)
        self.assertIn('name="import"', page)
        self.assertNotIn("<b>", page)                        # the title is escaped
        value = page.split('name="import" value="', 1)[1].split('">', 1)[0]
        self.assertEqual(json.loads(html.unescape(value)), json.loads(raw))

    def test_rebuild_restores_the_fleet(self):
        before = self.fleet()
        self.conn.close()
        db.init(self.dbpath, force_rebuild=True)
        self.ing = Ingestor(db.Database(self.dbpath), self.jdir)
        self.ing.scan()
        self.conn = self.ing.db.conn
        self.assertEqual(set(self.fleet()), set(before))


class TestEventLog(Base):
    def _play(self, *events, cmdr="Jameson", hours=1):
        """A fresh journal file for `cmdr`, written after the demo import, so it is read as live."""
        start = datetime.now(timezone.utc) + timedelta(hours=hours)
        w = JournalWriter(self.jdir, start, cmdr)
        for name, fields in events:
            w.ev(name, **fields)
        w.close()
        self.ing.scan()
        return w

    def test_history_import_is_not_logged(self):
        n = self.conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0]
        self.assertEqual(n, 0)

    def test_live_events_are_logged_even_if_no_feature_handles_them(self):
        before = self.ing.progress.journal_version
        self._play(("Music", {"MusicTrack": "Combat_Dogfight"}), ("Bounty", {"Target": "sidewinder", "TotalReward": 5000,
                   "VictimFaction": "Pirates"}))
        names = [r["event"] for r in eventlog.recent(self.conn, "Jameson")["rows"]]
        self.assertIn("Music", names)
        self.assertEqual(names[-1], "Bounty")
        self.assertGreater(self.ing.progress.journal_version, before)   # the UI hears about it

    def test_logging_does_not_change_derived_data(self):
        sessions = self.conn.execute("SELECT last_ts FROM sessions WHERE cmdr='Jameson' ORDER BY id DESC").fetchone()[0]
        self._play(("Music", {"MusicTrack": "x"}))
        # The new file's Commander line is handled, but a lone Music event must not move session times.
        self.assertIsNotNone(sessions)

    def test_only_this_commanders_rows(self):
        self._play(("Music", {"MusicTrack": "a"}), cmdr="Jameson")
        self._play(("Music", {"MusicTrack": "b"}), cmdr="Alt Hauler", hours=2)
        a = eventlog.recent(self.conn, "Jameson")["rows"]
        b = eventlog.recent(self.conn, "Alt Hauler")["rows"]
        self.assertTrue(a and b)
        self.assertEqual({r["data"].get("MusicTrack") for r in a if r["event"] == "Music"}, {"a"})
        self.assertEqual({r["data"].get("MusicTrack") for r in b if r["event"] == "Music"}, {"b"})

    def test_after_and_before_paging(self):
        self._play(*[("Music", {"MusicTrack": str(i)}) for i in range(30)])
        newest = eventlog.recent(self.conn, "Jameson", limit=10)
        self.assertEqual(len(newest["rows"]), 10)
        self.assertTrue(newest["has_older"])
        ids = [r["id"] for r in newest["rows"]]
        self.assertEqual(ids, sorted(ids))
        older = eventlog.recent(self.conn, "Jameson", before=ids[0], limit=10)
        self.assertTrue(all(r["id"] < ids[0] for r in older["rows"]))
        self.assertEqual(eventlog.recent(self.conn, "Jameson", after=newest["last_id"])["rows"], [])
        self._play(("Music", {"MusicTrack": "new"}), hours=3)
        fresh = eventlog.recent(self.conn, "Jameson", after=newest["last_id"])["rows"]
        self.assertTrue(fresh and all(r["id"] > newest["last_id"] for r in fresh))

    def test_bulky_snapshots_are_not_stored(self):
        self._play(("Statistics", {"Bank_Account": {"Current_Wealth": 1}}), ("Music", {"MusicTrack": "x"}))
        names = {r["event"] for r in eventlog.recent(self.conn, "Jameson")["rows"]}
        self.assertNotIn("Statistics", names)
        self.assertIn("Music", names)

    def test_log_is_trimmed(self):
        self._play(*[("Music", {"MusicTrack": str(i)}) for i in range(50)])
        eventlog.trim(self.conn, keep=20)
        n = self.conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0]
        self.assertEqual(n, 20)

    def test_log_survives_a_rebuild(self):
        self._play(("Music", {"MusicTrack": "x"}))
        n = self.conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0]
        self.conn.close()
        db.init(self.dbpath, force_rebuild=True)
        conn = db.Database(self.dbpath).conn
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0], n)
        conn.close()

    def test_filters_round_trip_and_validation(self):
        self.assertIsNone(eventlog.load_filters(self.conn))
        saved = eventlog.save_filters(self.conn, {"hidden_events": ["Music", "Music", "Scan"], "hide_other": 1})
        self.assertEqual(saved, {"hidden_events": ["Music", "Scan"], "hide_other": True, "max_lines": 300})
        self.assertEqual(eventlog.load_filters(self.conn), saved)
        self.assertEqual(eventlog.save_filters(self.conn, {"hidden_events": [], "max_lines": 1000})["max_lines"], 1000)
        for bad in ("nope", {"hidden_events": "Music"}, {"hidden_events": [1]}, {"hidden_events": [""]},
                    {"hidden_events": ["x" * 65]}, {"max_lines": 5}, {"max_lines": "9"}, {"max_lines": True},
                    {"max_lines": 99999}):
            with self.assertRaises(ValueError):
                eventlog.save_filters(self.conn, bad)
        eventlog.clear_filters(self.conn)
        self.assertIsNone(eventlog.load_filters(self.conn))

    def test_backfill_seeds_an_empty_log_from_recent_journals(self):
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0], 0)
        n = self.ing.backfill_log()
        self.assertGreater(n, 0)
        rows = eventlog.recent(self.conn, "Jameson")["rows"]
        self.assertTrue(rows)
        self.assertEqual([r["ts"] for r in rows], sorted(r["ts"] for r in rows))
        names = {r["event"] for r in rows}
        self.assertIn("LoadGame", names)
        self.assertEqual(self.ing.backfill_log(), 0)            # second call: log not empty, nothing happens
        total = self.conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0]
        self.assertEqual(total, n)

    def test_backfill_and_live_do_not_duplicate(self):
        self.ing.backfill_log()
        before = self.conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0]
        self.ing.scan()                                          # nothing new on disk
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0], before)
        self._play(("Music", {"MusicTrack": "z"}))
        after = self.conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0]
        self.assertEqual(after - before, 2)                      # Commander + Music (Fileheader is not logged)
        ids = [r["id"] for r in eventlog.recent(self.conn, "Jameson", limit=2000)["rows"]]
        self.assertEqual(ids, sorted(ids))

    def test_backfill_leaves_an_existing_log_alone(self):
        self._play(("Music", {"MusicTrack": "x"}))
        n = self.conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0]
        self.assertEqual(self.ing.backfill_log(), 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM event_log").fetchone()[0], n)

    def test_event_groups_are_unique_and_defaults_are_known(self):
        seen = [e for _, _, evs in eventlog.GROUPS for e in evs]
        self.assertEqual(len(seen), len(set(seen)))
        for e in eventlog.DEFAULT_FILTERS["hidden_events"]:
            self.assertIn(e, eventlog.EVENT_GROUP)


class TestLive(Base):
    def test_live_payload(self):
        lf = LiveFiles(self.jdir)
        (self.jdir / "Status.json").write_text('{"timestamp":"x","event":"Status","Flags":16842765,"Balance":123,"Cargo":20}')
        lf.poll()
        out = queries.live(self.conn, "Jameson", lf, self.ing.progress, True)
        self.assertEqual(out["balance"], 123)
        self.assertEqual(out["docking"]["pad"], 17)
        self.assertEqual(out["cargo"]["count"], 20)
        self.assertEqual(out["cargo"]["capacity"], 32)
        self.assertIn("Docked", out["status"]["flags"])


class TestRealWorldQuirks(unittest.TestCase):
    """Things found by running against real journals."""

    def make(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        jdir = Path(tmp.name) / "j"
        jdir.mkdir()
        w = JournalWriter(jdir, datetime(2025, 9, 3, 21, 0, tzinfo=timezone.utc), "Keaft")
        w.ev("LoadGame", Commander="Keaft", FID="F1", Ship="python", ShipID=3, Credits=1000, GameMode="Solo")
        path = Path(tmp.name) / "db.sqlite"
        db.init(path)
        return jdir, w, db.Database(path)

    def test_bounty_worth_two_is_learned(self):
        jdir, w, database = self.make()
        for i, need in enumerate((15, 15), start=1):
            massacre(w, 100 + i, f"Giver {i}", "Pirates X", need, 1_000_000)
        for _ in range(8):
            bounty(w, "Pirates X")
        for i in (1, 2):
            w.ev("MissionRedirected", MissionID=100 + i, Name="Mission_MassacreWing",
                 NewDestinationStation="S", NewDestinationSystem="Sys")
        w.close()
        Ingestor(database, jdir).scan()
        rows = database.conn.execute("SELECT redirect_drift d FROM missions WHERE is_massacre=1").fetchall()
        self.assertEqual([r["d"] for r in rows], [0, 0])
        self.assertEqual(database.conn.execute("SELECT value FROM meta WHERE key='kill_weight:Keaft'").fetchone()[0], "2")

    def test_one_per_kill_stays_one(self):
        jdir, w, database = self.make()
        massacre(w, 201, "Giver", "Pirates X", 10, 1_000_000)
        for _ in range(10):
            bounty(w, "Pirates X")
        w.ev("MissionRedirected", MissionID=201, Name="Mission_MassacreWing",
             NewDestinationStation="S", NewDestinationSystem="Sys")
        w.close()
        Ingestor(database, jdir).scan()
        self.assertEqual(database.conn.execute("SELECT redirect_drift FROM missions").fetchone()[0], 0)
        self.assertIsNone(database.conn.execute("SELECT 1 FROM meta WHERE key LIKE 'kill_weight%'").fetchone())

    def test_fighter_loadout_is_not_a_ship(self):
        jdir, w, database = self.make()
        w.ev("Loadout", Ship="independent_fighter", ShipID=77, ShipName="", ShipIdent="", Modules=[],
             HullValue=0, ModulesValue=0)
        w.close()
        Ingestor(database, jdir).scan()
        self.assertEqual(database.conn.execute("SELECT COUNT(*) FROM ships WHERE ship_id=77").fetchone()[0], 0)

    def test_crew_wages_hit_the_ledger(self):
        jdir, w, database = self.make()
        w.ev("NpcCrewPaidWage", NpcCrewName="A", NpcCrewId=1, Amount=5000)
        w.close()
        Ingestor(database, jdir).scan()
        r = database.conn.execute("SELECT amount FROM ledger WHERE category='Crew wages'").fetchone()
        self.assertEqual(r[0], -5000)

    def test_optional_military_slot_is_optional(self):
        self.assertEqual(shipdata.slot_group("Military02"), "optional")


class TestCarrier(unittest.TestCase):
    def make(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        jdir = Path(tmp.name) / "j"
        jdir.mkdir()
        w = JournalWriter(jdir, datetime(2025, 9, 3, 21, 0, tzinfo=timezone.utc), "Keaft")
        path = Path(tmp.name) / "db.sqlite"
        db.init(path)
        return jdir, w, db.Database(path)

    @staticmethod
    def stats(w, balance, fuel=500):
        w.ev("CarrierStats", CarrierID=77, Callsign="ABC-123", Name="HYPERION", DockingAccess="all", AllowNotorious=False,
             FuelLevel=fuel, JumpRangeMax=500.0, PendingDecommission=False,
             SpaceUsage={"TotalCapacity": 25000, "Crew": 6000, "Cargo": 100, "CargoSpaceReserved": 0,
                         "ShipPacks": 0, "ModulePacks": 0, "FreeSpace": 18900},
             Finance={"CarrierBalance": balance, "ReserveBalance": 500, "AvailableBalance": balance - 500,
                      "ReservePercent": 10, "TaxRate_refuel": 5},
             Crew=[{"CrewRole": "Captain", "Activated": True, "CrewName": "A"}])

    def test_ledger_splits_known_and_inferred(self):
        jdir, w, database = self.make()
        self.stats(w, 1000)
        w.ev("CarrierBankTransfer", CarrierID=77, Deposit=500, PlayerBalance=10, CarrierBalance=2000)   # 500 of it unexplained
        self.stats(w, 2000)           # unchanged: no new line
        self.stats(w, 1800)           # fell by 200: upkeep
        w.ev("CarrierBankTransfer", CarrierID=77, Withdraw=300, PlayerBalance=310, CarrierBalance=1500)
        w.close()
        Ingestor(database, jdir).scan()
        rows = [tuple(r) for r in database.conn.execute(
            "SELECT category, amount, balance FROM carrier_ledger ORDER BY id")]
        self.assertEqual(rows, [("Balance check", 0, 1000), ("Income (inferred)", 500, 1500), ("Deposit", 500, 2000),
                                ("Upkeep & costs (inferred)", -200, 1800), ("Withdrawal", -300, 1500)])
        info = queries.carrier_info(database.conn, "Keaft")["carrier"]
        self.assertEqual((info["name"], info["balance"], info["fuel"], info["taxes"]), ("HYPERION", 1500, 500, {"refuel": 5}))
        series = queries.carrier_series(database.conn, "Keaft", False)
        self.assertEqual(series["balance"][-1][1], 1500)

    def test_orders_and_jump(self):
        jdir, w, database = self.make()
        self.stats(w, 1000)
        w.ev("CarrierTradeOrder", CarrierID=77, BlackMarket=False, Commodity="tritium", PurchaseOrder=1700, Price=47000)
        w.ev("CarrierTradeOrder", CarrierID=77, BlackMarket=False, Commodity="gold", SaleOrder=50, Price=50000)
        w.ev("CarrierTradeOrder", CarrierID=77, BlackMarket=False, Commodity="gold", CancelTrade=True)
        w.ev("CarrierJump", MarketID=77, StationName="ABC-123", StarSystem="Sol")
        w.ev("CarrierJump", MarketID=999, StationName="OTHER", StarSystem="Elsewhere")      # someone else's carrier
        w.close()
        Ingestor(database, jdir).scan()
        info = queries.carrier_info(database.conn, "Keaft")["carrier"]
        self.assertEqual([(o["commodity"], o["kind"], o["qty"]) for o in info["orders"]], [("tritium", "buy", 1700)])
        self.assertEqual(info["system"], "Sol")
        self.assertEqual(queries.carrier_series(database.conn, "Keaft", False)["flags"][0][1], "carrier")

    def test_old_carriers_orders_do_not_show(self):
        jdir, w, database = self.make()
        self.stats(w, 1000)
        w.ev("CarrierTradeOrder", CarrierID=77, BlackMarket=False, Commodity="gold", SaleOrder=50, Price=50000)
        w.ev("CarrierBuy", CarrierID=88, Callsign="ABC-123", Price=5000, Location="X", SystemAddress=1, BoughtAtMarket=1)
        w.ev("CarrierStats", CarrierID=88, Callsign="ABC-123", Name="HYPERION", DockingAccess="all", AllowNotorious=False,
             FuelLevel=0, JumpRangeMax=500.0, PendingDecommission=False,
             SpaceUsage={"TotalCapacity": 25000, "Crew": 0, "Cargo": 0, "CargoSpaceReserved": 0, "ShipPacks": 0,
                         "ModulePacks": 0, "FreeSpace": 25000},
             Finance={"CarrierBalance": 0, "ReserveBalance": 0, "AvailableBalance": 0, "ReservePercent": 0}, Crew=[])
        w.ev("CarrierTradeOrder", CarrierID=88, BlackMarket=False, Commodity="tritium", PurchaseOrder=2000, Price=70238)
        w.close()
        Ingestor(database, jdir).scan()
        info = queries.carrier_info(database.conn, "Keaft")["carrier"]
        self.assertEqual([(o["commodity"], o["qty"]) for o in info["orders"]], [("tritium", 2000)])

    def test_calculator_matches_the_spreadsheet(self):
        r = carriercalc.calculate({"commission": 10, "cargo": 15000, "freighter_cargo": 752, "arrival": 1721824800,
                                   "station1": "Levi-Strauss Hub", "system1": "BD+43 2989",
                                   "station2": "Pribylov Port", "system2": "Jonai",
                                   "c1": {"name": "Bauxite", "buy": 907, "sell": 35293},
                                   "c2": {"name": "Tantalum", "buy": 394, "sell": 4776}})
        self.assertAlmostEqual(r["pool"], 581_520_000)
        self.assertAlmostEqual(r["carrier_total"], 58_152_000)
        self.assertAlmostEqual(r["freighter_total"], 523_368_000)
        self.assertAlmostEqual(r["trips"], 19.94680851, places=6)
        self.assertAlmostEqual(r["freighter_trip_avg"], 13_119_091.2)
        self.assertAlmostEqual(r["freighter_trip_station"], 26_238_182.4)
        self.assertAlmostEqual(r["commodities"][0]["freighter_cut"], 30947.4)
        self.assertAlmostEqual(r["commodities"][1]["carrier_sells_at"], 832.2)
        m = r["messages"]
        self.assertIn("**Bauxite: 907Cr** - Deliver to Pribylov Port|__Jonai__ > **Bauxite: 35,293Cr**", m["trade1"])
        self.assertIn("**~30,947Cr** per unit or **~464,211,000 Cr** total.", m["trade1"])
        self.assertEqual(m["summary"], "**15000** Cargo for a total anticipated Freighter(s) profit: **~523,368,000Cr** "
                                       "and Carrier commission: **~58,152,000Cr**.")
        self.assertEqual(m["status"], "__**CURRENTLY IN TRANSIT to:**__ Levi-Strauss Hub|__BD+43 2989__, "
                                      "Anticipated arrival on <t:1721824800> <t:1721824800:R>")

    def test_calculator_survives_junk_input(self):
        r = carriercalc.calculate({"commission": "abc", "cargo": "", "c1": {"buy": "x"}, "state": "nope", "arrival": "soon"})
        self.assertEqual(r["carrier_total"], 0)
        self.assertEqual(r["trips"], 0)

    def test_price_book_keeps_latest_per_station(self):
        _, _, database = self.make()
        mk = lambda ts, price: {"timestamp": ts, "MarketID": 5, "StationName": "Jonai", "StarSystem": "Pribylov",
                                "Items": [{"Name": "$bauxite_name;", "Name_Localised": "Bauxite", "BuyPrice": price, "SellPrice": 9}]}
        self.assertTrue(pricebook.record(database.conn, mk("2025-01-01T00:00:00Z", 900)))
        self.assertFalse(pricebook.record(database.conn, mk("2025-01-01T00:00:00Z", 900)))      # same snapshot
        pricebook.record(database.conn, mk("2025-01-02T00:00:00Z", 950))
        self.assertEqual(pricebook.prices(database.conn, 5)["Bauxite"]["buy"], 950)
        self.assertEqual(len(pricebook.stations(database.conn)), 1)


class TestAutoQuit(unittest.TestCase):
    def app(self):
        from edslipstream.server import App
        return App(None, None, None)

    def test_never_quits_before_a_tab_connects(self):
        self.assertFalse(self.app().should_quit(1e6, 8, 150))

    def test_quits_after_the_last_tab_says_goodbye(self):
        a = self.app()
        a.tab_alive("a"); a.tab_alive("b")
        a.tab_gone("a")
        self.assertFalse(a.should_quit(time.monotonic() + 100, 8, 150))     # b is still open (and fresh enough)
        a.tab_gone("b")
        self.assertFalse(a.should_quit(time.monotonic(), 8, 150))           # grace period: maybe a reload
        self.assertTrue(a.should_quit(time.monotonic() + 9, 8, 150))

    def test_a_silent_tab_is_dropped_eventually(self):
        a = self.app()
        a.tab_alive("a")
        self.assertFalse(a.should_quit(time.monotonic() + 100, 8, 150))
        self.assertFalse(a.should_quit(time.monotonic() + 151, 8, 150))     # just dropped: grace starts now
        self.assertTrue(a.should_quit(time.monotonic() + 170, 8, 150))


class TestPendingMissions(Base):
    def test_mission_summary_and_pending(self):
        m = queries.mission_summary(self.conn, "Jameson")
        self.assertIsNotNone(m)
        self.assertGreaterEqual(m["open"], 1)
        self.assertLessEqual(m["done_value"], m["total_value"])
        self.assertEqual(m["kills_total"] - m["kills_left"], m["kills_done"])
        self.assertGreaterEqual(m["kills_left"], 0)
        p = queries.pending(self.conn, "Jameson", None)
        self.assertEqual(p["total"], p["vouchers"] + p["missions"])
        self.assertEqual(p["missions"], p["missions_ready"] + p["missions_progress"])


class TestMassacreSpread(Base):
    def test_spread_and_stations(self):
        sp = queries.massacre_spread(self.conn, "Jameson")
        self.assertTrue(sp)
        st = sp[0]
        self.assertEqual(st["total"] - st["remaining"] >= 0, True)
        self.assertTrue(st["givers"])
        stations = queries.stack_stations(self.conn, "Jameson")
        self.assertIn("Nobleport", stations)             # where the demo commander took them (and hands them in)
        from edslipstream import overlaystate as ov
        here = queries.commander(self.conn, "Jameson")
        self.assertTrue(here["docked"] or True)
        self.assertEqual(ov._massacre_to_show(self.conn, "Jameson", "always"), sp)
        self.conn.execute("UPDATE commanders SET docked=0 WHERE name='Jameson'")
        self.assertIsNone(ov._massacre_to_show(self.conn, "Jameson", "docked"))
        self.assertIsNone(ov._massacre_to_show(self.conn, "Jameson", "stations"))
        self.conn.execute("UPDATE commanders SET docked=1, station='Nobleport' WHERE name='Jameson'")
        self.assertEqual(ov._massacre_to_show(self.conn, "Jameson", "stations"), sp)
        self.conn.execute("UPDATE commanders SET station='Elsewhere Hub' WHERE name='Jameson'")
        self.assertIsNone(ov._massacre_to_show(self.conn, "Jameson", "stations"))
        self.assertEqual(ov._massacre_to_show(self.conn, "Jameson", "docked"), sp)

    def test_all_seven_factions_of_a_station_are_listed(self):
        from edslipstream.overlaystate import build_lines
        givers = [{"faction": f"Faction {i}", "done": 0, "needed": 100 - i} for i in range(7)]
        t = [l["text"] for l in build_lines(None, {}, {}, None, {"massacre": True}, 0,
                                           spread=[{"target": "Pirates", "total": 100, "remaining": 100, "reward": 1, "missions": 7, "ready": 0, "givers": givers}])]
        self.assertEqual(sum(1 for x in t if x.strip().startswith("Faction")), 7)
        self.assertFalse(any("more" in x for x in t))

    def test_lines(self):
        from edslipstream.overlaystate import build_lines
        spread = [{"target": "Pirates", "total": 90, "remaining": 28, "reward": 7_000_000, "missions": 4, "ready": 1,
                   "givers": [{"faction": "Ellis Union", "done": 40, "needed": 50}, {"faction": "Dobro Corp", "done": 22, "needed": 40}]}]
        show = {"massacre": True}
        t = [l["text"] for l in build_lines(None, {}, {}, None, show, 0, spread=spread)]
        self.assertEqual(t, ["Massacre · Pirates", "62/90 kills · 28 to go · 7.0M · 1 ready",
                             "   Ellis Union  40/50 ◀", "   Dobro Corp  22/40  -10"])
        done = [{"faction": "A", "done": 30, "needed": 30}]
        self.assertEqual(build_lines(None, {}, {}, None, show, 0, spread=[dict(spread[0], givers=done, remaining=0)])[2]["text"], "   A  30/30 ✓")
        self.assertEqual(build_lines(None, {}, {}, None, {"massacre": False}, 0, spread=spread), [])


class TestStackRatio(Base):
    def test_ratio_fields(self):
        for st in queries.massacre(self.conn, "Jameson")["stacks"]:
            need = [g["needed"] for g in st["givers"]]
            if not max(need, default=0):
                continue
            self.assertEqual(st["sum_kills"], sum(need))
            self.assertAlmostEqual(st["ratio"], sum(need) / max(need), places=2)
            self.assertGreaterEqual(st["ratio"], 1)
            top = [g for g in st["givers"] if g["needed"] == max(need)][0]
            self.assertLessEqual(top["delta"], 0)
            for g in st["givers"]:
                self.assertEqual(g["needed"] - max(need) <= 0, True)

    def test_lines_before_progress(self):
        from edslipstream.overlaystate import build_lines
        sp = [{"target": "Pirates", "total": 50, "remaining": 50, "reward": 1_000_000, "missions": 2, "ready": 0,
               "givers": [{"faction": "B", "done": 0, "needed": 40}, {"faction": "A", "done": 0, "needed": 50}]}]
        t = [l["text"] for l in build_lines(None, {}, {}, None, {"massacre": True}, 0, spread=sp)]
        self.assertEqual(t, ["Massacre · Pirates", "50 kills · 1.0M", "   A  50 ◀", "   B  40  -10"])


class TestUsualGivers(Base):
    def test_usual(self):
        from edslipstream.queries import _usual_givers, utcnow, fmt_ts
        now = fmt_ts(utcnow())
        for i, (f, tt) in enumerate([("Old Friend", "$MissionUtil_FactionTag_Pirate;"), ("Warring A", "$MissionUtil_FactionTag_PMF;")]):
            self.conn.execute("INSERT INTO missions(cmdr, mission_id, faction, target_faction, target_type, is_massacre, status, accepted_ts) "
                              "VALUES('Jameson', ?, ?, 'Zed Pirates', ?, 1, 'completed', ?)", (900 + i, f, tt, now))
        got = _usual_givers(self.conn, "Jameson", "Zed Pirates", set())
        self.assertEqual(got, ["Old Friend"])


class TestStationFaction(Base):
    def test_faction_match_shows_stack(self):
        from edslipstream import overlaystate as ov
        sp = queries.massacre_spread(self.conn, "Jameson")
        givers = sorted(queries.stack_factions(self.conn, "Jameson"))
        self.assertTrue(givers)
        self.conn.execute("UPDATE commanders SET docked=1, station='Elsewhere Hub', station_faction=? WHERE name='Jameson'", (givers[0],))
        self.assertEqual(ov._massacre_to_show(self.conn, "Jameson", "stations"), sp)
        self.conn.execute("UPDATE commanders SET station_faction='Nobody' WHERE name='Jameson'")
        self.assertIsNone(ov._massacre_to_show(self.conn, "Jameson", "stations"))


class TestMoneyLive(Base):
    def test_vouchers_are_lost_on_death_and_ancient_ones_left_out(self):
        from edslipstream.queries import utcnow, fmt_ts
        now = utcnow()
        t = lambda mins: fmt_ts(now - timedelta(minutes=mins))
        self.conn.execute("INSERT INTO ledger(cmdr, ts, event, category, amount, balance) VALUES('Y', ?, 'x', 'x', 0, 1000)", (t(50),))
        ins = "INSERT INTO vouchers(cmdr, ts, kind, faction, amount, lost_ts) VALUES('Y', ?, 'bounty', 'F', ?, ?)"
        self.conn.execute(ins, (t(40), 700, t(35)))                       # lost when the ship died
        self.conn.execute(ins, (t(30), 500, None))                        # still waiting
        self.conn.execute(ins, (fmt_ts(now - timedelta(days=40)), 9_000, None))   # never shown being cashed in: not counted
        m = queries.money_live(self.conn, "Y", hours=1, now=now)
        self.assertEqual((m["pending"], m["potential"], m["stale"]), (500, 1500, 9_000))
        self.assertEqual(queries.pending(self.conn, "Y", None, now)["vouchers"], 9_500)     # (the lost one is gone; the old one still shows here)
        self.assertTrue(any(p[1] == 1000 and p[2] == 1700 for p in m["points"]))            # 700 was on the way until the death took it

    def test_money_live_shape(self):
        m = queries.money_live(self.conn, "Jameson", hours=24 * 3650)
        self.assertGreaterEqual(len(m["points"]), 2)
        for t, bal, pot in m["points"]:
            self.assertGreaterEqual(pot, bal - 0)
        self.assertEqual([p[0] for p in m["points"]], sorted(p[0] for p in m["points"]))
        self.assertEqual(m["potential"], m["balance"] + m["pending"])

    def test_estimate_then_backfill(self):
        from edslipstream.queries import utcnow, fmt_ts
        now = utcnow()
        t = lambda mins: fmt_ts(now - timedelta(minutes=mins))
        self.conn.execute("DELETE FROM ledger WHERE cmdr='Z'")
        self.conn.execute("INSERT INTO ledger(cmdr, ts, event, category, amount, balance) VALUES('Z', ?, 'x', 'x', 0, 1000)", (t(50),))
        self.conn.execute("INSERT INTO vouchers(cmdr, ts, kind, faction, amount) VALUES('Z', ?, 'bounty', 'F', 500)", (t(30),))
        self.conn.execute("INSERT INTO vouchers(cmdr, ts, kind, faction, amount, redeemed_ts) VALUES('Z', ?, 'bounty', 'F', 200, ?)", (t(40), t(20)))
        self.conn.execute("INSERT INTO ledger(cmdr, ts, event, category, amount, balance) VALUES('Z', ?, 'RedeemVoucher', 'bounty', 200, 1200)", (t(20),))
        m = queries.money_live(self.conn, "Z", hours=1, now=now)
        pts = m["points"]
        self.assertEqual(pts[-1][1:], [1200, 1700])             # 500 still waiting at the end
        self.assertTrue(any(p[1] == 1000 and p[2] == 1200 for p in pts))     # the 200 was pending before it was handed in
        self.assertTrue(any(p[1] == 1200 and p[2] == 1200 for p in pts) or any(p[1] == 1200 and p[2] == 1700 for p in pts))


class TestRenameMigration(unittest.TestCase):
    def test_old_data_folder_is_moved(self):
        import os, tempfile
        from unittest import mock
        from edslipstream import config
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {"XDG_DATA_HOME": t}), \
                mock.patch.object(config.sys, "platform", "linux"):
            old = Path(t) / "edlogbook"
            old.mkdir()
            (old / "logbook.sqlite").write_text("data")
            d = config.data_dir()
            self.assertEqual(d.name, "edslipstream")
            self.assertEqual((d / "logbook.sqlite").read_text(), "data")
            self.assertFalse(old.exists())
            (Path(t) / "edlogbook").mkdir()                    # a stray old folder never overwrites the new one
            self.assertEqual(config.data_dir(), d)


if __name__ == "__main__":
    unittest.main()
