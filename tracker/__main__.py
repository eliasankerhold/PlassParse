import argparse
import getpass
import os
import sys

from .config import ConfigError, load_config
from .core import Tracker, setup_logging
from .security import PasswordError, password_is_set, set_password
from .state import StateError


def _default_config() -> str:
    base = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
            else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "config.toml")


def _print_table(snap):
    print(f"{'#':>3}  {'name':<20} {'pos [mm]':>9} {'logs QCM':>11} {'logs substr.':>13} {'manual':>9} {'total':>11}   [nm]")
    for r in snap["rows"]:
        print(f"{r['number']:>3}  {r['name']:<20} {r['position_mm']:>9.1f} {r['qcm_nm']:>11,.1f} "
              f"{r['substrate_nm']:>13,.1f} {r['manual_nm']:>+9,.1f} {r['total_nm']:>11,.1f}")
    u, t, o = snap["unassigned"], snap["total"], snap["orphaned"]
    print(f"{'':>3}  {'unassigned':<20} {'':>9} {u['qcm_nm']:>11,.1f} {u['substrate_nm']:>13,.1f}")
    if o["manual_nm"]:
        print(f"{'':>3}  {'manual, not in cfg':<20} {'':>9} {'':>11} {'':>13} {o['manual_nm']:>+9,.1f}")
    print(f"{'':>3}  {'TOTAL':<20} {'':>9} {t['qcm_nm']:>11,.1f} {t['substrate_nm']:>13,.1f} "
          f"{t['manual_nm']:>+9,.1f} {t['total_nm']:>11,.1f}")
    print(f"last update: {snap['last_update']}   last reset: {snap['last_reset']}   "
          f"files: {snap['files_counted']}   manual entries: {len(snap['manual_entries'])}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="PLASSYS evaporated-thickness tracker")
    ap.add_argument("--config", default=_default_config(), help="path to config.toml")
    ap.add_argument("--set-password", action="store_true", help="set or change the reset password")
    ap.add_argument("--update", action="store_true", help="no window: run one update and print the table")
    ap.add_argument("--status", action="store_true", help="no window: print the current table")
    a = ap.parse_args(argv)

    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        _fatal("Configuration error", str(e))
        return 2

    if a.set_password:
        return _set_password(cfg)
    try:
        setup_logging(cfg)
        tr = Tracker(cfg)
    except (StateError, OSError) as e:
        _fatal("Startup error", str(e))
        return 2

    if a.update or a.status:
        if a.update:
            r = tr.update()
            print(f"{r.new_files} new, {r.changed_files} changed, {len(r.failed)} unreadable file(s)")
            for line in r.failed + r.warnings:
                print("  ", line)
        _print_table(tr.snapshot())
        return 0

    from .gui import run_gui
    run_gui(tr)
    return 0


def _set_password(cfg) -> int:
    has_old = password_is_set(cfg.password_file)
    try:
        if sys.stdin is not None and sys.stdin.isatty():
            old = getpass.getpass("Current password: ") if has_old else None
            new = getpass.getpass("New password (min. 6 characters): ")
            if getpass.getpass("Repeat new password: ") != new:
                print("The two entries differ. Password not changed.")
                return 1
        else:
            from .gui import ask_new_password
            res = ask_new_password(has_old)
            if res is None:
                return 1
            old, new = res
        set_password(cfg.password_file, new, old)
    except PasswordError as e:
        _fatal("Set password", str(e))
        return 1
    except OSError as e:
        _fatal("Set password", f"Could not write {cfg.password_file}: {e}")
        return 1
    msg = f"Password saved to {cfg.password_file}"
    print(msg) if sys.stdout else None
    return 0


def _fatal(title, msg):
    if sys.stderr:
        print(f"{title}: {msg}", file=sys.stderr)
    try:
        from .gui import show_error
        show_error(title, msg)
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())
