"""Offline tests for source pump failures and safe receiver diagnostics."""
import importlib.util
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
ORIGIN = "chrome-extension://" + "a" * 32
RAW_SECRET = "sensitive-raw-exception-payload-xyz"


try:
    import search_log  # noqa: F401
except ImportError:
    _search_log = types.ModuleType("search_log")
    _search_log.EVENT_CODES = ()
    _search_log.EVENT_CODE_SET = frozenset()
    _search_log.validate_event = lambda data: data

    class _SearchLogManager:
        def __init__(self, log_dir):
            self.log_dir = log_dir

        def open_session(self):
            raise RuntimeError(RAW_SECRET)

    _search_log.SearchLogManager = _SearchLogManager
    sys.modules["search_log"] = _search_log

import search_receiver as sr


def load_app_module():
    """Import app.py with its unrelated desktop modules stubbed out."""
    stubs = {}

    def module(name, **attrs):
        item = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(item, key, value)
        stubs[name] = item
        return item

    tk = module("tkinter")
    ttk = module("tkinter.ttk")
    messagebox = module("tkinter.messagebox")
    tk.ttk = ttk
    tk.messagebox = messagebox
    module("gmail_sync")
    module("core", check=lambda *a: "", review=lambda *a: "",
           locate=lambda *a: ("Keep", ""), ApiError=Exception)
    module("library_ui", LibraryPage=object, button=lambda *a, **k: None)
    module("pdf_ui", PdfConvertPage=object)
    module("preferences", API_KEY_FILENAME="api_key.dat",
           api_key_path=lambda: "api_key.dat", load_api_key=lambda: "",
           save_api_key=lambda value: True, clear_api_key=lambda: True)
    module("search_import", import_item=lambda db, item: "added")

    spec = importlib.util.spec_from_file_location(
        "app_in_source_faults_test", ROOT / "app.py")
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.modules.pop(spec.name, None)
    return mod


class FakeScheduler:
    def __init__(self):
        self.now = 0
        self.seq = 0
        self.delays = []
        self.events = []
        self.cancelled = set()

    def schedule(self, ms, callback):
        self.seq += 1
        token = self.seq
        self.delays.append(ms)
        self.events.append((self.now + ms, token, callback))
        return token

    def cancel(self, token):
        self.cancelled.add(token)

    def pending(self):
        return [event for event in self.events
                if event[1] not in self.cancelled]

    def advance(self, ms):
        target = self.now + ms
        while True:
            pending = [
                event for event in self.events
                if event[1] not in self.cancelled and event[0] <= target
            ]
            if not pending:
                break
            event = min(pending, key=lambda e: (e[0], e[1]))
            self.events.remove(event)
            self.now = event[0]
            event[2]()
        self.now = target


class FakeReceiver:
    def __init__(self, failures=0):
        self.closed = False
        self.pump_calls = 0
        self.failures_remaining = failures

    def pump(self):
        self.pump_calls += 1
        if self.failures_remaining:
            self.failures_remaining -= 1
            raise RuntimeError(RAW_SECRET)


class BrokenLog:
    def log_end(self):
        raise RuntimeError(RAW_SECRET)

    def log_item(self, **kwargs):
        raise RuntimeError(RAW_SECRET)

    def log_event(self, event):
        raise RuntimeError(RAW_SECRET)


class SourcePumpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = load_app_module()

    def make_runner(self, receiver, timers, footer):
        return self.app.SourcePumpRunner(
            get_receiver=lambda: receiver,
            schedule_ms=timers.schedule,
            cancel=timers.cancel,
            set_footer=footer.append)

    def test_pump_exception_surfaces_safely_backs_off_and_recovers(self):
        receiver = FakeReceiver(failures=2)
        timers = FakeScheduler()
        footer = []
        runner = self.make_runner(receiver, timers, footer)
        with mock.patch.object(self.app.logging, "warning") as warn:
            runner.start()
            self.assertEqual(
                timers.delays, [self.app.SOURCE_PUMP_INTERVAL_MS])
            runner.start()
            self.assertEqual(len(timers.pending()), 1)

            timers.advance(self.app.SOURCE_PUMP_INTERVAL_MS)
            self.assertEqual(receiver.pump_calls, 1)
            self.assertEqual(footer[-1], self.app.SOURCE_PUMP_ERROR_FOOTER)
            first_backoff = timers.delays[-1]
            self.assertGreater(
                first_backoff, self.app.SOURCE_PUMP_INTERVAL_MS)
            self.assertEqual(len(timers.pending()), 1)

            runner.start()
            self.assertEqual(len(timers.pending()), 1)
            self.assertEqual(warn.call_count, 1)

            timers.advance(first_backoff)
            self.assertEqual(receiver.pump_calls, 2)
            self.assertEqual(footer[-1], self.app.SOURCE_PUMP_ERROR_FOOTER)
            second_backoff = timers.delays[-1]
            self.assertGreater(second_backoff, first_backoff)
            self.assertEqual(len(timers.pending()), 1)
            self.assertEqual(warn.call_count, 2)

            timers.advance(second_backoff)
            self.assertEqual(receiver.pump_calls, 3)
            self.assertEqual(
                footer[-1], self.app.SOURCE_PUMP_RECOVERED_FOOTER)
            self.assertEqual(
                timers.delays[-1], self.app.SOURCE_PUMP_INTERVAL_MS)
            self.assertEqual(len(timers.pending()), 1)
            self.assertEqual(warn.call_count, 2)

            timers.advance(self.app.SOURCE_PUMP_INTERVAL_MS)
            self.assertEqual(receiver.pump_calls, 4)
            self.assertEqual(len(timers.pending()), 1)

            for call in warn.call_args_list:
                rendered = repr(call.args) + repr(call.kwargs)
                self.assertIn(self.app.SOURCE_PUMP_FAILURE_LOG, rendered)
                self.assertNotIn(RAW_SECRET, rendered)
            self.assertNotIn(RAW_SECRET, footer[-1])
            runner.stop()
            self.assertEqual(timers.pending(), [])

    def test_persistent_failure_backoff_is_capped_with_one_timer(self):
        receiver = FakeReceiver(failures=100)
        timers = FakeScheduler()
        footer = []
        runner = self.make_runner(receiver, timers, footer)
        with mock.patch.object(self.app.logging, "warning"):
            runner.start()
            for _ in range(8):
                pending = timers.pending()
                self.assertEqual(len(pending), 1)
                delay = pending[0][0] - timers.now
                self.assertLessEqual(
                    delay, self.app.SOURCE_PUMP_BACKOFF_MAX_MS)
                timers.advance(delay)
            self.assertLessEqual(
                timers.delays[-1], self.app.SOURCE_PUMP_BACKOFF_MAX_MS)
            self.assertEqual(len(timers.pending()), 1)
            runner.stop()
            self.assertEqual(timers.pending(), [])

    def test_footer_error_warns_safely_without_raw_exception(self):
        receiver = FakeReceiver(failures=1)
        timers = FakeScheduler()
        footer = []

        def broken_footer(text):
            footer.append(text)
            raise RuntimeError(RAW_SECRET)

        runner = self.app.SourcePumpRunner(
            get_receiver=lambda: receiver,
            schedule_ms=timers.schedule,
            cancel=timers.cancel,
            set_footer=broken_footer)
        with mock.patch.object(self.app.logging, "warning") as warn:
            runner.start()
            timers.advance(self.app.SOURCE_PUMP_INTERVAL_MS)
            runner.stop()
        self.assertEqual(footer, [self.app.SOURCE_PUMP_ERROR_FOOTER])
        messages = [repr(call.args) + repr(call.kwargs)
                    for call in warn.call_args_list]
        self.assertTrue(any(
            self.app.SOURCE_PUMP_FOOTER_LOG in message
            for message in messages))
        self.assertTrue(any(
            self.app.SOURCE_PUMP_FAILURE_LOG in message
            for message in messages))
        for message in messages:
            self.assertNotIn(RAW_SECRET, message)

    def test_cancel_error_warns_safely_and_stop_clears_pending(self):
        receiver = FakeReceiver()
        timers = FakeScheduler()
        footer = []
        cancelled = []

        def broken_cancel(token):
            cancelled.append(token)
            timers.cancelled.add(token)
            raise RuntimeError(RAW_SECRET)

        runner = self.app.SourcePumpRunner(
            get_receiver=lambda: receiver,
            schedule_ms=timers.schedule,
            cancel=broken_cancel,
            set_footer=footer.append)
        with mock.patch.object(self.app.logging, "warning") as warn:
            runner.start()
            self.assertEqual(len(timers.pending()), 1)
            runner.stop()
            self.assertIsNone(runner._timer)
            self.assertEqual(timers.pending(), [])
            runner.start()
            runner.start()
            self.assertEqual(len(timers.pending()), 1)
            runner.stop()
            self.assertEqual(timers.pending(), [])
        self.assertEqual(cancelled, [1, 2])
        messages = [repr(call.args) + repr(call.kwargs)
                    for call in warn.call_args_list]
        self.assertEqual(len(messages), 2)
        for message in messages:
            self.assertIn(self.app.SOURCE_PUMP_CANCEL_LOG, message)
            self.assertNotIn(RAW_SECRET, message)


