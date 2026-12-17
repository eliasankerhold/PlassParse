"""Configuration file (TOML) loading and validation."""
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib


class ConfigError(Exception):
    pass


@dataclass
class Pocket:
    number: int
    name: str
    position_mm: float
    tooling: float = 1.0          # multiplies QCM thickness (QCM -> substrate geometry), default 1


@dataclass
class Config:
    config_path: str
    logfiles_dir: str
    backup_dir: str
    tool_log_dir: str
    state_dir: str
    password_file: str
    pockets: List[Pocket]
    log_pattern: str = "*.log"
    pocket_tolerance_mm: float = 5.0
    min_rate_nm_s: float = 0.01
    min_hv_kV: float = 1.0
    sample_interval_s: Optional[float] = None
    initial_since: Optional[datetime] = None
    exclude_dirs: List[str] = field(default_factory=list)   # absolute, normalised; see load_config

    def fingerprint(self) -> dict:
        """Everything that influences the integrated numbers. If it changes, files are re-integrated."""
        return {
            "pockets": [[p.number, p.position_mm, p.tooling] for p in self.pockets],
            "tolerance": self.pocket_tolerance_mm,
            "min_rate": self.min_rate_nm_s,
            "min_hv": self.min_hv_kV,
            "interval": self.sample_interval_s,
        }


def _req(tbl, key, where):
    if key not in tbl:
        raise ConfigError(f"Missing '{key}' in [{where}]")
    return tbl[key]


def load_config(path: str) -> Config:
    path = os.path.abspath(path)
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"Config file not found: {path}")
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"Config file is not valid TOML: {e}")
    base = os.path.dirname(path)

    def p(v):  # relative paths are relative to the config file
        v = os.path.expandvars(os.path.expanduser(str(v)))
        return os.path.normpath(v if os.path.isabs(v) else os.path.join(base, v))

    paths = raw.get("paths", {})
    proc = raw.get("processing", {})
    pockets_raw = raw.get("pockets", [])
    if not pockets_raw:
        raise ConfigError("No [[pockets]] defined")
    pockets, seen = [], set()
    for i, t in enumerate(pockets_raw, 1):
        try:
            pk = Pocket(int(_req(t, "number", f"pockets #{i}")), str(_req(t, "name", f"pockets #{i}")),
                        float(_req(t, "position_mm", f"pockets #{i}")), float(t.get("tooling", 1.0)))
        except (TypeError, ValueError) as e:
            raise ConfigError(f"Invalid value in pocket #{i}: {e}")
        if pk.number in seen:
            raise ConfigError(f"Pocket number {pk.number} defined twice")
        seen.add(pk.number)
        pockets.append(pk)
    pockets.sort(key=lambda x: x.number)

    tol = float(proc.get("pocket_tolerance_mm", 5.0))
    ps = sorted(p_.position_mm for p_ in pockets)
    for a, b in zip(ps, ps[1:]):
        if b - a <= tol:
            raise ConfigError(f"Pocket positions {a} and {b} mm are closer than the tolerance ({tol} mm)")

    since = proc.get("initial_since")
    if since is not None:
        try:
            since = datetime.fromisoformat(str(since)) if not isinstance(since, datetime) else since
        except ValueError:
            raise ConfigError("initial_since must look like 2026-09-01 00:00:00")
        since = since.replace(tzinfo=None)

    backup_dir = p(_req(paths, "backup_dir", "paths"))
    logfiles_dir = p(_req(paths, "logfiles_dir", "paths"))

    # Directories excluded from the log scan. Relative paths are relative to logfiles_dir.
    ex_raw = paths.get("exclude_dirs", [])
    if isinstance(ex_raw, str) or not isinstance(ex_raw, list):
        raise ConfigError("exclude_dirs must be a list, e.g. exclude_dirs = [\"old_runs\", \"D:/tests\"]")
    root_n = os.path.normcase(logfiles_dir)
    exclude_dirs = []
    for e in ex_raw:
        v = os.path.expandvars(os.path.expanduser(str(e)))
        full = os.path.normpath(v if os.path.isabs(v) else os.path.join(logfiles_dir, v))
        full_n = os.path.normcase(full)
        if full_n == root_n or root_n.startswith(full_n.rstrip(os.sep) + os.sep):
            raise ConfigError(f"exclude_dirs entry '{e}' is (or contains) the log directory itself")
        if full not in exclude_dirs:
            exclude_dirs.append(full)
    interval = proc.get("sample_interval_s")
    return Config(
        config_path=path,
        logfiles_dir=logfiles_dir,
        backup_dir=backup_dir,
        tool_log_dir=p(_req(paths, "tool_log_dir", "paths")),
        state_dir=p(paths.get("state_dir", os.path.join(base, "state"))),
        password_file=p(paths.get("password_file", os.path.join(base, "reset_password.json"))),
        pockets=pockets,
        log_pattern=str(proc.get("log_pattern", "*.log")),
        pocket_tolerance_mm=tol,
        min_rate_nm_s=float(proc.get("min_rate_nm_s", 0.01)),
        min_hv_kV=float(proc.get("min_hv_kV", 1.0)),
        sample_interval_s=float(interval) if interval is not None else None,
        initial_since=since,
        exclude_dirs=exclude_dirs,
    )
