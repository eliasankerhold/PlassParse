"""Tkinter user interface: Update / Reset buttons, per-pocket table, last update / reset times."""
import queue
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from . import __version__
from .core import (MAX_MANUAL_NM, ManualEntryError, ResetError, ResetLocked, Tracker, WrongPassword,
                   parse_value_nm)


def _n(v: float) -> str:
    return f"{v:,.1f}"


def _sn(v: float) -> str:
    """Signed number for manual values (they can be negative corrections)."""
    return "0.0" if v == 0 else f"{v:+,.1f}"


MANUAL_COLOR = "#0b4ea2"


class App:
    def __init__(self, root: tk.Tk, tracker: Tracker):
        self.root, self.tracker = root, tracker
        self.q: "queue.Queue" = queue.Queue()
        root.title(f"PLASSYS Thickness Tracker {__version__}")
        root.minsize(1000, 460)
        frm = ttk.Frame(root, padding=12)
        frm.pack(fill="both", expand=True)

        cols = ("pocket", "name", "pos", "qcm", "sub", "man", "tot")
        self.tree = ttk.Treeview(frm, columns=cols, show="headings", height=10)
        heads = {"pocket": ("Pocket", 55), "name": ("Name", 170), "pos": ("Position [mm]", 95),
                 "qcm": ("Logs: QCM [nm]", 120), "sub": ("Logs: on substrate [nm]", 160),
                 "man": ("Manual entries [nm]", 140), "tot": ("Total incl. manual [nm]", 155)}
        for c in cols:
            self.tree.heading(c, text=heads[c][0])
            self.tree.column(c, width=heads[c][1], anchor="w" if c == "name" else "e")
        self.tree.tag_configure("total", font=("TkDefaultFont", 9, "bold"))
        self.tree.tag_configure("unassigned", foreground="#777777")
        self.tree.tag_configure("manual", foreground=MANUAL_COLOR)
        self.tree.pack(fill="both", expand=True)
        ttk.Label(frm, text="Columns 'Logs' come from the log files only. Blue rows contain manually entered "
                            "values (column 'Manual entries').", foreground=MANUAL_COLOR).pack(fill="x", pady=(4, 0))

        info = ttk.Frame(frm)
        info.pack(fill="x", pady=(10, 0))
        self.v_update, self.v_reset, self.v_files, self.v_status, self.v_manual = (tk.StringVar() for _ in range(5))
        for r, (lbl, var) in enumerate((("Last update:", self.v_update), ("Last reset:", self.v_reset),
                                        ("Log files counted:", self.v_files),
                                        ("Manual entries since reset:", self.v_manual))):
            ttk.Label(info, text=lbl).grid(row=r, column=0, sticky="w", padx=(0, 8))
            ttk.Label(info, textvariable=var).grid(row=r, column=1, sticky="w")

        btns = ttk.Frame(frm)
        btns.pack(fill="x", pady=10)
        self.b_update = ttk.Button(btns, text="Update", command=self.on_update, width=14)
        self.b_reset = ttk.Button(btns, text="Reset", command=self.on_reset, width=14)
        self.b_manual = ttk.Button(btns, text="Add manual value...", command=self.on_add_manual, width=20)
        self.b_entries = ttk.Button(btns, text="Manual entries...", command=self.show_manual_entries, width=18)
        self.b_update.pack(side="left")
        self.b_reset.pack(side="left", padx=8)
        self.b_manual.pack(side="left", padx=(24, 8))
        self.b_entries.pack(side="left")
        ttk.Label(frm, textvariable=self.v_status, foreground="#444444", wraplength=940).pack(fill="x")

        for w in tracker.startup_warnings:
            messagebox.showwarning("Thickness Tracker", w)
        self.refresh()

    # ----- display
    def refresh(self):
        s = self.tracker.snapshot()
        self.tree.delete(*self.tree.get_children())
        for r in s["rows"]:
            self.tree.insert("", "end", values=(r["number"], r["name"], f"{r['position_mm']:.1f}", _n(r["qcm_nm"]),
                                                _n(r["substrate_nm"]), _sn(r["manual_nm"]), _n(r["total_nm"])),
                             tags=("manual",) if r["manual_nm"] else ())
        u = s["unassigned"]
        self.tree.insert("", "end", values=("", "unassigned position", "", _n(u["qcm_nm"]), _n(u["substrate_nm"]),
                                            "", _n(u["qcm_nm"])), tags=("unassigned",))
        o = s["orphaned"]
        if o["manual_nm"]:
            self.tree.insert("", "end", values=("", f"manual: pocket {','.join(map(str, o['pockets']))} not in config",
                                                "", "", "", _sn(o["manual_nm"]), _n(o["manual_nm"])),
                             tags=("manual",))
        t = s["total"]
        self.tree.insert("", "end", values=("", "Total", "", _n(t["qcm_nm"]), _n(t["substrate_nm"]),
                                            _sn(t["manual_nm"]), _n(t["total_nm"])), tags=("total",))
        self.v_update.set(s["last_update"])
        self.v_reset.set(s["last_reset"])
        bad = f" ({s['files_failed']} unreadable, see log)" if s["files_failed"] else ""
        self.v_files.set(f"{s['files_counted']}{bad}")
        self.v_manual.set(str(len(s["manual_entries"])))
        if s["config_changed"]:
            self.v_status.set("Configuration changed since the last update - press Update to recalculate.")

    def _busy(self, busy: bool):
        st = "disabled" if busy else "normal"
        for b in (self.b_update, self.b_reset, self.b_manual, self.b_entries):
            b.config(state=st)

    # ----- update (worker thread keeps the window responsive)
    def on_update(self):
        self._busy(True)
        self.v_status.set("Reading log files ...")
        threading.Thread(target=self._work_update, daemon=True).start()
        self.root.after(100, self._poll)

    def _work_update(self):
        try:
            self.q.put(("ok", self.tracker.update()))
        except Exception as e:  # shown to the user, details in tracker.log
            self.q.put(("err", e))

    def _poll(self):
        try:
            kind, payload = self.q.get_nowait()
        except queue.Empty:
            self.root.after(100, self._poll)
            return
        self._busy(False)
        if kind == "err":
            self.v_status.set(f"Update failed: {payload}")
            messagebox.showerror("Update failed", str(payload))
            return
        r = payload
        msg = f"Update finished: {r.new_files} new, {r.changed_files} changed log file(s) processed."
        if r.failed:
            msg += f" {len(r.failed)} file(s) unreadable."
        if r.warnings:
            msg += " " + " ".join(r.warnings)
        self.v_status.set(msg)
        self.refresh()

    # ----- manual values
    def on_add_manual(self):
        pockets = [(p.number, f"{p.number} - {p.name} ({p.position_mm:.1f} mm)") for p in self.tracker.cfg.pockets]
        res = ask_manual_input(self.root, pockets)
        if res is not None:
            self.submit_manual(*res)

    def submit_manual(self, pocket, value_text, comment) -> bool:
        """Validate, ask for confirmation (extra warning for negative values) and store a manual entry."""
        try:
            value = parse_value_nm(value_text)
            comment = self.tracker.validate_manual(pocket, value, comment)
        except ManualEntryError as e:
            messagebox.showerror("Manual value", str(e), parent=self.root)
            return False
        name = next(p.name for p in self.tracker.cfg.pockets if p.number == pocket)
        if not messagebox.askyesno(
                "Confirm manual entry",
                f"Add {value:+g} nm to pocket {pocket} ({name})?\n\nComment: {comment}\n\n"
                "The value is stored as a MANUAL entry, separate from the log-file values. It cannot be edited "
                "or deleted afterwards (a mistake is corrected with an opposite entry).", parent=self.root):
            return False
        if value < 0 and not messagebox.askyesno(
                "Negative value - please confirm",
                f"WARNING: you are entering a NEGATIVE value.\n\nThis reduces the total of pocket {pocket} ({name}) "
                f"by {abs(value):g} nm.\n\nIs this really intended?", icon="warning", default="no",
                parent=self.root):
            return False
        try:
            entry = self.tracker.add_manual(pocket, value, comment)
        except ManualEntryError as e:
            messagebox.showerror("Manual value", str(e), parent=self.root)
            return False
        except Exception as e:
            messagebox.showerror("Manual value", f"Nothing was saved: {e}", parent=self.root)
            return False
        self.refresh()
        self.v_status.set(f"Manual entry #{entry['id']} saved: {entry['value_nm']:+g} nm for pocket {pocket} (flagged MANUAL).")
        return True

    def show_manual_entries(self):
        s = self.tracker.snapshot()
        names = {r["number"]: r["name"] for r in s["rows"]}
        win = tk.Toplevel(self.root)
        win.title("Manual entries since last reset (read-only)")
        win.minsize(820, 280)
        cols = ("id", "time", "user", "pocket", "value", "comment", "source")
        tree = ttk.Treeview(win, columns=cols, show="headings")
        for c, (h, w, a) in {"id": ("ID", 45, "e"), "time": ("Entered", 140, "w"), "user": ("User", 90, "w"),
                             "pocket": ("Pocket", 140, "w"), "value": ("Value [nm]", 90, "e"),
                             "comment": ("Comment", 260, "w"), "source": ("Source", 80, "w")}.items():
            tree.heading(c, text=h)
            tree.column(c, width=w, anchor=a)
        for e in s["manual_entries"]:
            tree.insert("", "end", values=(e["id"], e["time"], e["user"],
                                           f"{e['pocket']} ({names.get(e['pocket'], 'not in config')})",
                                           f"{e['value_nm']:+g}", e["comment"], "MANUAL"))
        tree.pack(fill="both", expand=True, padx=8, pady=8)
        ttk.Label(win, text="Entries cannot be edited. Correct a mistake with an opposite entry and a comment. "
                            "Entries are cleared at Reset (and saved in the reset log).").pack(padx=8, pady=(0, 8))

    # ----- reset
    def on_reset(self):
        pw = simpledialog.askstring("Reset", "Enter the password to reset ALL thickness values (log-file values\n"
                                             "and manual entries) to zero. The current values will be saved to a log file.",
                                    show="*", parent=self.root)
        if pw is None:
            return
        try:
            path = self.tracker.reset(pw)
        except WrongPassword:
            messagebox.showerror("Reset", "Wrong password. Nothing was changed.")
            return
        except ResetError as e:
            messagebox.showerror("Reset", str(e))
            return
        except Exception as e:
            messagebox.showerror("Reset failed", f"Nothing was reset: {e}")
            return
        self.refresh()
        self.v_status.set(f"Reset done. Previous values saved to {path}")


