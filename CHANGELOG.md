# Changelog

## [1.1.0] 2026-12-17

### Added

- `exclude_dirs` in `[paths]`: directories (including sub-directories) that are not scanned for log files.
  Relative paths are relative to `logfiles_dir`. Counted files from a directory that is excluded later are removed from the totals at the next Update.
- Manual thickness entries ("Add manual value..." / "Manual entries..."): stored separately from log-file values, flagged as manual, with time, user and a required comment. No password; confirmation dialog, extra warning for negative values, values above 1000 nm are rejected.
- Table columns "Manual entries" and "Total incl. manual" next to the log-file columns.
- Manual entries are written to the reset log (`reset_*.json`) and to `reset_history.csv` (new `source` column) and cleared at Reset.

### Changed

- State file schema 2 (adds manual entries); version 1.0 state files are upgraded automatically.
- `reset_history.csv` has a new column layout. An existing v1.0 file is renamed to `reset_history_v1.csv` at the first Reset.
- README: fixed escaped characters in code spans.

### Fixed

- The tool's own `tracker.log` was scanned as a log file (and reported as unreadable at every Update) when the tool-log directory lies inside the log directory, as in the example config. The tool's own backup, log and state directories are now skipped automatically.

## [1.0.0] 2026-12-16

### Added

- Initial commit.
