"""Focused offline fault-injection tests for batch poll event handling."""
from pathlib import Path
import queue
import sys
import types
import unittest
from unittest import mock


def _install_import_stubs():
    def stub_module(name, **attrs):
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        sys.modules[name] = module
        return module

    try:
        import tkinter  # noqa: F401
    except ImportError:
        tk = stub_module("tkinter", TclError=Exception, Toplevel=object)
        stub_module(
            "tkinter.ttk",
            Frame=object,
            Label=object,
            Button=object,
            Entry=object,
            Combobox=object,
            Notebook=object,
            Treeview=object,
            Scrollbar=object,
        )
        stub_module("tkinter.filedialog")
        stub_module("tkinter.messagebox")
        st = stub_module("tkinter.scrolledtext", ScrolledText=object)
        tk.ttk = sys.modules["tkinter.ttk"]
        tk.filedialog = sys.modules["tkinter.filedialog"]
        tk.messagebox = sys.modules["tkinter.messagebox"]
        tk.scrolledtext = st

    if "core" not in sys.modules:
        try:
            import core  # noqa: F401
        except ImportError:
            class ApiError(Exception):
                pass

            stub_module(
                "core",
                ApiError=ApiError,
                areas={},
                codes={},
                locate=lambda *args, **kwargs: ("Keep", ""),
                check=lambda *args, **kwargs: "",
                api=lambda *args, **kwargs: {},
            )
    if "job_fit" not in sys.modules:
        try:
            import job_fit  # noqa: F401
        except ImportError:
            stub_module("job_fit", resume_text=lambda path: "")
    if "preferences" not in sys.modules:
        try:
            import preferences  # noqa: F401
        except ImportError:
            stub_module(
                "preferences",
                get=lambda *args, **kwargs: "",
                set_value=lambda *args, **kwargs: None,
                initial_dir=lambda *args, **kwargs: "",
            )
    if "resume_draft" not in sys.modules:
        try:
            import resume_draft  # noqa: F401
        except ImportError:
            stub_module(
                "resume_draft",
                _load_rules=lambda path: "",
                deepseek_generate=lambda *args, **kwargs: {},
                MAX_RULES_CHARS=100000,
                MAX_RULES_BYTES=1000000,
            )
    if "application_ui" not in sys.modules:
        try:
            import application_ui  # noqa: F401
        except ImportError:
            stub_module(
                "application_ui",
                ApplicationWindow=object,
                DEFAULT_MODEL="DeepSeek",
                DEFAULT_OUTPUT_DIR=Path("."),
                DEFAULT_RULES=Path("prompts/application.md"),
                MODEL_CHOICES=("DeepSeek", "Codex"),
                OUTPUT_PREF="output",
                RULES_PREF="rules",
                _application_jd=lambda job: str(job.get("jd") or ""),
                _set_text=lambda *args, **kwargs: None,
                contact_status=lambda *args, **kwargs: (0, ""),
                model_cost_text=lambda *args, **kwargs: "",
                verification_items_for=lambda *args, **kwargs: ([], [], [], []),
            )


try:
    import batch_materials
except ImportError:
    sys.modules.pop("batch_materials", None)
    _install_import_stubs()
    import batch_materials


class _FakeWidget:
    def __init__(self):
        self.options = {}
        self.configure_calls = []

    def configure(self, **kwargs):
        self.configure_calls.append(dict(kwargs))
        self.options.update(kwargs)


def _make_window():
    win = object.__new__(batch_materials.BatchWindow)
    win.closed = False
    win.busy = True
    win.started = True
    win.stop_requested = False
    win.fatal_stop = False
    win.fatal_message = ""
    win.last_error = ""
    win.retry_mode = False
    win.exporting = False
    win.success_count = 0
    win.events = queue.Queue()
    win.jids = []
    win._active_jids = []
    win.records = {}
    win._review_windows = {}
    win._page_batch_started = False
    win._poll_event_failures = 0
    win._poll_error_text = ""
    win.page = None
    win.resume = ""
    win.status = _FakeWidget()
    win.success_label = _FakeWidget()
    win.after_calls = []
    win.row_updates = []
    win.busy_widget_calls = []
    win.winfo_exists = lambda: True
    win.after = lambda ms, callback: win.after_calls.append((ms, callback))
    win._update_row = lambda jid: win.row_updates.append(jid)
    win._set_busy_widgets = lambda busy: win.busy_widget_calls.append(busy)
    return win


