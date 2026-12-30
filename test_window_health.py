"""Synthetic tests for JPH-35 window_health plus one real Tk chain test."""

import copy
import json
import os
import tempfile
import tkinter as tk
import time
import unittest
from pathlib import Path
from unittest import mock

import window_health


_UNSET = object()


class FakeWidget:
    def __init__(self, master=None, state="normal", label="window", log=None,
                 is_toplevel=True):
        self.master = master
        self.label = label
        self.log = log if log is not None else (master.log if master else [])
        self._state = state
        self._exists = True
        self._viewable = state == "normal"
        self._children = []
        self._transient = None
        self._is_toplevel = is_toplevel
        self._top = self if (is_toplevel or master is None) else master._top
        self._root = master._root if master is not None else self
        self.title = "SECRET TITLE " + label
        if master is not None:
            master._children.append(self)

    def winfo_exists(self):
        return 1 if self._exists else 0

    def state(self):
        return self._state

    def wm_state(self):
        return self._state

    def winfo_viewable(self):
        return 1 if self._viewable else 0

    def winfo_children(self):
        return list(self._children)

    def winfo_toplevel(self):
        return self._top

    def transient(self, value=_UNSET):
        if value is _UNSET:
            return self._transient
        self._transient = value
        return None

    def deiconify(self):
        self.log.append(("deiconify", self.label))
        self._state = "normal"
        self._viewable = True

    def iconify(self):
        self.log.append(("iconify", self.label))
        self._state = "iconic"
        self._viewable = False

    def withdraw(self):
        self.log.append(("withdraw", self.label))
        self._state = "withdrawn"
        self._viewable = False

    def lift(self):
        self.log.append(("lift", self.label))

    def focus_set(self):
        self.log.append(("focus_set", self.label))
        root = self._root
        root._focus = self
        if root._emit_focus_on_focus_set:
            root.fire_focus_in(self)

    def grab_set(self):
        self.log.append(("grab_set", self.label))

    def grab_release(self):
        self.log.append(("grab_release", self.label))


class FakeEvent:
    def __init__(self, widget=None):
        self.widget = widget


class FakeRoot(FakeWidget):
    def __init__(self):
        self.log = []
        super().__init__(None, state="normal", label="root", log=self.log,
                         is_toplevel=True)
        self._root = self
        self._focus = self
        self._grab = None
        self._bindings = {}
        self._bind_counter = 0
        self._path_map = {}
        self._emit_focus_on_focus_set = False

    def bind(self, sequence, func, add=None):
        self._bind_counter += 1
        funcid = "bind%d" % self._bind_counter
        self._bindings.setdefault(sequence, []).append((funcid, func))
        return funcid

    def unbind(self, sequence, funcid=None):
        if funcid is None:
            self._bindings.pop(sequence, None)
        else:
            self._bindings[sequence] = [
                (fid, fn) for fid, fn in self._bindings.get(sequence, [])
                if fid != funcid
            ]

    def fire(self, sequence, event=None):
        for _, func in list(self._bindings.get(sequence, [])):
            func(event)

    def fire_focus_in(self, widget):
        self.fire("<FocusIn>", FakeEvent(widget))

    def focus_get(self):
        return self._focus

    def grab_current(self):
        return self._grab

    def nametowidget(self, name):
        if name in self._path_map:
            return self._path_map[name]
        raise KeyError(name)


class FakeScheduler:
    def __init__(self):
        self.jobs = {}
        self.next_id = 1
        self.delays = []

    def after(self, ms, callback):
        job = self.next_id
        self.next_id += 1
        self.jobs[job] = (int(ms), callback)
        self.delays.append(int(ms))
        return job

    def after_cancel(self, job):
        self.jobs.pop(job, None)

    def pending(self):
        return len(self.jobs)

    def run_delay(self, ms):
        for job, (delay, callback) in list(self.jobs.items()):
            if delay == ms:
                del self.jobs[job]
                callback()
                return True
        return False

    def run_next(self):
        if not self.jobs:
            return False
        job = min(self.jobs)
        _, callback = self.jobs.pop(job)
        callback()
        return True


class FakeMonitor:
    def __init__(self):
        self.beats = []
        self.states = []
        self.recoveries = []
        self.shutdown_called = False

    def beat(self, state=None):
        self.beats.append(copy.deepcopy(state))

    def record_state(self, state):
        self.states.append(copy.deepcopy(state))

    def log_ui_recovery(self, **kwargs):
        self.recoveries.append(copy.deepcopy(kwargs))

    def shutdown(self):
        self.shutdown_called = True


