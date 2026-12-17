"""Application logic (no GUI): update, reset, status."""
import csv
import fnmatch
import getpass
import json
import logging
import logging.handlers
import math
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional

from . import __version__
from .config import Config
from .integrate import UNASSIGNED, integrate_file
from .logparser import LogFormatError
from .security import PasswordError, password_is_set, verify_password
from .state import StateStore, new_state

log = logging.getLogger("tracker")
TIME_FMT = "%Y-%m-%d %H:%M:%S"
MAX_MANUAL_NM = 1000.0          # manual entries with a larger absolute value are rejected
MIN_COMMENT_LEN = 3
HISTORY_HEADER = ["reset_time", "previous_reset", "source", "pocket", "name", "position_mm",
                  "qcm_nm", "substrate_nm", "manual_nm", "entry_time", "user", "comment"]


class ResetError(Exception):
    pass


class PasswordNotSet(ResetError):
    pass


class WrongPassword(ResetError):
    pass


class ManualEntryError(Exception):
    """A manually entered value was rejected (message is meant for the user)."""


def parse_value_nm(text) -> float:
    """Parse user input such as '12.5' or '12,5' (decimal comma) into a finite float."""
    t = str(text).strip().replace(" ", "").replace("\u00a0", "")
    if "," in t and "." in t:
        raise ManualEntryError("Use either ',' or '.' as decimal separator, without thousands separators.")
    try:
        v = float(t.replace(",", "."))
    except ValueError:
        raise ManualEntryError(f"'{str(text).strip()}' is not a number.")
    if not math.isfinite(v):
        raise ManualEntryError("The value must be a finite number.")
    return v


class ResetLocked(ResetError):
    def __init__(self, seconds):
        super().__init__(f"Too many wrong attempts. Try again in {int(seconds) + 1} s.")
        self.seconds = seconds


