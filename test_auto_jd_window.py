import os
import tempfile
import time
import tkinter as tk
import unittest
from tkinter import ttk
from types import SimpleNamespace
from unittest import mock
import auto_jd


class AutoJdWindowRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for patcher in (
            mock.patch.object(auto_jd, "open_edge", return_value=True),
            mock.patch.object(auto_jd, "targets", return_value=[("job-1", "sid-1")]),
            mock.patch.object(auto_jd, "_desktop_manifest_problem", return_value=None),
            mock.patch.object(auto_jd.messagebox, "showinfo", return_value=None),
            mock.patch.object(auto_jd.messagebox, "showerror", return_value=None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.errors, self.reloads = [], []
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = lambda *exc: self.errors.append(exc)
        self.root_alive = True
        self.addCleanup(self._cleanup_root)
        self.page = self.root
        self.page.path = os.path.join(self.tmp.name, "jobs.db")
        self.page.jobs = {"job-1": {"title": "Role"}}
        self.page.notes = []
        self.page.footer = tk.Label(self.root, text="")
        self.page.reload = lambda *args: self.reloads.append(args)
        self.batch = SimpleNamespace(
            page=self.page, visible=[{"job_id": "job-1", "title": "Role"}]
        )
    def _cleanup_root(self):
        if not self.root_alive:
            return
        state = getattr(self.page, "_auto_jd_progress", None)
        if isinstance(state, dict) and state.get("server") is not None:
            state["server"].stop()
        self.root.destroy()
        self.root_alive = False
    def start(self):
        auto_jd.launch(self.batch, None, [])
        state = getattr(self.page, "_auto_jd_progress", None)
        self.assertIsInstance(state, dict)
        self.assertTrue({"win", "server", "done"} <= set(state))
        self.assertIsInstance(state["server"], auto_jd.Bridge)
        win = state["win"]
        self.assertIsInstance(win, tk.Toplevel)
        self.assertTrue(win.winfo_exists())
        return win, state["server"], state
    def pump(self, predicate, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            if self.errors:
                kind, value, _ = self.errors[0]
                self.fail(f"Tk callback raised {kind.__name__}: {value}")
            if predicate():
                return
            time.sleep(0.01)
        self.fail("Tk event pump timed out")
    def assert_nonmodal(self, win):
        self.assertIsNone(win.grab_current())
        self.assertEqual(win.tk.call("wm", "transient", str(win)), "")
    def windows(self):
        return [
            child for child in self.root.winfo_children()
            if isinstance(child, tk.Toplevel) and child.winfo_exists()
        ]
    def label_texts(self, win):
        texts, pending = [], [win]
        while pending:
            for child in pending.pop().winfo_children():
                pending.append(child)
                if isinstance(child, (tk.Label, ttk.Label)):
                    texts.append(str(child.cget("text")))
        return texts
    def close_via_protocol(self, win):
        handler = win.protocol("WM_DELETE_WINDOW")
        self.assertTrue(handler)
        win.tk.call(handler)
        self.pump(lambda: not win.winfo_exists())
    def test_launch_is_nonmodal_and_repeated_launch_keeps_one_window(self):
        win, server, state = self.start()
        self.assertFalse(state["done"])
        self.assert_nonmodal(win)
        win2, server2, state2 = self.start()
        self.pump(lambda: True)
        self.assertFalse(state2["done"])
        self.assert_nonmodal(win2)
        self.assertEqual(len(self.windows()), 1)
        self.assertIs(state2["win"], self.windows()[0])
        self.assertIs(win2, win)
        self.assertIs(server2, server)
        self.assertIs(state2, state)
        self.assertFalse(server2.closed.is_set())
    def test_x_during_run_requests_server_stop(self):
        win, server, state = self.start()
        self.assertFalse(server.closed.is_set())
        handler = win.protocol("WM_DELETE_WINDOW")
        self.assertTrue(handler)
        win.tk.call(handler)
        self.pump(lambda: server.closed.is_set())
        self.assertTrue(server.closed.is_set())
    def test_main_window_destroy_stops_server(self):
        win, server, state = self.start()
        self.assertFalse(server.closed.is_set())
        self.root.destroy()
        self.root_alive = False
        self.assertTrue(server.closed.is_set())
        self.assertFalse(self.errors)
    def test_connected_deadline_timeout_closes_and_allows_relaunch(self):
        win, server, state = self.start()
        self.assert_nonmodal(win)
        server.client = "chrome-extension://" + "a" * 32
        server.deadline = time.monotonic() - 1
        self.pump(lambda: state["done"] is True)
        self.assertTrue(server.closed.is_set())
        self.assertTrue(server.reason)
        self.assertIn("75", server.reason)
        self.assertIn("75 seconds", server.reason)
        self.assertIn("Job 1/1", server.reason)
        labels = self.label_texts(win)
        self.assertTrue(any("75 seconds" in text and "Job 1/1" in text for text in labels))
        self.assert_nonmodal(win)
        self.close_via_protocol(win)
        win2, server2, state2 = self.start()
        self.assertIsNot(win2, win)
        self.assertIsNot(server2, server)
        self.assertFalse(state2["done"])
        self.assertFalse(server2.closed.is_set())
        self.assert_nonmodal(win2)
        self.assertEqual(len(self.windows()), 1)
    def test_unconnected_deadline_timeout_reports_45_seconds(self):
        win, server, state = self.start()
        self.assert_nonmodal(win)
        self.assertIsNone(server.client)
        server.deadline = time.monotonic() - 1
        self.pump(lambda: state["done"] is True)
        self.assertTrue(server.closed.is_set())
        self.assertTrue(server.reason)
        self.assertIn("45 seconds", server.reason)
        self.assertIn("Job 1/1", server.reason)
        labels = self.label_texts(win)
        self.assertTrue(any("45 seconds" in text and "Job 1/1" in text for text in labels))
        self.assert_nonmodal(win)
        self.close_via_protocol(win)
    def test_reload_exception_shows_failure_and_window_is_closable(self):
        win, server, state = self.start()
        initial_labels = self.label_texts(win)
        self.reloads.clear()
        def fail_reload(*args):
            self.reloads.append(args)
            raise RuntimeError("reload failed")
        self.page.reload = fail_reload
        server.stop()
        self.pump(lambda: state["done"] is True)
        self.assertTrue(self.reloads)
        final_labels = self.label_texts(win)
        self.assertNotEqual(final_labels, initial_labels)
        self.assertTrue(any(text.strip() for text in final_labels))
        self.assertTrue(any("reload failed" in text for text in final_labels))
        self.assert_nonmodal(win)
        self.close_via_protocol(win)
if __name__ == "__main__":
    unittest.main()