class ReceiverLoggingSafetyTests(unittest.TestCase):
    def assert_safe_warning(self, warn, expected):
        self.assertGreaterEqual(warn.call_count, 1)
        for call in warn.call_args_list:
            rendered = repr(call.args) + repr(call.kwargs)
            self.assertNotIn(RAW_SECRET, rendered)
        self.assertIn(expected, repr(warn.call_args_list))

    def test_log_helpers_never_raise_and_warn_without_raw_error(self):
        receiver = sr.SearchReceiver(port=0)
        with mock.patch.object(sr.logging, "warning") as warn:
            receiver._safe_log_end(BrokenLog())
            receiver._safe_log_item(
                BrokenLog(), page=1, job_id=1, status="added")
            receiver._safe_log_item_result(
                BrokenLog(), page=1, job_id=1,
                result=(200, {"status": "added"}))
            receiver._safe_log_item_result(
                BrokenLog(), page=1, job_id=1, result=None)
        self.assertEqual(warn.call_count, 4)
        for call in warn.call_args_list:
            rendered = repr(call.args) + repr(call.kwargs)
            self.assertNotIn(RAW_SECRET, rendered)

    def test_event_log_failure_warns_safely_and_keeps_response(self):
        receiver = sr.SearchReceiver(port=0)
        token = "a" * 64
        receiver._sessions[token] = {
            "origin": ORIGIN, "expires": time.monotonic() + 60,
            "log": BrokenLog(), "page": 1, "source": "linkedin"}
        with mock.patch.object(sr.logging, "warning") as warn:
            status, payload = receiver.event_request(
                ORIGIN, token, {"page": 1, "index": 0, "code": "begin", "id": ""})
        self.assertEqual((status, payload), (200, {"ok": True}))
        self.assert_safe_warning(warn, "source import event log write failed")

    def test_on_end_failure_warns_safely_and_keeps_nonblocking_contract(self):
        def broken_on_end(origin):
            raise RuntimeError(RAW_SECRET)

        receiver = sr.SearchReceiver(port=0, on_end=broken_on_end)
        token = "b" * 64
        receiver._sessions[token] = {
            "origin": ORIGIN, "expires": time.monotonic() + 60,
            "log": None, "page": 1}
        with mock.patch.object(sr.logging, "warning") as warn:
            status, payload = receiver.end_request(ORIGIN, token)
            self.assertEqual((status, payload), (200, {"ok": True}))
            self.assertEqual(warn.call_count, 0)
            receiver.pump()
        self.assert_safe_warning(warn, "source import end callback failed")


if __name__ == "__main__":
    unittest.main()