class FakeClock:
    def __init__(self, value=100.0):
        self.value = value

    def __call__(self):
        return self.value


class FakeCode:
    def __init__(self, filename, name):
        self.co_filename = filename
        self.co_name = name


class FakeFrame:
    def __init__(self, filename, name, line, back=None):
        self.f_code = FakeCode(filename, name)
        self.f_lineno = line
        self.f_back = back
        self.f_locals = {"secret_variable": "SECRET_VALUE"}


def sample_frames():
    outer = FakeFrame(r"C:\Users\private\project\app.py", "main", 500)
    inner = FakeFrame(r"C:\Users\private\project\ui.py", "pump", 42, outer)
    other = FakeFrame("/home/private/worker.py", "worker", 7)
    return {11: inner, 22: other}


def make_chain(root_state="normal", fit_state="normal", batch_state="normal",
               grabbed=True):
    root = FakeRoot()
    root._state = root_state
    root._viewable = root_state == "normal"
    fit = FakeWidget(root, state=fit_state, label="fit")
    fit.transient(root)
    batch = FakeWidget(fit, state=batch_state, label="batch")
    batch.transient(fit)
    root._path_map[".!fit"] = fit
    root._path_map[".!batch"] = batch
    if grabbed:
        root._grab = batch
    root._focus = root
    return root, fit, batch