def setup_logging(cfg: Config) -> None:
    os.makedirs(cfg.tool_log_dir, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(os.path.join(cfg.tool_log_dir, "tracker.log"),
                                             maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.handlers = [h]
    log.setLevel(logging.INFO)


@dataclass
class UpdateResult:
    considered: int = 0
    new_files: int = 0
    changed_files: int = 0
    failed: List[str] = field(default_factory=list)      # "path: error"
    warnings: List[str] = field(default_factory=list)
    excluded_removed: int = 0                             # counted files dropped because their folder is now excluded


def _norm(path: str) -> str:
    """Absolute, normalised, case-folded on Windows: the form used for all path comparisons and state keys."""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _is_under(path: str, directory: str) -> bool:
    """True if `path` is `directory` or lies below it (whole path components, so 'a/test' != 'a/test2')."""
    return path == directory or path.startswith(directory.rstrip(os.sep) + os.sep)


def _fmt_time(iso: Optional[str]) -> str:
    return datetime.fromisoformat(iso).strftime(TIME_FMT) if iso else "never"


class Tracker:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.store = StateStore(cfg.state_dir, cfg.backup_dir)
        self._lock = threading.RLock()
        self._fail_count = 0
        self._locked_until = 0.0
        self.state, self.startup_warnings = self.store.load()
        for w in self.startup_warnings:
            log.warning(w)
        if self.store.migrated_from:
            log.info("State file upgraded from schema %s (manual entries added, nothing else changed)",
                     self.store.migrated_from)
        self._exclusions = self._effective_exclusions()
        if self._exclusions:
            log.info("Excluded from scan: %s", sorted(self._exclusions))

    # ---------- excluded directories
    def _effective_exclusions(self) -> set:
        """Directories skipped by the scan: those in the config plus the tool's own backup / log / state
        directories whenever they lie inside the log directory (so tracker.log etc. are never scanned)."""
        root = _norm(self.cfg.logfiles_dir)
        excl = {_norm(d) for d in self.cfg.exclude_dirs}
        for own in (self.cfg.backup_dir, self.cfg.tool_log_dir, self.cfg.state_dir):
            n = _norm(own)
            if n != root and _is_under(n, root):
                excl.add(n)
        return excl

    def _is_excluded(self, path: str) -> bool:
        return any(_is_under(path, ex) for ex in self._exclusions)

    # ---------- helpers
    def _since(self) -> float:
        if self.state["last_reset"]:
            return datetime.fromisoformat(self.state["last_reset"]).timestamp()
        if self.cfg.initial_since:
            return self.cfg.initial_since.timestamp()
        return 0.0

    def _scan(self, since: float):
        found = []
        own_log = _norm(os.path.join(self.cfg.tool_log_dir, "tracker.log"))   # also if tool_log_dir == logfiles_dir
        for root, dirs, files in os.walk(self.cfg.logfiles_dir):
            dirs[:] = [d for d in dirs if _norm(os.path.join(root, d)) not in self._exclusions]   # prune: not entered
            for fn in files:
                if fnmatch.fnmatch(fn.lower(), self.cfg.log_pattern.lower()):
                    p = os.path.join(root, fn)
                    if _norm(p) == own_log:
                        continue
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    if st.st_mtime > since:
                        found.append((st.st_mtime, os.path.normcase(os.path.normpath(p)), st.st_size))
        found.sort()
        return found

    @staticmethod
    def _totals(files: dict) -> dict:
        tot: Dict[str, Dict[str, float]] = {}
        for entry in files.values():
            for k, (q, s) in entry["contrib"].items():
                t = tot.setdefault(k, {"qcm_nm": 0.0, "substrate_nm": 0.0})
                t["qcm_nm"] += q
                t["substrate_nm"] += s
        return tot

    # ---------- update
    def update(self, progress: Optional[Callable[[int, int, str], None]] = None) -> UpdateResult:
        with self._lock:
            res = UpdateResult()
            st = self.state
            if not os.path.isdir(self.cfg.logfiles_dir):
                raise FileNotFoundError(f"Log directory not found: {self.cfg.logfiles_dir}")
            fp = self.cfg.fingerprint()
            if st["fingerprint"] is not None and st["fingerprint"] != fp:
                msg = "Configuration affecting the calculation changed: re-integrating all log files since last reset."
                log.warning(msg)
                res.warnings.append(msg)
                if st["files"]:
                    res.warnings.append(f"{len(st['files'])} previously counted files are re-read; "
                                        f"files that no longer exist drop out of the totals.")
                st["files"], st["failed"] = {}, {}
            st["fingerprint"] = fp

            # excluded directories: warn about missing ones, drop already counted files that are now excluded
            for d in self.cfg.exclude_dirs:
                if not os.path.isdir(d):
                    msg = f"Excluded directory not found (typo?): {d}"
                    log.warning(msg)
                    res.warnings.append(msg)
            gone = [k for k in st["files"] if self._is_excluded(k)]
            for k in gone:
                del st["files"][k]
            st["failed"] = {k: v for k, v in st["failed"].items() if not self._is_excluded(k)}
            if gone:
                res.excluded_removed = len(gone)
                msg = (f"{len(gone)} previously counted log file(s) lie in excluded directories "
                       f"and were removed from the totals.")
                log.warning(msg)
                res.warnings.append(msg)

            todo = self._scan(self._since())
            res.considered = len(todo)
            for i, (mtime, key, size) in enumerate(todo):
                if progress:
                    progress(i, len(todo), key)
                known, bad = st["files"].get(key), st["failed"].get(key)
                if known and known["size"] == size and known["mtime"] == mtime:
                    continue
                if bad and not bad.get("retry") and bad["size"] == size and bad["mtime"] == mtime:
                    continue                              # known-unreadable and unchanged
                try:
                    contrib = integrate_file(key, self.cfg)
                except LogFormatError as e:
                    st["failed"][key] = {"size": size, "mtime": mtime, "error": str(e), "retry": False}
                    log.warning("Skipped %s: %s", key, e)
                    continue
                except OSError as e:
                    st["failed"][key] = {"size": size, "mtime": mtime, "error": str(e), "retry": True}
                    log.warning("Could not read %s: %s", key, e)
                    continue
                st["failed"].pop(key, None)
                if known:
                    res.changed_files += 1
                else:
                    res.new_files += 1
                st["files"][key] = {"size": size, "mtime": mtime,
                                    "contrib": {k: [round(v[0], 6), round(v[1], 6)] for k, v in contrib.items()}}
            st["failed"] = {k: v for k, v in st["failed"].items() if os.path.isfile(k)}
            res.failed = [f"{k}: {v['error']}" for k, v in st["failed"].items()]
            st["totals"] = self._totals(st["files"])
            st["last_update"] = datetime.now().isoformat()
            res.warnings += self.store.save(st)
            log.info("Update: %d candidate files, %d new, %d changed, %d unreadable; totals %s",
                     res.considered, res.new_files, res.changed_files, len(res.failed),
                     {k: round(v["qcm_nm"], 1) for k, v in st["totals"].items()})
            return res

    # ---------- reset
    def lockout_remaining(self) -> float:
        return max(0.0, self._locked_until - time.time())

    def reset(self, password: str) -> str:
        """Verify password, write the reset log of the previous values, zero the totals.
        Returns the path of the reset log file."""
        with self._lock:
            user = getpass.getuser()
            if self.lockout_remaining() > 0:
                raise ResetLocked(self.lockout_remaining())
            if not password_is_set(self.cfg.password_file):
                raise PasswordNotSet("No reset password is set. Run the tool once with --set-password.")
            try:
                ok = verify_password(self.cfg.password_file, password)
            except PasswordError as e:
                raise PasswordNotSet(str(e))
            if not ok:
                self._fail_count += 1
                self._locked_until = time.time() + min(2 ** self._fail_count, 60)
                log.warning("Reset REFUSED: wrong password (user %s, attempt %d)", user, self._fail_count)
                raise WrongPassword("Wrong password.")
            self._fail_count = 0
            now = datetime.now()
            path = self._write_reset_log(now, user)           # raises -> state untouched
            st = self.state
            st["last_reset"] = now.isoformat()
            st["files"], st["failed"], st["totals"] = {}, {}, {}
            st["manual"] = []                                  # saved in the reset log above; ID counter is kept
            warns = self.store.save(st)
            for w in warns:
                log.warning(w)
            log.info("Reset performed by %s, previous values saved to %s", user, path)
            return path

    # ---------- manual entries
    def validate_manual(self, pocket: int, value_nm: float, comment: str) -> str:
        """Check a prospective manual entry; returns the cleaned comment or raises ManualEntryError."""
        if pocket not in {p.number for p in self.cfg.pockets}:
            raise ManualEntryError(f"Pocket {pocket} is not defined in the config.")
        if not isinstance(value_nm, (int, float)) or not math.isfinite(value_nm):
            raise ManualEntryError("The value must be a finite number.")
        if value_nm == 0:
            raise ManualEntryError("The value must not be zero.")
        if abs(value_nm) > MAX_MANUAL_NM:
            raise ManualEntryError(f"Values above {MAX_MANUAL_NM:g} nm (absolute) are rejected.")
        comment = " ".join(str(comment).split())
        if len(comment) < MIN_COMMENT_LEN:
            raise ManualEntryError(f"A comment (at least {MIN_COMMENT_LEN} characters) is required.")
        return comment

    def add_manual(self, pocket: int, value_nm: float, comment: str) -> dict:
        """Record a manually entered thickness [nm] for a pocket. Entries are append-only, flagged
        source='manual', stored apart from everything derived from log files, and never touched by Update."""
        with self._lock:
            comment = self.validate_manual(pocket, value_nm, comment)
            st = self.state
            entry = {"id": st.get("manual_counter", 0) + 1, "time": datetime.now().isoformat(),
                     "user": getpass.getuser(), "pocket": int(pocket), "value_nm": round(float(value_nm), 6),
                     "comment": comment, "source": "manual"}
            st["manual"].append(entry)
            st["manual_counter"] = entry["id"]
            try:
                warns = self.store.save(st)
            except Exception:
                st["manual"].pop()                             # keep memory and disk consistent
                st["manual_counter"] = entry["id"] - 1
                raise
            for w in warns:
                log.warning(w)
            log.info("MANUAL entry #%d by %s: pocket %d %+g nm (%s)", entry["id"], entry["user"],
                     entry["pocket"], entry["value_nm"], comment)
            return dict(entry)

    def _manual_by_pocket(self) -> Dict[int, float]:
        out: Dict[int, float] = {}
        for e in self.state["manual"]:
            out[e["pocket"]] = out.get(e["pocket"], 0.0) + e["value_nm"]
        return out

    def _rows(self) -> List[dict]:
        tot, man = self.state["totals"], self._manual_by_pocket()
        rows = []
        for p in self.cfg.pockets:
            t = tot.get(str(p.number), {})
            q, m = t.get("qcm_nm", 0.0), man.get(p.number, 0.0)
            rows.append({"number": p.number, "name": p.name, "position_mm": p.position_mm,
                         "qcm_nm": q, "substrate_nm": t.get("substrate_nm", 0.0),
                         "manual_nm": m, "total_nm": q + m})
        return rows

    def _orphaned_manual(self) -> dict:
        known = {p.number for p in self.cfg.pockets}
        ids = sorted({e["pocket"] for e in self.state["manual"] if e["pocket"] not in known})
        return {"manual_nm": sum(e["value_nm"] for e in self.state["manual"] if e["pocket"] in ids), "pockets": ids}

    def _history_csv(self) -> str:
        """Path of reset_history.csv. A file with the old (v1.0) layout is renamed, not appended to."""
        hist = os.path.join(self.cfg.tool_log_dir, "reset_history.csv")
        if os.path.isfile(hist):
            with open(hist, "r", newline="", encoding="utf-8") as f:
                first = f.readline().strip()
            if first != ",".join(HISTORY_HEADER):
                n, target = 1, os.path.join(self.cfg.tool_log_dir, "reset_history_v1.csv")
                while os.path.exists(target):
                    n += 1
                    target = os.path.join(self.cfg.tool_log_dir, f"reset_history_v1_{n}.csv")
                os.replace(hist, target)
                log.info("Old-format reset history renamed to %s", target)
        return hist

    def _write_reset_log(self, now: datetime, user: str) -> str:
        os.makedirs(self.cfg.tool_log_dir, exist_ok=True)
        st = self.state
        rows = self._rows()
        un = st["totals"].get(UNASSIGNED, {})
        orphan = self._orphaned_manual()
        manual = [dict(e) for e in st["manual"]]
        data = {"tool_version": __version__, "reset_time": now.strftime(TIME_FMT), "user": user,
                "previous_reset": _fmt_time(st["last_reset"]), "last_update": _fmt_time(st["last_update"]),
                "files_counted": len(st["files"]),
                "sources": {"qcm_nm": "log files", "substrate_nm": "log files", "manual_nm": "manual entries"},
                "pockets": rows,
                "unassigned": {"qcm_nm": un.get("qcm_nm", 0.0), "substrate_nm": un.get("substrate_nm", 0.0)},
                "manual_entries": manual,
                "orphaned_manual_nm": orphan["manual_nm"]}
        path = os.path.join(self.cfg.tool_log_dir, f"reset_{now.strftime('%Y%m%d_%H%M%S')}.json")
        with open(path, "x", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        hist = self._history_csv()
        new = not os.path.isfile(hist)
        names = {p.number: p.name for p in self.cfg.pockets}
        pos = {p.number: p.position_mm for p in self.cfg.pockets}
        with open(hist, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(HISTORY_HEADER)
            base = [data["reset_time"], data["previous_reset"]]
            for r in rows:                                     # values derived from log files
                w.writerow(base + ["logs", r["number"], r["name"], r["position_mm"],
                                   f"{r['qcm_nm']:.3f}", f"{r['substrate_nm']:.3f}", "", "", "", ""])
            w.writerow(base + ["logs", "-", "unassigned", "", f"{un.get('qcm_nm', 0.0):.3f}",
                               f"{un.get('substrate_nm', 0.0):.3f}", "", "", "", ""])
            for e in manual:                                   # manually entered values, one row each
                w.writerow(base + ["manual", e["pocket"], names.get(e["pocket"], "(not in config)"),
                                   pos.get(e["pocket"], ""), "", "", f"{e['value_nm']:.3f}",
                                   _fmt_time(e["time"]), e["user"], e["comment"]])
        return path

    # ---------- status for the GUI / CLI
    def snapshot(self) -> dict:
        st = self.state
        un = st["totals"].get(UNASSIGNED, {})
        rows = self._rows()
        orphan = self._orphaned_manual()
        man_total = sum(e["value_nm"] for e in st["manual"])
        qcm_total = sum(r["qcm_nm"] for r in rows) + un.get("qcm_nm", 0.0)
        sub_total = sum(r["substrate_nm"] for r in rows) + un.get("substrate_nm", 0.0)
        return {"rows": rows,
                "unassigned": {"qcm_nm": un.get("qcm_nm", 0.0), "substrate_nm": un.get("substrate_nm", 0.0)},
                "orphaned": orphan,
                "total": {"qcm_nm": qcm_total, "substrate_nm": sub_total, "manual_nm": man_total,
                          "total_nm": qcm_total + man_total},
                "manual_entries": [dict(e, time=_fmt_time(e["time"])) for e in st["manual"]],
                "last_update": _fmt_time(st["last_update"]), "last_reset": _fmt_time(st["last_reset"]),
                "files_counted": len(st["files"]), "files_failed": len(st["failed"]),
                "config_changed": st["fingerprint"] is not None and st["fingerprint"] != self.cfg.fingerprint()}
