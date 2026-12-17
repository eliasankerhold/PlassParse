import json
import os
import shutil
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tracker.config import ConfigError, load_config
from tracker.core import (HISTORY_HEADER, ManualEntryError, PasswordNotSet, ResetLocked, Tracker, WrongPassword,
                          parse_value_nm)
from tracker.state import StateError
from tracker.logparser import LogFormatError, parse_header
from tracker.security import PasswordError, set_password, verify_password

CHANNELS = [("DO Evap Process", "D"), ("DI Evap Shutter Substrate O", "D"),
            ("AO Crucible Position", "A"), ("AO Xtal Rate", "A"), ("AI Evap EBG HV", "A")]


def _s(text):
    b = text.encode("cp1252")
    return struct.pack("<H", len(b)) + b


def write_log(path, rate, pos, hv, shut, interval=1.0):
    """Write a synthetic PLASSYS-style log (same binary layout as the real ones)."""
    out = bytearray(b"Wl" + struct.pack("<HIf", 12, len(CHANNELS), interval))
    for name, kind in CHANNELS:
        out += struct.pack("<H", 1) + _s(name) + _s("%1d" if kind == "D" else "%1.1f")
        out += b"\xff\xff\x02\x00" if kind == "D" else struct.pack("<ff", 100.0, 0.0)
    for i in range(len(rate)):
        out += struct.pack("<HH", 1, shut[i]) + struct.pack("<fff", pos[i], rate[i], hv[i])
    with open(path, "wb") as f:
        f.write(out)


def make_run(path, interval=1.0):
    """zeros | 300 samples @0.2 nm/s in pocket 1 (first 100 with shutter open) | zeros |
       100 @0.1 in pocket 2 | zeros | 100 @0.2 at an unknown position."""
    rate, pos, hv, shut = [], [], [], []

    def add(n, r, p, s=0):
        rate.extend([r] * n); pos.extend([p] * n); hv.extend([10.0 if r else 0.0] * n); shut.extend([s] * n)
    add(5, 0, 210.7)
    add(100, 0.2, 210.7, 1)
    add(200, 0.2, 210.7, 0)
    add(5, 0, 210.7)
    add(5, 0, 364.2)
    add(100, 0.1, 364.2)
    add(5, 0, 364.2)
    add(5, 0, 100.0)
    add(100, 0.2, 100.0)
    add(5, 0, 100.0)
    write_log(path, rate, pos, hv, shut, interval)