class RecoveryTests(unittest.TestCase):
    def test_restores_hidden_chain_bottom_up_and_focuses_grabbed_modal(self):
        root, fit, batch = make_chain(
            root_state="iconic", fit_state="withdrawn", batch_state="withdrawn"
        )
        scheduler = FakeScheduler()
        recovery = window_health.WindowRecovery(
            root, debounce_ms=100, schedule=scheduler.after,
            cancel=scheduler.after_cancel,
        )
        self.assertIn("<FocusIn>", root._bindings)
        self.assertIn("<Map>", root._bindings)

        root.fire_focus_in(root)
        self.assertEqual(root.log, [])
        self.assertEqual(scheduler.pending(), 1)
        scheduler.run_delay(100)

        self.assertEqual(
            root.log,
            [
                ("deiconify", "root"),
                ("deiconify", "fit"),
                ("deiconify", "batch"),
                ("lift", "batch"),
                ("focus_set", "batch"),
            ],
        )
        self.assertIs(root._focus, batch)
        self.assertEqual(root._grab, batch)
        self.assertNotIn(("grab_set", "batch"), root.log)
        self.assertNotIn(("grab_release", "batch"), root.log)
        recovery.close()

    def test_map_event_restores_and_debounces(self):
        root, fit, batch = make_chain(batch_state="withdrawn")
        scheduler = FakeScheduler()
        recovery = window_health.WindowRecovery(
            root, debounce_ms=100, schedule=scheduler.after,
            cancel=scheduler.after_cancel,
        )
        root.fire("<Map>", FakeEvent(root))
        root.fire("<FocusIn>", FakeEvent(root))
        root.fire("<Map>", FakeEvent(root))
        self.assertEqual(scheduler.pending(), 1)
        self.assertEqual(scheduler.delays, [100])
        scheduler.run_delay(100)
        self.assertEqual(
            root.log,
            [("deiconify", "batch"), ("lift", "batch"), ("focus_set", "batch")],
        )
        recovery.close()

    def test_child_map_events_are_ignored(self):
        root, _, _ = make_chain(batch_state="withdrawn")
        child = FakeWidget(root, label="child", is_toplevel=False)
        scheduler = FakeScheduler()
        recovery = window_health.WindowRecovery(
            root, debounce_ms=100, schedule=scheduler.after,
            cancel=scheduler.after_cancel,
        )
        root.fire("<Map>", FakeEvent(child))
        self.assertEqual(scheduler.pending(), 0)
        recovery.close()

    def test_does_not_steal_focus_while_app_inactive(self):
        root, fit, batch = make_chain(batch_state="withdrawn")
        root._focus = None
        scheduler = FakeScheduler()
        recovery = window_health.WindowRecovery(
            root, debounce_ms=100, schedule=scheduler.after,
            cancel=scheduler.after_cancel,
        )
        root.fire_focus_in(root)
        scheduler.run_delay(100)
        self.assertEqual(root.log, [])
        self.assertEqual(batch.state(), "withdrawn")
        self.assertIsNone(root._focus)

        other_root = FakeRoot()
        other_focus = FakeWidget(other_root, label="other", is_toplevel=False)
        root._focus = other_focus
        root.fire_focus_in(root)
        scheduler.run_delay(100)
        self.assertEqual(root.log, [])
        self.assertEqual(batch.state(), "withdrawn")
        recovery.close()

    def test_normal_focus_inside_visible_dialog_is_untouched(self):
        root, fit, batch = make_chain()
        child = FakeWidget(batch, label="child", is_toplevel=False)
        root._focus = child
        scheduler = FakeScheduler()
        recovery = window_health.WindowRecovery(
            root, debounce_ms=100, schedule=scheduler.after,
            cancel=scheduler.after_cancel,
        )
        root.fire_focus_in(root)
        scheduler.run_delay(100)
        self.assertEqual(root.log, [])
        self.assertIs(root._focus, child)
        recovery.close()

    def test_visible_grabbed_modal_is_focused_when_focus_is_on_root(self):
        root, fit, batch = make_chain()
        root._focus = root
        scheduler = FakeScheduler()
        recovery = window_health.WindowRecovery(
            root, debounce_ms=100, schedule=scheduler.after,
            cancel=scheduler.after_cancel,
        )
        root.fire_focus_in(root)
        scheduler.run_delay(100)
        self.assertEqual(
            root.log, [("lift", "batch"), ("focus_set", "batch")]
        )
        self.assertIs(root._focus, batch)
        recovery.close()

    def test_missing_or_destroyed_transient_owner_is_skipped(self):
        root, fit, batch = make_chain(batch_state="withdrawn")
        batch._transient = ".!destroyed-dialog"
        scheduler = FakeScheduler()
        recovery = window_health.WindowRecovery(
            root, debounce_ms=100, schedule=scheduler.after,
            cancel=scheduler.after_cancel,
        )
        root.fire_focus_in(root)
        scheduler.run_delay(100)
        self.assertEqual(
            root.log,
            [("deiconify", "batch"), ("lift", "batch"), ("focus_set", "batch")],
        )

        root2 = FakeRoot()
        fit2 = FakeWidget(root2, state="normal", label="fit")
        batch2 = FakeWidget(fit2, state="withdrawn", label="batch")
        batch2.transient(fit2)
        fit2._exists = False
        root2._grab = batch2
        root2._focus = root2
        root2.log.clear()
        recovery2 = window_health.WindowRecovery(
            root2, debounce_ms=100, schedule=scheduler.after,
            cancel=scheduler.after_cancel,
        )
        root2.fire_focus_in(root2)
        scheduler.run_delay(100)
        self.assertEqual(
            root2.log,
            [("deiconify", "batch"), ("lift", "batch"), ("focus_set", "batch")],
        )
        recovery.close()
        recovery2.close()

    def test_destroyed_grabbed_dialog_and_no_grab_do_nothing(self):
        root, fit, batch = make_chain(batch_state="withdrawn")
        batch._exists = False
        scheduler = FakeScheduler()
        recovery = window_health.WindowRecovery(
            root, debounce_ms=100, schedule=scheduler.after,
            cancel=scheduler.after_cancel,
        )
        root.fire_focus_in(root)
        scheduler.run_delay(100)
        self.assertEqual(root.log, [])

        root._grab = None
        root.fire_focus_in(root)
        scheduler.run_delay(100)
        self.assertEqual(root.log, [])
        recovery.close()

    def test_generated_focus_event_does_not_loop(self):
        root, fit, batch = make_chain()
        root._focus = root
        root._emit_focus_on_focus_set = True
        scheduler = FakeScheduler()
        recovery = window_health.WindowRecovery(
            root, debounce_ms=100, schedule=scheduler.after,
            cancel=scheduler.after_cancel,
        )
        root.fire_focus_in(root)
        scheduler.run_delay(100)
        self.assertEqual(
            root.log, [("lift", "batch"), ("focus_set", "batch")]
        )
        self.assertEqual(scheduler.pending(), 0)

        root.fire_focus_in(root)
        self.assertEqual(scheduler.pending(), 1)
        scheduler.run_delay(100)
        self.assertEqual(
            root.log, [("lift", "batch"), ("focus_set", "batch")]
        )
        self.assertEqual(scheduler.pending(), 0)
        recovery.close()

    def test_recovery_logs_privacy_safe_event(self):
        root, fit, batch = make_chain(batch_state="withdrawn")
        child = FakeWidget(batch, label="child", is_toplevel=False)
        root._focus = child
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "logs", "ui", "health.log")
            monitor = window_health.HealthMonitor(
                log_path, frames=sample_frames
            )
            scheduler = FakeScheduler()
            recovery = window_health.WindowRecovery(
                root, monitor=monitor, debounce_ms=100,
                schedule=scheduler.after, cancel=scheduler.after_cancel,
            )
            root.fire_focus_in(root)
            scheduler.run_delay(100)
            with open(log_path, "r", encoding="ascii") as handle:
                raw = handle.read()
            lines = [json.loads(line) for line in raw.splitlines() if line]
            self.assertEqual(len(lines), 1)
            record = lines[0]
            self.assertEqual(record["event"], "window_recovery")
            self.assertEqual(record["trigger"], "FocusIn")
            self.assertEqual(record["restored"], 1)
            self.assertTrue(record["lifted"])
            self.assertTrue(record["focused"])
            self.assertTrue(record["grab"]["held"])
            self.assertEqual(record["grab"]["state"], "normal")
            self.assertNotIn("SECRET", raw)
            self.assertNotIn("private", raw)
            self.assertNotIn("app.py", record["window"].get("title", ""))
            recovery.close()

    def test_close_cancels_pending_and_unbinds_only_own_handlers(self):
        root, fit, batch = make_chain(batch_state="withdrawn")
        outsider_events = []
        root._bindings["<FocusIn>"] = [("keep", lambda event: outsider_events.append(event))]
        scheduler = FakeScheduler()
        recovery = window_health.WindowRecovery(
            root, debounce_ms=100, schedule=scheduler.after,
            cancel=scheduler.after_cancel,
        )
        root.fire_focus_in(root)
        self.assertEqual(scheduler.pending(), 1)
        recovery.close()
        self.assertEqual(scheduler.pending(), 0)
        self.assertEqual(
            [fid for fid, _ in root._bindings.get("<FocusIn>", [])], ["keep"]
        )
        self.assertEqual(root._bindings.get("<Map>", []), [])
        root.fire("<FocusIn>", FakeEvent(root))
        self.assertEqual(len(outsider_events), 2)
        self.assertEqual(scheduler.pending(), 0)
        self.assertEqual(root.log, [])

    def test_real_tk_three_level_transient_chain_recovers_only_in_foreground(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest("Tk unavailable: %s" % exc)
        recovery = None
        try:
            fit = tk.Toplevel(root)
            fit.transient(root)
            batch = tk.Toplevel(fit)
            batch.transient(fit)
            root.withdraw()
            fit.withdraw()
            batch.withdraw()
            batch.grab_set()
            scheduler = FakeScheduler()
            recovery = window_health.WindowRecovery(
                root, debounce_ms=100, schedule=scheduler.after,
                cancel=scheduler.after_cancel,
            )

            with mock.patch.object(
                window_health, "_foreground_is_app", return_value=False
            ):
                self.assertIsNone(recovery.recover("FocusIn"))
            self.assertEqual(root.state(), "withdrawn")
            self.assertEqual(fit.state(), "withdrawn")
            self.assertIs(root.grab_current(), batch)

            with mock.patch.object(
                window_health, "_foreground_is_app", return_value=True
            ):
                self.assertIsNotNone(recovery.recover("FocusIn"))
            root.update()
            self.assertEqual(root.state(), "normal")
            self.assertEqual(fit.state(), "normal")
            self.assertEqual(batch.state(), "normal")
            self.assertTrue(root.winfo_viewable())
            self.assertTrue(fit.winfo_viewable())
            self.assertTrue(batch.winfo_viewable())
            self.assertIs(root.grab_current(), batch)
        finally:
            if recovery is not None:
                recovery.close()
            root.destroy()

    @unittest.skipUnless(os.name == "nt", "Windows-only real Tk regression")
    def test_real_tk_iconify_guard_waits_for_foreground_and_shutdown(self):
        root = tk.Tk()
        def raise_callback(et, e, tb): raise e.with_traceback(tb)
        root.report_callback_exception = raise_callback
        try:
            fit = tk.Toplevel(root)
            fit.transient(root)
            batch = tk.Toplevel(fit)
            batch.transient(fit)
            root.update()
            batch.grab_set()
            self.assertIs(root.grab_current(), batch)
            with tempfile.TemporaryDirectory() as tmp:
                health = window_health.install(root, log_path=os.path.join(tmp, "health.log"))
                try:
                    windows = (root, fit, batch)
                    fg = {"value": False, "since": None, "transition": False}
                    def foreground(widget, _candidates):
                        if fg["transition"]:
                            return None
                        if widget.state() == "iconic" and not fg["value"]:
                            fg["since"] = fg["since"] or time.monotonic()
                            if time.monotonic() - fg["since"] >= 0.45:
                                fg["value"] = True
                        return fg["value"]
                    def hidden():
                        return root.state() == "iconic" and not any(
                            w.winfo_viewable() for w in windows)
                    def restored():
                        return root.grab_current() is batch and all(
                            w.state() == "normal" and w.winfo_viewable()
                            for w in windows)
                    def pump(deadline, ready, persist=False):
                        while True:
                            root.update()
                            if persist != ready():
                                return not persist
                            if time.monotonic() >= deadline:
                                return ready()
                            time.sleep(0.02)
                    with mock.patch.object(window_health, "_foreground_is_app",
                                           new=foreground):
                        deadline = time.monotonic() + 4.0
                        root.iconify()
                        self.assertTrue(pump(deadline, hidden))
                        self.assertFalse(fg["value"])
                        self.assertTrue(pump(deadline, restored))
                        self.assertTrue(pump(time.monotonic() + 0.5, restored, True))
                        self.assertLess(time.monotonic(), deadline)
                        fg["transition"] = True
                        root.iconify()
                        self.assertTrue(pump(time.monotonic() + 2.0, hidden))
                        fg["transition"] = False
                        self.assertTrue(fg["value"])
                        self.assertTrue(pump(time.monotonic() + 0.35, hidden, True))
                    health.shutdown()
                    self.assertFalse(health.monitor._thread.is_alive())
                    self.assertFalse(root.tk.call("after", "info"))
                    self.assertFalse(any((health._heartbeat_id, health._watch_id,
                                          health._followup_id, health.recovery._pending)))
                finally:
                    health.shutdown()
        finally:
            root.destroy()

    @unittest.skipUnless(os.name == "nt", "Windows-only real Tk regression")
    def test_real_tk_nonmodal_transients_restore_without_withdrawn_sibling(self):
        root = tk.Tk()
        def raise_callback(et, e, tb): raise e.with_traceback(tb)
        root.report_callback_exception = raise_callback
        health = None
        try:
            visible = tk.Toplevel(root)
            visible.transient(root)
            nested = tk.Toplevel(visible)
            nested.transient(visible)
            withdrawn = tk.Toplevel(root)
            withdrawn.transient(root)
            root.update()
            withdrawn.withdraw()
            root.update()
            self.assertEqual(withdrawn.state(), "withdrawn")
            self.assertIsNone(root.grab_current())
            with tempfile.TemporaryDirectory() as tmp:
                health = window_health.install(
                    root, log_path=os.path.join(tmp, "health.log")
                )
                try:
                    fg = {"since": None}
                    def foreground(_widget, candidates):
                        if visible not in candidates or nested not in candidates:
                            return False
                        if fg["since"] is None:
                            fg["since"] = time.monotonic()
                        return time.monotonic() - fg["since"] >= 0.25
                    def hidden():
                        return (
                            root.state() == "iconic"
                            and not visible.winfo_viewable()
                            and not nested.winfo_viewable()
                        )
                    def restored():
                        return (
                            root.state() == "normal"
                            and root.winfo_viewable()
                            and visible.state() == "normal"
                            and visible.winfo_viewable()
                            and nested.state() == "normal"
                            and nested.winfo_viewable()
                        )
                    def pump(deadline, ready, persist=False):
                        while True:
                            root.update()
                            if withdrawn.state() != "withdrawn":
                                return False
                            if persist != ready():
                                return not persist
                            if time.monotonic() >= deadline:
                                return ready()
                            time.sleep(0.02)
                    with mock.patch.object(
                        window_health, "_foreground_is_app", new=foreground
                    ):
                        deadline = time.monotonic() + 4.0
                        root.iconify()
                        self.assertTrue(pump(deadline, hidden))
                        self.assertTrue(pump(deadline, restored))
                        self.assertTrue(
                            pump(time.monotonic() + 0.3, restored, True)
                        )
                        self.assertEqual(withdrawn.state(), "withdrawn")
                        self.assertIsNone(root.grab_current())
                        fg["since"] = None
                        root.iconify()
                        self.assertTrue(pump(deadline, hidden))
                        self.assertTrue(pump(deadline, restored))
                        self.assertTrue(
                            pump(time.monotonic() + 0.3, restored, True)
                        )
                        self.assertEqual(withdrawn.state(), "withdrawn")
                        self.assertIsNone(root.grab_current())
                        self.assertLess(time.monotonic(), deadline)
                finally:
                    health.shutdown()
                self.assertFalse(root.tk.call("after", "info"))
        finally:
            if health is not None:
                health.shutdown()
            root.destroy()


class StateAndLogTests(unittest.TestCase):
    def test_capture_window_state_has_grab_and_no_titles_or_names(self):
        root, fit, batch = make_chain(fit_state="iconic", batch_state="withdrawn")
        child = FakeWidget(batch, label="child", is_toplevel=False)
        root._focus = child
        state = window_health.capture_window_state(root)
        self.assertEqual(state["root_state"], "normal")
        self.assertTrue(state["grab"]["held"])
        self.assertEqual(state["grab"]["state"], "withdrawn")
        self.assertTrue(state["focus_in_grab"])
        self.assertEqual(
            [(item["kind"], item["state"], item["grab"]) for item in state["toplevels"]],
            [
                ("root", "normal", False),
                ("toplevel", "iconic", False),
                ("toplevel", "withdrawn", True),
            ],
        )
        text = json.dumps(state)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("fit", text)
        self.assertNotIn("batch", text)
        self.assertNotIn("child", text)

    def test_thread_stack_is_only_basename_function_and_line(self):
        stacks = window_health.capture_thread_stacks(sample_frames())
        frames = []
        for thread in stacks:
            self.assertIsInstance(thread["thread_id"], int)
            for frame in thread["stack"]:
                self.assertEqual(set(frame), {"file", "function", "line"})
                frames.append(frame)
        self.assertIn({"file": "ui.py", "function": "pump", "line": 42}, frames)
        self.assertIn({"file": "app.py", "function": "main", "line": 500}, frames)
        self.assertIn({"file": "worker.py", "function": "worker", "line": 7}, frames)
        text = json.dumps(stacks)
        self.assertNotIn("private", text)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("Users", text)
        self.assertNotIn("\\", text)

    def test_stall_and_recovery_events_logged_once_per_episode(self):
        root, fit, batch = make_chain(batch_state="withdrawn")
        state = window_health.capture_window_state(root)
        clock = FakeClock(100.0)
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "logs", "ui", "health.log")
            monitor = window_health.HealthMonitor(
                log_path, threshold=12.0, clock=clock, frames=sample_frames
            )
            monitor.beat(state, now=100.0)
            self.assertIsNone(monitor._check_once(now=111.9))
            stall = monitor._check_once(now=112.5)
            self.assertIsNotNone(stall)
            self.assertEqual(stall["event"], "stall")
            self.assertAlmostEqual(stall["elapsed_seconds"], 12.5)
            self.assertIsNone(monitor._check_once(now=113.0))

            monitor.beat(state, now=114.0)
            recovered = monitor._check_once(now=114.2)
            self.assertIsNotNone(recovered)
            self.assertEqual(recovered["event"], "recovery")
            self.assertEqual(recovered["reason"], "heartbeat_resumed")
            self.assertAlmostEqual(recovered["stall_seconds"], 14.0)
            self.assertIsNone(monitor._check_once(now=114.3))

            self.assertIsNotNone(monitor._check_once(now=126.5))
            lines = [
                json.loads(line)
                for line in Path(log_path).read_text(encoding="ascii").splitlines()
            ]
            self.assertEqual([line["event"] for line in lines], ["stall", "recovery", "stall"])
            for line in lines:
                self.assertIn("window", line)
                self.assertIn("grab", line)
                self.assertTrue(line["grab"]["held"])
                self.assertIn("threads", line)
                for thread in line["threads"]:
                    for frame in thread["stack"]:
                        self.assertEqual(set(frame), {"file", "function", "line"})
            raw = Path(log_path).read_text(encoding="ascii")
            self.assertNotIn("SECRET", raw)
            self.assertNotIn("private", raw)
            self.assertNotIn("Users", raw)

    def test_health_log_cap_keeps_valid_recent_lines(self):
        root, fit, batch = make_chain(batch_state="withdrawn")
        state = window_health.capture_window_state(root)
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "logs", "ui", "health.log")
            monitor = window_health.HealthMonitor(
                log_path, max_bytes=4096, frames=sample_frames
            )
            for _ in range(40):
                record = monitor.log_ui_recovery(
                    trigger="Map", restored=1, lifted=True, focused=True,
                    state=state,
                )
                self.assertIsNotNone(record)
            size = os.path.getsize(log_path)
            self.assertLessEqual(size, 4096)
            self.assertGreater(size, 0)
            with open(log_path, "r", encoding="ascii") as handle:
                lines = [json.loads(line) for line in handle if line.strip()]
            self.assertGreater(len(lines), 0)
            self.assertTrue(all(line["event"] == "window_recovery" for line in lines))

    def test_monitor_thread_is_daemon_and_shuts_down_gracefully(self):
        root, fit, batch = make_chain(batch_state="withdrawn")
        state = window_health.capture_window_state(root)
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "logs", "ui", "health.log")
            monitor = window_health.HealthMonitor(
                log_path, threshold=0.03, check_interval=0.005,
                frames=sample_frames,
            )
            monitor.beat(state)
            monitor.start()
            thread = monitor._thread
            self.assertIsNotNone(thread)
            self.assertTrue(thread.daemon)
            found = False
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if os.path.exists(log_path):
                    try:
                        with open(log_path, "r", encoding="ascii") as handle:
                            lines = [json.loads(line) for line in handle if line.strip()]
                    except (OSError, ValueError):
                        lines = []
                    if any(line.get("event") == "stall" for line in lines):
                        found = True
                        break
                time.sleep(0.01)
            self.assertTrue(found)
            self.assertTrue(monitor.shutdown(timeout=1.0))
            self.assertFalse(thread.is_alive())
            self.assertTrue(monitor.shutdown())
            after_size = os.path.getsize(log_path)
            monitor.beat(state)
            self.assertIsNone(monitor.log_ui_recovery(
                trigger="FocusIn", restored=0, lifted=False, focused=False,
                state=state,
            ))
            self.assertEqual(os.path.getsize(log_path), after_size)

    def test_heartbeat_every_two_seconds_and_graceful_shutdown(self):
        root, fit, batch = make_chain(batch_state="withdrawn")
        monitor = FakeMonitor()
        scheduler = FakeScheduler()
        health = window_health.WindowHealth(
            root, monitor, debounce_ms=100, heartbeat_ms=2000,
            schedule=scheduler.after, cancel=scheduler.after_cancel,
        )
        self.assertEqual(len(monitor.beats), 1)
        self.assertTrue(monitor.beats[0]["grab"]["held"])
        self.assertEqual(scheduler.delays, [2000])
        self.assertTrue(scheduler.run_delay(2000))
        self.assertEqual(len(monitor.beats), 2)
        self.assertEqual(scheduler.pending(), 1)

        root.fire_focus_in(root)
        self.assertTrue(scheduler.run_delay(100))
        self.assertEqual(len(monitor.recoveries), 1)
        self.assertEqual(monitor.recoveries[0]["trigger"], "FocusIn")
        self.assertEqual(monitor.recoveries[0]["restored"], 1)

        health.shutdown()
        self.assertTrue(monitor.shutdown_called)
        self.assertEqual(scheduler.pending(), 0)
        self.assertEqual(root._bindings.get("<Map>", []), [])
        self.assertEqual(root._bindings.get("<FocusIn>", []), [])
        health.shutdown()
        self.assertEqual(len(monitor.beats), 2)

    def test_defaults_match_contract(self):
        self.assertEqual(window_health.HEARTBEAT_INTERVAL_MS, 2000)
        self.assertEqual(window_health.STALL_THRESHOLD_SECONDS, 12.0)
        self.assertTrue(
            window_health.default_log_path().replace("\\", "/").endswith(
                "logs/ui/health.log"
            )
        )


if __name__ == "__main__":
    unittest.main()
