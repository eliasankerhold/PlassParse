# PLASSYS Thickness Tracker

Adds up the material evaporated from each crucible pocket (QCM rate integrated over time) over all
PLASSYS `.log` files since the last *Reset*. Thickness values entered by hand are kept separate and
flagged as manual.

## Set-up

1. Build the exe on a Windows PC: `build_exe.bat` (Python 3.11+). Result: `dist\PlassysThicknessTracker.exe`.
   (Without building: `python run_tracker.py` works the same.)
2. Edit `config.toml` next to the exe (see comments inside): log directory (searched recursively),
   backup directory, tool-log directory, pockets (number, name, position in mm), and optionally
   directories that are excluded from the scan (`exclude_dirs`).
3. Set the reset password once: `PlassysThicknessTracker.exe --set-password`
   (opens password dialogs; from a console it asks on the command line). Changing it later requires the old one.
   If it is forgotten: contact developer.
4. Start the exe.

## Use

* **Update** - reads all log files in the log directory that were saved after the last Reset, adds them
  up per pocket, refreshes the state file and the backup copy. Safe to press any time: a log file that
  is still growing is re-read and *replaces* its earlier contribution (never double counted).
* **Reset** - asks for the password; saves the current values (log-file values *and* manual entries) to
  `reset_YYYYMMDD_HHMMSS.json` (+ rows in `reset_history.csv`) in the tool-log directory, then zeroes all values.
* **Add manual value...** - enter a thickness [nm] for a pocket by hand (e.g. a profilometer result), with a
  required comment. No password is needed, but a confirmation dialog is shown. Negative values (to correct an
  earlier entry) get an additional warning dialog; values above 1000 nm (absolute) are rejected.
* **Manual entries...** - read-only list of all manual entries since the last Reset (time, user, pocket,
  value, comment, source = MANUAL).
* Table columns: *Logs: QCM* = everything the QCM saw from that pocket; *Logs: on substrate* = only while the
  substrate shutter was open (use the `tooling` factor in config to convert QCM -> substrate thickness);
  *Manual entries* = values entered by hand; *Total incl. manual* = *Logs: QCM* + *Manual entries*.
  Rows containing manual values are shown in blue. "unassigned position" collects material evaporated while the
  crucible was not at any configured pocket.

## Behaviour worth knowing

* A log file counts completely if its file-modification time is after the last Reset. A run that was
  already going when Reset was pressed is therefore counted in full once it is saved afterwards.
* Time axis of a log = sample interval from the file header (about 1.006 s); thickness is accurate to ~1 %
  if that interval is right. `sample_interval_s` in the config overrides it.
* Changing pocket positions / thresholds in the config makes the next Update re-read all files since the
  last Reset. Wrong password attempts are delayed (2, 4, 8 ... s) and logged in `tracker.log`.
* **Excluded directories** (`exclude_dirs` in `[paths]`): these folders, including their sub-folders, are not
  scanned. Relative entries are relative to `logfiles_dir`; absolute paths also work. The tool's own backup,
  log and state folders are skipped automatically if they lie inside `logfiles_dir`. If a folder is excluded
  later, log files already counted from it are removed from the totals at the next Update (a warning is shown).
  A listed folder that does not exist only produces a warning.
* **Manual entries** are stored separately from everything derived from log files: Update, config changes
  and recalculations never touch them, and they are never added to the *Logs* columns. They cannot be edited
  or deleted; a mistake is corrected with an opposite (negative) entry plus comment. Each entry records time,
  Windows user, pocket, value and comment, and is written to `tracker.log`. Entries for a pocket that was later
  removed from the config are shown in an extra row, never dropped. Reset clears the manual entries after
  saving them in the reset log (entry IDs stay unique across resets).
* Unreadable files (not PLASSYS logs, missing channels) are skipped, listed in `tracker.log`, and
  shown as a count in the window.
* No Reset password set -> Reset is refused (run `--set-password`).
* A state file written by version 1.0 is upgraded automatically on first start. A state file written by
  1.1 cannot be opened by 1.0 any more.

## Files written

| where | file |
|---|---|
| state_dir | `thickness_state.json` (working state) |
| backup_dir | `thickness_state_backup.json` (copy of the latest values, refreshed on every Update/Reset/manual entry; used automatically if the state file is damaged) |
| tool_log_dir | `tracker.log`, `reset_<timestamp>.json`, `reset_history.csv` |

`reset_history.csv` has one row per pocket with `source` = `logs` and one row per manual entry with
`source` = `manual` (columns `manual_nm`, `entry_time`, `user`, `comment`). A `reset_history.csv` from version 1.0
(different columns) is renamed to `reset_history_v1.csv` at the first Reset and a new file is started.

## Command line (no window)

`--update` runs one update and prints the table, `--status` only prints it. `--config PATH` selects another config.
Tests: `python -m unittest discover -s tests`
