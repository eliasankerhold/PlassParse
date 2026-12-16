# PLASSYS Thickness Tracker

Adds up the material evaporated from each crucible pocket (QCM rate integrated over time) over all
PLASSYS `.log` files since the last *Reset*.

## Set-up

1. Build the exe on a Windows PC: `build\_exe.bat` (Python 3.11+). Result: `dist\\PlassysThicknessTracker.exe`.
(Without building: `python run\_tracker.py` works the same.)
2. Edit `config.toml` next to the exe (see comments inside): log directory (searched recursively),
backup directory, tool-log directory, pockets (number, name, position in mm).
3. Set the reset password once: `PlassysThicknessTracker.exe --set-password`
(opens password dialogs; from a console it asks on the command line). Changing it later requires the old one.
If it is forgotten: contact developer.
4. Start the exe.

## Use

* **Update** - reads all log files in the log directory that were saved after the last Reset, adds them
up per pocket, refreshes the state file and the backup copy. Safe to press any time: a log file that
is still growing is re-read and *replaces* its earlier contribution (never double counted).
* **Reset** - asks for the password; saves the current values to `reset\_YYYYMMDD\_HHMMSS.json` (+ a line
per pocket in `reset\_history.csv`) in the tool-log directory, then zeroes all values.
* Table columns: *QCM* = everything the QCM saw from that pocket; *On substrate* = only while the
substrate shutter was open (use the `tooling` factor in config to convert QCM -> substrate thickness).
"unassigned position" collects material evaporated while the crucible was not at any configured pocket.

## Behaviour worth knowing

* A log file counts completely if its file-modification time is after the last Reset. A run that was
already going when Reset was pressed is therefore counted in full once it is saved afterwards.
* Time axis of a log = sample interval from the file header (about 1.006 s); thickness is accurate to \~1 %
if that interval is right. `sample\_interval\_s` in the config overrides it.
* Changing pocket positions / thresholds in the config makes the next Update re-read all files since the
last Reset. Wrong password attempts are delayed (2, 4, 8 ... s) and logged in `tracker.log`.
* Unreadable files (not PLASSYS logs, missing channels) are skipped, listed in `tracker.log`, and
shown as a count in the window.
* No Reset password set -> Reset is refused (run `--set-password`).

## Files written

|where|file|
|-|-|
|state\_dir|`thickness\_state.json` (working state)|
|backup\_dir|`thickness\_state\_backup.json` (copy of the latest values, refreshed on every Update/Reset; used automatically if the state file is damaged)|
|tool\_log\_dir|`tracker.log`, `reset\_<timestamp>.json`, `reset\_history.csv`|

## Command line (no window)

`--update` runs one update and prints the table, `--status` only prints it. `--config PATH` selects another config.
Tests: `python -m unittest discover -s tests`

