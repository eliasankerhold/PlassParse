"""Persistent state (JSON) with atomic writes and an always-current backup copy."""
import json
import os
import shutil
import tempfile
from typing import List, Tuple

SCHEMA = 2        # 2: added "manual" (manually entered thickness values) and "manual_counter"


class StateError(Exception):
    pass


def new_state() -> dict:
    return {"schema": SCHEMA, "last_reset": None, "last_update": None, "fingerprint": None,
            "totals": {}, "files": {}, "failed": {}, "manual": [], "manual_counter": 0}


def _atomic_write(path: str, data: dict) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _read(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        d = json.load(f)
    if not isinstance(d, dict) or "files" not in d:
        raise ValueError("unexpected state content")
    if d.get("schema") == 1:                       # migrate: v1 has no manual entries, nothing else changes
        d.update(schema=SCHEMA, manual=[], manual_counter=0, _migrated_from=1)
    elif d.get("schema") != SCHEMA:
        raise ValueError(f"unsupported state schema {d.get('schema')!r}")
    if not isinstance(d.get("manual"), list):
        raise ValueError("manual entries missing or damaged")
    return d


class StateStore:
    def __init__(self, state_dir: str, backup_dir: str):
        self.path = os.path.join(state_dir, "thickness_state.json")
        self.backup_path = os.path.join(backup_dir, "thickness_state_backup.json")
        self.migrated_from = None                  # set by load() if an older state file was upgraded

    def load(self) -> Tuple[dict, List[str]]:
        state, warnings = self._load()
        self.migrated_from = state.pop("_migrated_from", None)
        return state, warnings

    def _load(self) -> Tuple[dict, List[str]]:
        warnings = []
        if os.path.isfile(self.path):
            try:
                return _read(self.path), warnings
            except (OSError, ValueError) as e:
                warnings.append(f"State file unreadable ({e}); restoring from backup.")
        elif os.path.isfile(self.backup_path):
            warnings.append("State file missing; restoring from backup.")
        else:
            return new_state(), warnings                 # very first start
        try:
            d = _read(self.backup_path)
        except (OSError, ValueError) as e:
            raise StateError(f"State file and backup are both unusable ({e}). "
                             f"Check {self.path} and {self.backup_path}.")
        return d, warnings

    def save(self, state: dict) -> List[str]:
        """Write state, then refresh the backup copy. Returns warnings (backup problems don't abort)."""
        _atomic_write(self.path, state)
        try:
            _atomic_write(self.backup_path, state)
            return []
        except OSError as e:
            return [f"Backup could not be written: {e}"]
