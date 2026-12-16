"""Application logic (no GUI): update, reset, status."""
import csv
import fnmatch
import getpass
import json
import logging
import logging.handlers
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


class ResetError(Exception):
    pass


class PasswordNotSet(ResetError):
    pass


class WrongPassword(ResetError):
    pass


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

    # ---------- helpers
    def _since(self) -> float:
        if self.state["last_reset"]:
            return datetime.fromisoformat(self.state["last_reset"]).timestamp()
        if self.cfg.initial_since:
            return self.cfg.initial_since.timestamp()
        return 0.0

    def _scan(self, since: float):
        found = []
        for root, _dirs, files in os.walk(self.cfg.logfiles_dir):
            for fn in files:
                if fnmatch.fnmatch(fn.lower(), self.cfg.log_pattern.lower()):
                    p = os.path.join(root, fn)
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
            warns = self.store.save(st)
            for w in warns:
                log.warning(w)
            log.info("Reset performed by %s, previous values saved to %s", user, path)
            return path

    def _rows(self) -> List[dict]:
        tot = self.state["totals"]
        rows = []
        for p in self.cfg.pockets:
            t = tot.get(str(p.number), {})
            rows.append({"number": p.number, "name": p.name, "position_mm": p.position_mm,
                         "qcm_nm": t.get("qcm_nm", 0.0), "substrate_nm": t.get("substrate_nm", 0.0)})
        return rows

    def _write_reset_log(self, now: datetime, user: str) -> str:
        os.makedirs(self.cfg.tool_log_dir, exist_ok=True)
        st = self.state
        rows = self._rows()
        un = st["totals"].get(UNASSIGNED, {})
        data = {"tool_version": __version__, "reset_time": now.strftime(TIME_FMT), "user": user,
                "previous_reset": _fmt_time(st["last_reset"]), "last_update": _fmt_time(st["last_update"]),
                "files_counted": len(st["files"]), "pockets": rows,
                "unassigned": {"qcm_nm": un.get("qcm_nm", 0.0), "substrate_nm": un.get("substrate_nm", 0.0)}}
        path = os.path.join(self.cfg.tool_log_dir, f"reset_{now.strftime('%Y%m%d_%H%M%S')}.json")
        with open(path, "x", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        hist = os.path.join(self.cfg.tool_log_dir, "reset_history.csv")
        new = not os.path.isfile(hist)
        with open(hist, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["reset_time", "previous_reset", "pocket", "name", "position_mm", "qcm_nm", "substrate_nm"])
            for r in rows:
                w.writerow([data["reset_time"], data["previous_reset"], r["number"], r["name"],
                            r["position_mm"], f"{r['qcm_nm']:.3f}", f"{r['substrate_nm']:.3f}"])
            w.writerow([data["reset_time"], data["previous_reset"], "-", "unassigned", "",
                        f"{un.get('qcm_nm', 0.0):.3f}", f"{un.get('substrate_nm', 0.0):.3f}"])
        return path

    # ---------- status for the GUI / CLI
    def snapshot(self) -> dict:
        st = self.state
        un = st["totals"].get(UNASSIGNED, {})
        rows = self._rows()
        total_q = sum(r["qcm_nm"] for r in rows) + un.get("qcm_nm", 0.0)
        total_s = sum(r["substrate_nm"] for r in rows) + un.get("substrate_nm", 0.0)
        return {"rows": rows,
                "unassigned": {"qcm_nm": un.get("qcm_nm", 0.0), "substrate_nm": un.get("substrate_nm", 0.0)},
                "total": {"qcm_nm": total_q, "substrate_nm": total_s},
                "last_update": _fmt_time(st["last_update"]), "last_reset": _fmt_time(st["last_reset"]),
                "files_counted": len(st["files"]), "files_failed": len(st["failed"]),
                "config_changed": st["fingerprint"] is not None and st["fingerprint"] != self.cfg.fingerprint()}