CONFIG = """
[paths]
logfiles_dir = "logs"
backup_dir = "backup"
tool_log_dir = "toollogs"
[processing]
pocket_tolerance_mm = 5.0
[[pockets]]
number = 1
name = "Al"
position_mm = 210.7
[[pockets]]
number = 2
name = "Ti"
position_mm = 364.2
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "logs", "sub", "deeper"))
        self.cfg_path = os.path.join(self.d, "config.toml")
        with open(self.cfg_path, "w") as f:
            f.write(CONFIG)
        self.cfg = load_config(self.cfg_path)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def log(self, rel, age_s=100, **kw):
        p = os.path.join(self.d, "logs", rel)
        make_run(p, **kw)
        t = time.time() - age_s
        os.utime(p, (t, t))
        return p

    def tracker(self):
        return Tracker(load_config(self.cfg_path))


class TestIntegration(Base):
    def test_values(self):
        self.log("a.log")
        tr = self.tracker()
        tr.update()
        s = tr.snapshot()
        self.assertAlmostEqual(s["rows"][0]["qcm_nm"], 60.0, places=3)        # 300 * 0.2
        self.assertAlmostEqual(s["rows"][0]["substrate_nm"], 19.95, places=3)  # 100 * 0.2, +-half a sample at the shutter edges
        self.assertAlmostEqual(s["rows"][1]["qcm_nm"], 10.0, places=3)        # 100 * 0.1
        self.assertAlmostEqual(s["rows"][1]["substrate_nm"], 0.0, places=3)
        self.assertAlmostEqual(s["unassigned"]["qcm_nm"], 20.0, places=3)
        self.assertAlmostEqual(s["total"]["qcm_nm"], 90.0, places=3)

    def test_tooling_and_gun_gate(self):
        self.log("a.log")
        with open(self.cfg_path, "w") as f:
            f.write(CONFIG.replace('position_mm = 210.7', 'position_mm = 210.7\ntooling = 0.5'))
        tr = self.tracker()
        tr.update()
        self.assertAlmostEqual(tr.snapshot()["rows"][0]["qcm_nm"], 30.0, places=3)

    def test_update_twice_no_double_count(self):
        self.log("a.log")
        tr = self.tracker()
        tr.update()
        r = tr.update()
        self.assertEqual((r.new_files, r.changed_files), (0, 0))
        self.assertAlmostEqual(tr.snapshot()["total"]["qcm_nm"], 90.0, places=3)

    def test_nested_dirs_pattern_and_multiple_files(self):
        self.log("a.log")
        self.log("sub/deeper/b.log")
        p = os.path.join(self.d, "logs", "notes.txt")
        open(p, "w").write("ignore me")
        tr = self.tracker()
        r = tr.update()
        self.assertEqual(r.new_files, 2)
        self.assertAlmostEqual(tr.snapshot()["rows"][0]["qcm_nm"], 120.0, places=3)

    def test_changed_file_is_replaced_not_added(self):
        p = self.log("a.log")
        tr = self.tracker()
        tr.update()
        make_run(p)                     # same content, but new mtime (file "still being written")
        os.utime(p, (time.time() - 50, time.time() - 50))
        r = tr.update()
        self.assertEqual(r.changed_files, 1)
        self.assertAlmostEqual(tr.snapshot()["total"]["qcm_nm"], 90.0, places=3)

    def test_unreadable_file_reported_once_and_cached(self):
        p = os.path.join(self.d, "logs", "junk.log")
        open(p, "wb").write(b"this is not a plassys log at all")
        self.log("a.log")
        tr = self.tracker()
        r = tr.update()
        self.assertEqual(len(r.failed), 1)
        self.assertAlmostEqual(tr.snapshot()["total"]["qcm_nm"], 90.0, places=3)
        self.assertEqual(tr.snapshot()["files_failed"], 1)
        with self.assertRaises(LogFormatError):
            parse_header(b"nonsense")

    def test_state_persisted_and_backup_written(self):
        self.log("a.log")
        tr = self.tracker()
        tr.update()
        tr2 = self.tracker()
        self.assertAlmostEqual(tr2.snapshot()["total"]["qcm_nm"], 90.0, places=3)
        self.assertTrue(os.path.isfile(os.path.join(self.d, "backup", "thickness_state_backup.json")))

    def test_corrupt_state_falls_back_to_backup(self):
        self.log("a.log")
        tr = self.tracker()
        tr.update()
        open(tr.store.path, "w").write("{broken")
        tr2 = self.tracker()
        self.assertTrue(tr2.startup_warnings)
        self.assertAlmostEqual(tr2.snapshot()["total"]["qcm_nm"], 90.0, places=3)

    def test_config_change_triggers_reintegration(self):
        self.log("a.log")
        tr = self.tracker()
        tr.update()
        with open(self.cfg_path, "w") as f:
            f.write(CONFIG.replace("210.7", "100.0").replace("364.2", "364.2"))
        tr2 = self.tracker()
        self.assertTrue(tr2.snapshot()["config_changed"])
        r = tr2.update()
        self.assertTrue(r.warnings)
        s = tr2.snapshot()
        self.assertAlmostEqual(s["rows"][0]["qcm_nm"], 20.0, places=3)      # pocket 1 is now at 100 mm
        self.assertAlmostEqual(s["unassigned"]["qcm_nm"], 60.0, places=3)

    def test_initial_since_ignores_old_files(self):
        self.log("old.log", age_s=10 * 86400)
        self.log("new.log", age_s=60)
        with open(self.cfg_path, "w") as f:
            f.write(CONFIG.replace("[processing]", "[processing]\ninitial_since = \"2000-01-01 00:00:00\""))
        tr = self.tracker()
        self.assertEqual(tr.update().new_files, 2)
        import datetime
        since = (datetime.datetime.now() - datetime.timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        with open(self.cfg_path, "w") as f:
            f.write(CONFIG.replace("[processing]", f"[processing]\ninitial_since = \"{since}\""))
        shutil.rmtree(os.path.join(self.d, "state"))
        shutil.rmtree(os.path.join(self.d, "backup"))
        tr = self.tracker()
        self.assertEqual(tr.update().new_files, 1)


class TestReset(Base):
    def setUp(self):
        super().setUp()
        self.pw = os.path.join(self.d, "reset_password.json")
        self.log("a.log")
        self.tr = self.tracker()
        self.tr.update()

    def test_no_password_set(self):
        with self.assertRaises(PasswordNotSet):
            self.tr.reset("anything")
        self.assertAlmostEqual(self.tr.snapshot()["total"]["qcm_nm"], 90.0, places=3)

    def test_wrong_password_and_lockout(self):
        set_password(self.pw, "secret123")
        with self.assertRaises(WrongPassword):
            self.tr.reset("nope")
        with self.assertRaises(ResetLocked):
            self.tr.reset("secret123")                 # locked out right after a failure
        self.assertAlmostEqual(self.tr.snapshot()["total"]["qcm_nm"], 90.0, places=3)

    def test_reset_saves_log_zeroes_and_ignores_old_files(self):
        set_password(self.pw, "secret123")
        path = self.tr.reset("secret123")
        data = json.load(open(path))
        self.assertAlmostEqual(data["pockets"][0]["qcm_nm"], 60.0, places=3)
        self.assertRegex(os.path.basename(path), r"^reset_\d{8}_\d{6}\.json$")
        s = self.tr.snapshot()
        self.assertEqual(s["total"]["qcm_nm"], 0.0)
        self.assertNotEqual(s["last_reset"], "never")
        self.tr.update()                                # old file is older than reset -> not counted
        self.assertEqual(self.tr.snapshot()["total"]["qcm_nm"], 0.0)
        self.log("new.log", age_s=-30)                  # saved after the reset
        self.tr.update()
        self.assertAlmostEqual(self.tr.snapshot()["total"]["qcm_nm"], 90.0, places=3)
        hist = open(os.path.join(self.d, "toollogs", "reset_history.csv")).read().splitlines()
        self.assertEqual(len(hist), 1 + 3)              # header + 2 pockets + unassigned

    def test_reset_survives_restart(self):
        set_password(self.pw, "secret123")
        self.tr.reset("secret123")
        tr2 = self.tracker()
        self.assertEqual(tr2.snapshot()["total"]["qcm_nm"], 0.0)
        self.assertNotEqual(tr2.snapshot()["last_reset"], "never")


class TestExclusions(Base):
    def cfg_with(self, paths_extra="", logs="logs", backup="backup", toollogs="toollogs"):
        txt = CONFIG.replace('logfiles_dir = "logs"', f'logfiles_dir = "{logs}"') \
                    .replace('backup_dir = "backup"', f'backup_dir = "{backup}"') \
                    .replace('tool_log_dir = "toollogs"', f'tool_log_dir = "{toollogs}"') \
                    .replace("[paths]\n", "[paths]\n" + paths_extra + "\n", 1)
        with open(self.cfg_path, "w") as f:
            f.write(txt)

    def test_relative_exclusion_prunes_directory_and_children_but_not_lookalikes(self):
        os.makedirs(os.path.join(self.d, "logs", "sub2"))
        self.log("a.log")
        self.log("sub/b.log")
        self.log("sub/deeper/c.log")
        self.log("sub2/d.log")                              # 'sub2' must NOT be excluded by 'sub'
        junk = os.path.join(self.d, "logs", "sub", "junk.log")
        open(junk, "wb").write(b"garbage")                  # would be reported if the folder were entered
        self.cfg_with('exclude_dirs = ["sub"]')
        tr = self.tracker()
        r = tr.update()
        self.assertEqual(r.new_files, 2)                    # a.log + sub2/d.log
        self.assertEqual(r.failed, [])
        self.assertAlmostEqual(tr.snapshot()["rows"][0]["qcm_nm"], 120.0, places=3)

    def test_nested_and_absolute_exclusion(self):
        self.log("a.log")
        self.log("sub/b.log")
        self.log("sub/deeper/c.log")
        absdir = os.path.join(self.d, "logs", "sub", "deeper")
        self.cfg_with(f'exclude_dirs = ["{absdir.replace(os.sep, "/")}"]')
        tr = self.tracker()
        self.assertEqual(tr.update().new_files, 2)          # c.log excluded, a.log and b.log counted

    def test_exclusion_added_later_removes_counted_files_and_can_be_undone(self):
        self.log("a.log")
        self.log("sub/b.log")
        tr = self.tracker()
        tr.update()
        self.assertAlmostEqual(tr.snapshot()["rows"][0]["qcm_nm"], 120.0, places=3)
        self.cfg_with('exclude_dirs = ["sub"]')
        tr = self.tracker()
        r = tr.update()
        self.assertEqual(r.excluded_removed, 1)
        self.assertTrue(any("excluded" in w for w in r.warnings))
        self.assertAlmostEqual(tr.snapshot()["rows"][0]["qcm_nm"], 60.0, places=3)
        self.assertEqual(tr.snapshot()["files_counted"], 1)
        self.cfg_with("")                                   # exclusion removed again -> counted again
        tr = self.tracker()
        tr.update()
        self.assertAlmostEqual(tr.snapshot()["rows"][0]["qcm_nm"], 120.0, places=3)

    def test_exclusion_does_not_force_reintegration(self):
        self.log("a.log")
        self.log("sub/b.log")
        tr = self.tracker()
        tr.update()
        self.cfg_with('exclude_dirs = ["sub"]')
        self.assertFalse(self.tracker().snapshot()["config_changed"])

    def test_own_directories_inside_log_dir_are_never_scanned(self):
        self.log("a.log")
        for sub in ("toollogs", "backup", "state"):
            os.makedirs(os.path.join(self.d, "logs", sub))
            open(os.path.join(self.d, "logs", sub, "tracker.log"), "w").write("2026 INFO text")
        self.cfg_with("state_dir = \"logs/state\"", toollogs="logs/toollogs", backup="logs/backup")
        tr = self.tracker()
        r = tr.update()
        self.assertEqual((r.considered, r.failed), (1, []))

    def test_tool_log_dir_equal_to_log_dir_skips_tracker_log_by_name(self):
        self.log("a.log")
        open(os.path.join(self.d, "logs", "tracker.log"), "w").write("2026 INFO text")
        self.cfg_with("", toollogs="logs")
        tr = self.tracker()
        r = tr.update()
        self.assertEqual((r.considered, r.failed), (1, []))

    def test_missing_exclusion_directory_gives_warning_not_error(self):
        self.log("a.log")
        self.cfg_with('exclude_dirs = ["does_not_exist"]')
        r = self.tracker().update()
        self.assertTrue(any("not found" in w for w in r.warnings))
        self.assertEqual(r.new_files, 1)

    def test_invalid_exclusion_config(self):
        for bad in ('exclude_dirs = "sub"', 'exclude_dirs = ["."]', 'exclude_dirs = [".."]'):
            self.cfg_with(bad)
            with self.assertRaises(ConfigError, msg=bad):
                load_config(self.cfg_path)


class TestManualEntries(Base):
    def setUp(self):
        super().setUp()
        self.pw = os.path.join(self.d, "reset_password.json")
        self.log("a.log")
        self.tr = self.tracker()
        self.tr.update()

    def test_manual_value_is_kept_apart_from_log_values_and_flagged(self):
        e = self.tr.add_manual(1, 12.5, "profilometer check")
        self.assertEqual((e["id"], e["source"], e["pocket"]), (1, "manual", 1))
        s = self.tr.snapshot()
        r = s["rows"][0]
        self.assertAlmostEqual(r["qcm_nm"], 60.0, places=3)                 # log values untouched
        self.assertAlmostEqual(r["substrate_nm"], 19.95, places=3)
        self.assertAlmostEqual(r["manual_nm"], 12.5, places=6)
        self.assertAlmostEqual(r["total_nm"], 72.5, places=3)
        self.assertEqual(s["rows"][1]["manual_nm"], 0.0)
        self.assertAlmostEqual(s["total"]["qcm_nm"], 90.0, places=3)        # totals keep both sources apart
        self.assertAlmostEqual(s["total"]["manual_nm"], 12.5, places=6)
        self.assertAlmostEqual(s["total"]["total_nm"], 102.5, places=3)
        me = s["manual_entries"][0]
        self.assertEqual((me["source"], me["comment"]), ("manual", "profilometer check"))
        self.assertTrue(me["user"])

    def test_manual_entries_survive_update_config_change_and_restart(self):
        self.tr.add_manual(2, 5.0, "start offset")
        self.tr.update()
        with open(self.cfg_path, "w") as f:
            f.write(CONFIG.replace("210.7", "100.0"))                       # changes fingerprint -> full re-integration
        tr2 = self.tracker()
        tr2.update()
        self.assertAlmostEqual(tr2.snapshot()["rows"][1]["manual_nm"], 5.0, places=6)
        self.assertEqual(len(tr2.snapshot()["manual_entries"]), 1)

    def test_validation(self):
        bad = [(1, 0, "zero value"), (1, 1000.01, "too large"), (1, -1000.01, "too large"),
               (1, float("nan"), "nan value"), (1, float("inf"), "inf value"),
               (1, 5, "  "), (1, 5, "ab"), (9, 5, "unknown pocket")]
        for pocket, v, c in bad:
            with self.assertRaises(ManualEntryError, msg=str((pocket, v, c))):
                self.tr.add_manual(pocket, v, c)
        self.assertEqual(self.tr.snapshot()["manual_entries"], [])
        self.tr.add_manual(1, 1000.0, "limit is allowed")
        self.tr.add_manual(1, -1000.0, "negative limit is allowed")

    def test_parse_value_nm(self):
        self.assertEqual(parse_value_nm(" 12,5 "), 12.5)
        self.assertEqual(parse_value_nm("-3.25"), -3.25)
        for bad in ("abc", "", "1,234.5", "nan", "inf", "1 2 3x"):
            with self.assertRaises(ManualEntryError, msg=bad):
                parse_value_nm(bad)

    def test_negative_values_are_allowed_and_ids_are_sequential(self):
        self.tr.add_manual(1, 10.0, "first entry")
        e = self.tr.add_manual(1, -4.0, "correction of #1")
        self.assertEqual(e["id"], 2)
        self.assertAlmostEqual(self.tr.snapshot()["rows"][0]["manual_nm"], 6.0, places=6)

    def test_entries_persist_in_state_and_backup(self):
        self.tr.add_manual(1, 7.0, "persist me")
        self.assertEqual(len(self.tracker().snapshot()["manual_entries"]), 1)
        os.remove(self.tr.store.path)                                       # restored from backup
        self.assertEqual(len(self.tracker().snapshot()["manual_entries"]), 1)

    def test_failed_save_rolls_back(self):
        def boom(_state):
            raise OSError("disk full")
        self.tr.store.save = boom
        with self.assertRaises(OSError):
            self.tr.add_manual(1, 7.0, "will not be stored")
        self.assertEqual(self.tr.snapshot()["manual_entries"], [])
        self.assertEqual(self.tr.state["manual_counter"], 0)

    def test_entry_for_pocket_removed_from_config_is_shown_as_orphaned(self):
        self.tr.add_manual(2, 5.0, "pocket 2 offset")
        with open(self.cfg_path, "w") as f:
            f.write(CONFIG.split("[[pockets]]\nnumber = 2")[0])
        s = self.tracker().snapshot()
        self.assertEqual(s["orphaned"], {"manual_nm": 5.0, "pockets": [2]})
        self.assertAlmostEqual(s["total"]["manual_nm"], 5.0, places=6)      # never silently dropped

    def test_reset_saves_manual_entries_flagged_and_clears_them(self):
        set_password(self.pw, "secret123")
        self.tr.add_manual(1, 12.5, "profilometer check")
        self.tr.add_manual(2, -3.0, "wrong earlier value")
        path = self.tr.reset("secret123")
        data = json.load(open(path))
        self.assertEqual(data["sources"]["manual_nm"], "manual entries")
        self.assertEqual([(e["pocket"], e["value_nm"], e["source"]) for e in data["manual_entries"]],
                         [(1, 12.5, "manual"), (2, -3.0, "manual")])
        self.assertAlmostEqual(data["pockets"][0]["qcm_nm"], 60.0, places=3)   # logs and manual stay separate
        self.assertAlmostEqual(data["pockets"][0]["manual_nm"], 12.5, places=6)
        import csv
        rows = list(csv.DictReader(open(os.path.join(self.d, "toollogs", "reset_history.csv"), encoding="utf-8")))
        self.assertEqual(list(rows[0].keys()), HISTORY_HEADER)
        man = [r for r in rows if r["source"] == "manual"]
        self.assertEqual([(r["pocket"], r["manual_nm"], r["qcm_nm"]) for r in man], [("1", "12.500", ""), ("2", "-3.000", "")])
        self.assertEqual(man[0]["comment"], "profilometer check")
        self.assertTrue(all(r["manual_nm"] == "" for r in rows if r["source"] == "logs"))
        self.assertEqual(self.tr.snapshot()["manual_entries"], [])
        self.assertEqual(self.tr.snapshot()["total"]["manual_nm"], 0.0)
        self.assertEqual(self.tr.add_manual(1, 1.0, "after the reset")["id"], 3)   # IDs stay unique across resets

    def test_old_format_reset_history_is_renamed_not_appended(self):
        set_password(self.pw, "secret123")
        os.makedirs(os.path.join(self.d, "toollogs"))
        old = os.path.join(self.d, "toollogs", "reset_history.csv")
        open(old, "w", encoding="utf-8").write("reset_time,previous_reset,pocket,name,position_mm,qcm_nm,substrate_nm\n"
                                              "2026-01-01 10:00:00,never,1,Al,210.7,5.000,1.000\n")
        self.tr.reset("secret123")
        v1 = os.path.join(self.d, "toollogs", "reset_history_v1.csv")
        self.assertIn("2026-01-01 10:00:00", open(v1, encoding="utf-8").read())
        self.assertEqual(open(old, encoding="utf-8").readline().strip(), ",".join(HISTORY_HEADER))

    def test_wrong_password_reset_keeps_manual_entries(self):
        set_password(self.pw, "secret123")
        self.tr.add_manual(1, 3.0, "keep me")
        with self.assertRaises(WrongPassword):
            self.tr.reset("nope")
        self.assertEqual(len(self.tr.snapshot()["manual_entries"]), 1)


class TestStateMigration(Base):
    def test_schema_1_state_is_migrated_without_loss(self):
        self.log("a.log")
        tr = self.tracker()
        tr.update()
        st = json.load(open(tr.store.path))
        st["schema"] = 1                                    # what the v1.0.0 tool wrote
        del st["manual"], st["manual_counter"]
        json.dump(st, open(tr.store.path, "w"))
        tr2 = self.tracker()
        self.assertEqual(tr2.store.migrated_from, 1)
        s = tr2.snapshot()
        self.assertAlmostEqual(s["total"]["qcm_nm"], 90.0, places=3)
        self.assertEqual(s["manual_entries"], [])
        tr2.add_manual(1, 2.0, "after migration")
        self.assertEqual(json.load(open(tr2.store.path))["schema"], 2)

    def test_unknown_future_schema_is_refused(self):
        self.log("a.log")
        tr = self.tracker()
        tr.update()
        for path in (tr.store.path, tr.store.backup_path):
            st = json.load(open(path))
            st["schema"] = 99
            json.dump(st, open(path, "w"))
        with self.assertRaises(StateError):
            self.tracker()


class TestPasswordAndConfig(unittest.TestCase):
    def test_password_rules(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "pw.json")
        with self.assertRaises(PasswordError):
            set_password(p, "short")
        set_password(p, "firstpass")
        self.assertTrue(verify_password(p, "firstpass"))
        self.assertFalse(verify_password(p, "FirstPass"))
        with self.assertRaises(PasswordError):
            set_password(p, "secondpass")               # old password required
        with self.assertRaises(PasswordError):
            set_password(p, "secondpass", "wrong")
        set_password(p, "secondpass", "firstpass")
        self.assertTrue(verify_password(p, "secondpass"))
        self.assertNotIn("firstpass", open(p).read())
        shutil.rmtree(d)

    def test_config_validation(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "c.toml")
        open(p, "w").write(CONFIG.replace('number = 2', 'number = 1'))
        with self.assertRaises(ConfigError):
            load_config(p)
        open(p, "w").write(CONFIG.replace('364.2', '212.0'))
        with self.assertRaises(ConfigError):
            load_config(p)                              # positions closer than tolerance
        open(p, "w").write("[paths]\nlogfiles_dir='x'\n")
        with self.assertRaises(ConfigError):
            load_config(p)
        shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main(verbosity=2)
