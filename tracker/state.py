"""Persistent state (JSON) with atomic writes and an always-current backup copy."""
import json
import os
import shutil
import tempfile
from typing import List, Tuple

SCHEMA = 1


class StateError(Exception):
    pass


def new_state() -> dict:
    return {"schema": SCHEMA, "last_reset": None, "last_update": None, "fingerprint": None,
            "totals": {}, "files": {}, "failed": {}}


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
    if not isinstance(d, dict) or d.get("schema") != SCHEMA or "files" not in d:
        raise ValueError("unexpected state content")
    return d


class StateStore:
    def __init__(self, state_dir: str, backup_dir: str):
        self.path = os.path.join(state_dir, "thickness_state.json")
        self.backup_path = os.path.join(backup_dir, "thickness_state_backup.json")

    def load(self) -> Tuple[dict, List[str]]:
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