def run_gui(tracker: Tracker):
    root = tk.Tk()
    App(root, tracker)
    root.mainloop()


def show_error(title: str, msg: str):
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror(title, msg)
    root.destroy()


def ask_new_password(has_old: bool):
    """Dialog sequence for --set-password in the windowed exe. Returns (old, new) or None if cancelled."""
    root = tk.Tk()
    root.withdraw()
    try:
        old = None
        if has_old:
            old = simpledialog.askstring("Set password", "Current password:", show="*", parent=root)
            if old is None:
                return None
        new = simpledialog.askstring("Set password", "New password (min. 6 characters):", show="*", parent=root)
        if new is None:
            return None
        again = simpledialog.askstring("Set password", "Repeat new password:", show="*", parent=root)
        if again != new:
            messagebox.showerror("Set password", "The two entries differ. Password not changed.")
            return None
        return old, new
    finally:
        root.destroy()


def ask_manual_input(root, pockets):
    """Modal dialog. `pockets` = [(number, label)]. Returns (pocket_number, value_text, comment) or None."""
    top = tk.Toplevel(root)
    top.title("Add manual thickness value")
    top.transient(root)
    top.resizable(False, False)
    frm = ttk.Frame(top, padding=12)
    frm.pack()
    result = {}
    pocket_var, value_var, comment_var = tk.StringVar(), tk.StringVar(), tk.StringVar()
    ttk.Label(frm, text="Pocket:").grid(row=0, column=0, sticky="w", pady=3)
    combo = ttk.Combobox(frm, textvariable=pocket_var, values=[lbl for _n, lbl in pockets], state="readonly", width=40)
    combo.grid(row=0, column=1, sticky="w", pady=3)
    ttk.Label(frm, text="Thickness [nm]:").grid(row=1, column=0, sticky="w", pady=3)
    ttk.Entry(frm, textvariable=value_var, width=16).grid(row=1, column=1, sticky="w", pady=3)
    ttk.Label(frm, text=f"Evaporated thickness, comparable to the QCM column. Max. {MAX_MANUAL_NM:g} nm; a negative value "
                        "corrects an earlier entry.", foreground="#555555", wraplength=380).grid(row=2, column=0, columnspan=2, sticky="w")
    ttk.Label(frm, text="Comment (required):").grid(row=3, column=0, sticky="w", pady=(8, 3))
    ttk.Entry(frm, textvariable=comment_var, width=46).grid(row=3, column=1, sticky="w", pady=(8, 3))

    def ok():
        idx = combo.current()
        if idx < 0:
            messagebox.showerror("Manual value", "Please select a pocket.", parent=top)
            return
        result["v"] = (pockets[idx][0], value_var.get(), comment_var.get())
        top.destroy()

    row = ttk.Frame(frm)
    row.grid(row=4, column=0, columnspan=2, sticky="e", pady=(12, 0))
    ttk.Button(row, text="Continue...", command=ok).pack(side="left", padx=4)
    ttk.Button(row, text="Cancel", command=top.destroy).pack(side="left")
    top.grab_set()
    root.wait_window(top)
    return result.get("v")
