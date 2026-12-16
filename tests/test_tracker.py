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
from tracker.core import PasswordNotSet, Tracker, WrongPassword, ResetLocked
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
