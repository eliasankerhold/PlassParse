"""Logic test of the GUI with a stubbed tkinter (no display needed). It checks the manual-entry flow
(validation, confirmations, extra warning for negative values) and the table content - not the look."""
import importlib
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
from test_tracker import CONFIG, make_run                # noqa: E402  (synthetic log writer)
from tracker.config import load_config                    # noqa: E402
from tracker.core import Tracker                          # noqa: E402


class _Var:
    made = []

    def __init__(self):
        self.v = ""
        _Var.made.append(self)

    def set(self, x):
        self.v = x

    def get(self):
        return self.v


class TestGuiFlow(unittest.TestCase):
    def setUp(self):
        self._saved = {k: sys.modules.get(k) for k in ("tkinter", "tkinter.ttk", "tkinter.messagebox",
                                                       "tkinter.simpledialog", "tracker.gui")}
        self.tk, self.ttk, self.mb, self.sd = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        self.tk.ttk, self.tk.messagebox, self.tk.simpledialog = self.ttk, self.mb, self.sd
        self.tk.StringVar = _Var
        sys.modules.update({"tkinter": self.tk, "tkinter.ttk": self.ttk, "tkinter.messagebox": self.mb,
                            "tkinter.simpledialog": self.sd})
        sys.modules.pop("tracker.gui", None)
        self.gui = importlib.import_module("tracker.gui")

        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "logs"))
        open(os.path.join(self.d, "config.toml"), "w").write(CONFIG)
        make_run(os.path.join(self.d, "logs", "a.log"))
        self.tr = Tracker(load_config(os.path.join(self.d, "config.toml")))
        self.tr.update()
        self.app = self.gui.App(MagicMock(), self.tr)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        shutil.rmtree(self.d, ignore_errors=True)

    def rows(self):
        return [c.kwargs for c in self.app.tree.insert.call_args_list]

    def test_table_has_separate_log_and_manual_columns(self):
        self.app.tree.insert.reset_mock()
        self.app.refresh()
        first = self.rows()[0]["values"]
        self.assertEqual(first[3:], (self.gui._n(60.0), self.gui._n(19.95), "0.0", self.gui._n(60.0)))   # logs QCM, logs substrate, manual, total
        self.assertEqual(self.rows()[-1]["values"][1], "Total")

    def test_positive_entry_needs_one_confirmation_and_is_saved(self):
        self.mb.askyesno.return_value = True
        self.assertTrue(self.app.submit_manual(1, "12,5", "profilometer"))
        self.assertEqual(self.mb.askyesno.call_count, 1)
        self.assertEqual(self.tr.snapshot()["manual_entries"][0]["value_nm"], 12.5)
        self.assertIn("MANUAL", self.app.v_status.get())
        self.assertTrue(any(r.get("tags") == ("manual",) for r in self.rows()))     # row is highlighted

    def test_negative_entry_gets_extra_warning_dialog(self):
        self.mb.askyesno.return_value = True
        self.assertTrue(self.app.submit_manual(1, "-4", "correction"))
        self.assertEqual(self.mb.askyesno.call_count, 2)
        warn = self.mb.askyesno.call_args_list[1]
        self.assertIn("NEGATIVE", warn.args[1])
        self.assertEqual(warn.kwargs.get("icon"), "warning")
        self.assertEqual(self.tr.snapshot()["manual_entries"][0]["value_nm"], -4.0)

    def test_negative_entry_not_saved_if_extra_warning_declined(self):
        self.mb.askyesno.side_effect = [True, False]
        self.assertFalse(self.app.submit_manual(1, "-4", "correction"))
        self.assertEqual(self.tr.snapshot()["manual_entries"], [])

    def test_declined_confirmation_saves_nothing(self):
        self.mb.askyesno.return_value = False
        self.assertFalse(self.app.submit_manual(1, "5", "nothing"))
        self.assertEqual(self.tr.snapshot()["manual_entries"], [])

    def test_invalid_input_is_rejected_before_any_confirmation(self):
        for text, comment in (("abc", "text here"), ("1000.5", "too large"), ("0", "zero"), ("5", "")):
            self.mb.showerror.reset_mock()
            self.assertFalse(self.app.submit_manual(1, text, comment), msg=text)
            self.mb.showerror.assert_called_once()
        self.mb.askyesno.assert_not_called()
        self.assertEqual(self.tr.snapshot()["manual_entries"], [])

    def _run_dialog(self, pocket_index, value, comment, press="Continue..."):
        """Drive ask_manual_input: fill the fields, then 'click' the named button while the dialog is open."""
        _Var.made.clear()
        root = MagicMock()
        combo = self.ttk.Combobox.return_value
        combo.current.return_value = pocket_index
        self.ttk.Button.reset_mock()

        def click(_top):
            buttons = {c.kwargs["text"]: c.kwargs["command"] for c in self.ttk.Button.call_args_list}
            pocket_var, value_var, comment_var = _Var.made[-3:]
            value_var.set(value)
            comment_var.set(comment)
            buttons[press]()
        root.wait_window.side_effect = click
        return self.gui.ask_manual_input(root, [(1, "1 - Ti"), (2, "2 - Al")])

    def test_dialog_returns_selection_and_texts(self):
        self.assertEqual(self._run_dialog(1, "12,5", "a comment"), (2, "12,5", "a comment"))

    def test_dialog_requires_a_pocket_and_cancel_returns_none(self):
        self.assertIsNone(self._run_dialog(-1, "5", "a comment"))            # nothing selected -> error, no result
        self.mb.showerror.assert_called()
        self.assertIsNone(self._run_dialog(0, "5", "a comment", press="Cancel"))

    def test_entries_window_builds(self):
        self.mb.askyesno.return_value = True
        self.app.submit_manual(1, "3", "one entry")
        self.app.show_manual_entries()                       # must not raise


if __name__ == "__main__":
    unittest.main(verbosity=2)
