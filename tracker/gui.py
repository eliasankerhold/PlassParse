"""Tkinter user interface: Update / Reset buttons, per-pocket table, last update / reset times."""
import queue
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from . import __version__
from .core import ResetError, ResetLocked, Tracker, WrongPassword


def _n(v: float) -> str:
    return f"{v:,.1f}"


class App:
    def __init__(self, root: tk.Tk, tracker: Tracker):
        self.root, self.tracker = root, tracker
        self.q: "queue.Queue" = queue.Queue()
        root.title(f"PLASSYS Thickness Tracker {__version__}")
        root.minsize(720, 380)
        frm = ttk.Frame(root, padding=12)
        frm.pack(fill="both", expand=True)

        cols = ("pocket", "name", "pos", "qcm", "sub")
        self.tree = ttk.Treeview(frm, columns=cols, show="headings", height=8)
        heads = {"pocket": ("Pocket", 60), "name": ("Name", 180), "pos": ("Position [mm]", 110),
                 "qcm": ("Evaporated, QCM [nm]", 160), "sub": ("On substrate (shutter open) [nm]", 210)}
        for c in cols:
            self.tree.heading(c, text=heads[c][0])
            self.tree.column(c, width=heads[c][1], anchor="w" if c == "name" else "e")
        self.tree.tag_configure("total", font=("TkDefaultFont", 9, "bold"))
        self.tree.tag_configure("unassigned", foreground="#777777")
        self.tree.pack(fill="both", expand=True)

        info = ttk.Frame(frm)
        info.pack(fill="x", pady=(10, 0))
        self.v_update, self.v_reset, self.v_files, self.v_status = (tk.StringVar() for _ in range(4))
        for r, (lbl, var) in enumerate((("Last update:", self.v_update), ("Last reset:", self.v_reset),
                                        ("Log files counted:", self.v_files))):
            ttk.Label(info, text=lbl).grid(row=r, column=0, sticky="w", padx=(0, 8))
            ttk.Label(info, textvariable=var).grid(row=r, column=1, sticky="w")

        btns = ttk.Frame(frm)
        btns.pack(fill="x", pady=10)
        self.b_update = ttk.Button(btns, text="Update", command=self.on_update, width=14)
        self.b_reset = ttk.Button(btns, text="Reset", command=self.on_reset, width=14)
        self.b_update.pack(side="left")
        self.b_reset.pack(side="left", padx=8)
        ttk.Label(frm, textvariable=self.v_status, foreground="#444444", wraplength=680).pack(fill="x")

        for w in tracker.startup_warnings:
            messagebox.showwarning("Thickness Tracker", w)
        self.refresh()

    # ----- display
    def refresh(self):
        s = self.tracker.snapshot()
        self.tree.delete(*self.tree.get_children())
        for r in s["rows"]:
            self.tree.insert("", "end", values=(r["number"], r["name"], f"{r['position_mm']:.1f}",
                                                _n(r["qcm_nm"]), _n(r["substrate_nm"])))
        u = s["unassigned"]
        self.tree.insert("", "end", values=("", "unassigned position", "", _n(u["qcm_nm"]), _n(u["substrate_nm"])),
                         tags=("unassigned",))
        t = s["total"]
        self.tree.insert("", "end", values=("", "Total", "", _n(t["qcm_nm"]), _n(t["substrate_nm"])), tags=("total",))
        self.v_update.set(s["last_update"])
        self.v_reset.set(s["last_reset"])
        bad = f" ({s['files_failed']} unreadable, see log)" if s["files_failed"] else ""
        self.v_files.set(f"{s['files_counted']}{bad}")
        if s["config_changed"]:
            self.v_status.set("Configuration changed since the last update - press Update to recalculate.")

    def _busy(self, busy: bool):
        st = "disabled" if busy else "normal"
        self.b_update.config(state=st)
        self.b_reset.config(state=st)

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

    # ----- reset
    def on_reset(self):
        pw = simpledialog.askstring("Reset", "Enter the password to reset ALL thickness values to zero.\n"
                                             "The current values will be saved to a log file.",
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