def _add_record(win, jid="J1", status="Queued", draft=None):
    rec = {
        "jid": jid,
        "job": {"job_id": jid, "title": f"Role {jid}", "company": "Co"},
        "jd_snapshot": "JD",
        "jd_body": "JD",
        "status": status,
        "draft": draft,
        "error": "",
        "needs_verification": False,
        "verification_items": [],
        "export_path": None,
        "export_error": "",
        "skipped_edit_count": 0,
        "skipped_edit_reasons": "",
    }
    win.records[jid] = rec
    win.jids.append(jid)
    win._active_jids = list(win.jids)
    return rec


def _success_payload(path):
    return {
        "verification_items": [],
        "skipped_edit_count": 0,
        "skipped_edit_reasons": "",
        "export_path": str(path),
        "export_error": "",
    }


class BatchPollFaultTests(unittest.TestCase):
    def test_poll_event_failure_logs_safe_warning_and_is_not_success(self):
        win = _make_window()
        rec = _add_record(win)
        secret = ("sk-" + "x" * 25)
        original = win._handle_event

        def flaky_handle(event):
            if event[0] == "success":
                raise RuntimeError(secret)
            return original(event)

        win._handle_event = flaky_handle
        win.events.put(
            (
                "success",
                "J1",
                {"tailored_resume": "kept"},
                _success_payload(Path("out") / "J1"),
            )
        )
        win.events.put(("done",))

        with self.assertLogs(batch_materials.logger, level="WARNING") as logs:
            win._poll()

        output = "\n".join(logs.output)
        self.assertNotIn(secret, output)
        self.assertNotIn("RuntimeError", output)
        self.assertNotIn(secret, win.last_error)
        self.assertNotIn(secret, win.status.options.get("text", ""))
        self.assertIsNotNone(rec["draft"])
        self.assertEqual(rec["status"], "Failed")
        self.assertEqual(win._current_success_count(), 0)
        self.assertEqual(win.success_count, 0)
        self.assertEqual(win._failed_jids(), [])
        self.assertEqual(win.status.options.get("foreground"), "#b00020")
        self.assertIn("Status update errors", win.status.options.get("text", ""))
        self.assertIn("excluded from successes", win.status.options.get("text", ""))
        self.assertFalse(win.busy)
        self.assertFalse(win.after_calls)

    def test_done_failure_recovers_when_force_finish_itself_raises(self):
        win = _make_window()
        _add_record(win)
        secret = "raw-done-secret"
        page_state = []
        win.page = types.SimpleNamespace(
            end_material_batch=lambda: page_state.append("end"),
            set_material_batch_active=lambda active: page_state.append(("set", active)),
        )
        win._page_batch_started = True
        win.retry_mode = True
        original = win._handle_event

        def broken_done(event):
            if event[0] == "done":
                raise RuntimeError(secret)
            return original(event)

        win._handle_event = broken_done
        win._force_finish_done = mock.Mock(side_effect=RuntimeError(secret))
        win.events.put(("done",))

        with self.assertLogs(batch_materials.logger, level="WARNING") as logs:
            win._poll()

        output = "\n".join(logs.output)
        self.assertNotIn(secret, output)
        self.assertNotIn("RuntimeError", output)
        self.assertFalse(win.busy)
        self.assertFalse(win.retry_mode)
        self.assertEqual(page_state, ["end"])
        self.assertEqual(win.busy_widget_calls, [False])
        self.assertTrue(win._force_finish_done.called)
        self.assertEqual(win.status.options.get("foreground"), "#b00020")
        self.assertIn("cleanup failed", win.status.options.get("text", ""))
        self.assertNotIn(secret, win.last_error)
        self.assertFalse(win.after_calls)

    def test_force_finish_done_continues_after_internal_failures(self):
        win = _make_window()
        _add_record(win)
        secret = "internal-force-secret"
        win._page_batch_started = True

        def broken_page(_active):
            raise RuntimeError(secret)

        win._set_page_batch_active = broken_page
        win._refresh_success_label = mock.Mock(side_effect=RuntimeError(secret))
        win._set_busy_widgets = mock.Mock(side_effect=RuntimeError(secret))
        win._refresh_confirm_state = mock.Mock()
        win._refresh_export_all_state = mock.Mock()
        win._refresh_review_state = mock.Mock()
        win._refresh_retry_state = mock.Mock()
        win._refresh_retry_failed_state = mock.Mock()

        with self.assertLogs(batch_materials.logger, level="WARNING") as logs:
            win._force_finish_done()

        self.assertNotIn(secret, "\n".join(logs.output))
        self.assertFalse(win.busy)
        self.assertEqual(win._refresh_confirm_state.call_count, 1)
        self.assertEqual(win._refresh_retry_failed_state.call_count, 1)

    def test_notify_mark_failure_falls_back_and_surfaces_visible_error(self):
        win = _make_window()
        rec = _add_record(win)
        secret = "notify-secret"
        calls = []

        def broken_mark(jid, folder):
            calls.append(("mark", jid))
            raise RuntimeError(secret)

        def broken_refresh():
            calls.append("refresh")
            raise RuntimeError(secret)

        win.page = types.SimpleNamespace(
            mark_material_exported=broken_mark,
            refresh_materials=broken_refresh,
        )
        win.events.put(
            (
                "success",
                "J1",
                {"tailored_resume": "kept"},
                _success_payload(Path("out") / "J1"),
            )
        )
        win.events.put(("done",))

        with self.assertLogs(batch_materials.logger, level="WARNING") as logs:
            win._poll()

        output = "\n".join(logs.output)
        self.assertNotIn(secret, output)
        self.assertNotIn("RuntimeError", output)
        self.assertEqual(calls, [("mark", "J1"), "refresh"])
        self.assertIsNotNone(rec["draft"])
        self.assertIsNotNone(rec["export_path"])
        self.assertEqual(rec["status"], "Succeeded")
        self.assertEqual(win._current_success_count(), 1)
        self.assertEqual(win.success_count, 1)
        self.assertEqual(win._failed_jids(), [])
        self.assertEqual(win._poll_event_failures, 0)
        self.assertEqual(win.status.options.get("foreground"), "#b00020")
        status_text = win.status.options.get("text", "")
        self.assertIn("Generated 1", status_text)
        self.assertIn("failed: 0", status_text)
        self.assertIn("exported: 1", status_text)
        self.assertIn("Document list refresh errors", status_text)
        self.assertIn("Could not refresh documents", status_text)
        self.assertNotIn("Status update errors", status_text)
        self.assertNotIn("excluded from successes", status_text)

    def test_page_batch_failures_are_safe_and_visible_after_done(self):
        win = _make_window()
        _add_record(win)
        secret = "page-secret"
        calls = []

        def broken_begin():
            calls.append("begin")
            raise RuntimeError(secret)

        def broken_end():
            calls.append("end")
            raise RuntimeError(secret)

        def broken_setter(active):
            calls.append(("set", active))
            raise RuntimeError(secret)

        win.page = types.SimpleNamespace(
            begin_material_batch=broken_begin,
            end_material_batch=broken_end,
            set_material_batch_active=broken_setter,
        )

        with self.assertLogs(batch_materials.logger, level="WARNING") as logs:
            self.assertFalse(win._set_page_batch_active(True))
        self.assertNotIn(secret, "\n".join(logs.output))
        self.assertEqual(calls, ["begin", ("set", True)])
        self.assertFalse(win._page_batch_started)

        calls.clear()
        win._page_batch_started = True
        win.events.put(("done",))
        with self.assertLogs(batch_materials.logger, level="WARNING") as logs:
            win._poll()
        output = "\n".join(logs.output)
        self.assertNotIn(secret, output)
        self.assertNotIn("RuntimeError", output)
        self.assertEqual(calls, ["end", ("set", False)])
        self.assertFalse(win._page_batch_started)
        self.assertEqual(win.status.options.get("foreground"), "#b00020")
        self.assertIn("excluded from successes", win.status.options.get("text", ""))

    def test_normal_poll_path_keeps_success_behavior_without_warnings(self):
        win = _make_window()
        rec = _add_record(win)
        notified = []
        win.page = types.SimpleNamespace(
            mark_material_exported=lambda jid, folder: notified.append((jid, folder)),
            refresh_materials=lambda: notified.append("refresh"),
        )
        win.events.put(
            (
                "success",
                "J1",
                {"tailored_resume": ""},
                _success_payload(Path("out") / "J1"),
            )
        )
        win.events.put(("done",))

        with mock.patch.object(batch_materials.logger, "warning") as warning:
            win._poll()

        self.assertFalse(warning.called)
        self.assertEqual(rec["status"], "Succeeded")
        self.assertIsNotNone(rec["draft"])
        self.assertIsNotNone(rec["export_path"])
        self.assertEqual(win.success_count, 1)
        self.assertEqual(win.status.options.get("foreground"), "#007666")
        status_text = win.status.options.get("text", "")
        self.assertIn("Generated 1, failed: 0", status_text)
        self.assertNotIn("Status update errors", status_text)
        self.assertEqual(len(notified), 1)
        self.assertEqual(notified[0][0], "J1")
        self.assertFalse(win.busy)


if __name__ == "__main__":
    unittest.main()
