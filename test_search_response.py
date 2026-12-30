"""Offline tests for coalesced refreshes and the authorization dialog.

Only temporary/in-memory fakes are used: no file outside the test directory,
no registry writes, no network and no real Tk window.
"""
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import search_receiver as sr

ROOT = Path(__file__).resolve().parent
ORIGIN = "chrome-extension://" + "a" * 32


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
        "app_in_offline_test", ROOT / "app.py")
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


class SourceRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = load_app_module()

    def make(self, fail=None):
        timers = FakeScheduler()
        calls = []
        state = {"fail": fail}

        def reload_library():
            calls.append("reload")
            if state["fail"]:
                raise RuntimeError("reload failed")

        scheduler = self.app.SourceRefreshScheduler(
            reload=reload_library,
            schedule_ms=timers.schedule,
            cancel=timers.cancel)
        return scheduler, timers, calls, state

    def test_delay_is_three_seconds(self):
        self.assertEqual(self.app.SOURCE_REFRESH_DELAY_MS, 3000)
        self.assertEqual(self.app.SOURCE_REFRESH_DELAY_SECONDS, 3.0)

    def test_items_only_mark_dirty_and_end_flushes_once(self):
        scheduler, timers, calls, _ = self.make()
        for _ in range(4):
            scheduler.mark_dirty()
        self.assertTrue(scheduler.dirty)
        self.assertEqual(calls, [])
        self.assertEqual(timers.delays, [3000, 3000, 3000, 3000])
        self.assertTrue(scheduler.flush())
        self.assertFalse(scheduler.dirty)
        self.assertEqual(calls, ["reload"])
        timers.advance(6000)
        self.assertEqual(calls, ["reload"])
        self.assertTrue(scheduler.flush())
        self.assertEqual(calls, ["reload"])

    def test_fallback_refresh_fires_three_seconds_after_last_write(self):
        scheduler, timers, calls, _ = self.make()
        scheduler.mark_dirty()
        timers.advance(2500)
        scheduler.mark_dirty()
        timers.advance(2999)
        self.assertEqual(calls, [])
        self.assertTrue(scheduler.dirty)
        timers.advance(1)
        self.assertEqual(calls, ["reload"])
        self.assertFalse(scheduler.dirty)
        timers.advance(10000)
        self.assertEqual(calls, ["reload"])

    def test_reload_failure_keeps_dirty_retries_and_never_raises(self):
        scheduler, timers, calls, state = self.make(fail=True)
        scheduler.mark_dirty()
        self.assertFalse(scheduler.flush())
        self.assertTrue(scheduler.dirty)
        self.assertIsNotNone(scheduler.last_error)
        self.assertEqual(calls, ["reload"])
        state["fail"] = False
        timers.advance(3000)
        self.assertEqual(calls, ["reload", "reload"])
        self.assertFalse(scheduler.dirty)
        self.assertIsNone(scheduler.last_error)
        timers.advance(3000)
        self.assertEqual(calls, ["reload", "reload"])

    def test_schedule_failure_does_not_raise_or_lose_dirty_state(self):
        def broken_schedule(ms, callback):
            raise RuntimeError("tk gone")

        calls = []
        scheduler = self.app.SourceRefreshScheduler(
            reload=lambda: calls.append("reload"),
            schedule_ms=broken_schedule,
            cancel=lambda token: None)
        scheduler.mark_dirty()
        self.assertTrue(scheduler.dirty)
        self.assertIsNotNone(scheduler.last_error)
        self.assertEqual(calls, [])


class FakeRoot:
    def __init__(self, env):
        self.env = env

    def winfo_toplevel(self):
        return self

    def state(self, value=None):
        if value is None:
            return self.env.root_state
        self.env.root_calls.append(("state", value))
        self.env.root_state = value

    def deiconify(self):
        self.env.root_calls.append(("deiconify",))
        if self.env.root_state in ("iconic", "withdrawn"):
            self.env.root_state = "normal"

    def lift(self):
        self.env.root_calls.append(("lift",))

    def winfo_rootx(self):
        return 10

    def winfo_rooty(self):
        return 20

    def winfo_width(self):
        return 1000

    def winfo_height(self):
        return 700

    def grab_current(self):
        return self.env.current_grab


class FakeWidget:
    def __init__(self, env, kind, master=None, **options):
        self.env = env
        self.kind = kind
        self.master = master
        self.options = dict(options)

    def pack(self, *args, **kwargs):
        pass

    def configure(self, **kwargs):
        self.options.update(kwargs)

    config = configure

    def insert(self, *args, **kwargs):
        pass

    def focus_set(self):
        self.env.focus_calls.append(self)


class FakeStringVar:
    def __init__(self, value=""):
        self.value = value

    def set(self, value):
        self.value = value

    def get(self):
        return self.value


class FakeEvent:
    def __init__(self, widget):
        self.widget = widget


class FakeToplevel:
    def __init__(self, env, parent):
        self.env = env
        self.parent = parent
        self.destroyed = False
        self.protocols = {}
        self.bindings = {}
        self.calls = []
        self.grab_set_calls = 0
        self.grab_release_calls = 0

    def title(self, value):
        self.calls.append(("title", value))

    def resizable(self, width, height):
        self.calls.append(("resizable", bool(width), bool(height)))

    def transient(self, top):
        self.calls.append(("transient", top))

    def protocol(self, name, callback):
        self.protocols[name] = callback

    def bind(self, sequence, callback, add=None):
        self.bindings.setdefault(sequence, []).append(callback)

    def after(self, ms, callback):
        return self.env.after(self, ms, callback)

    def after_cancel(self, token):
        self.env.after_cancel(token)

    def update_idletasks(self):
        pass

    def geometry(self, value):
        pass

    def deiconify(self):
        self.calls.append(("deiconify",))

    def lift(self):
        self.calls.append(("lift",))

    def winfo_viewable(self):
        return self.env.viewable

    def winfo_ismapped(self):
        return self.env.viewable

    def winfo_reqwidth(self):
        return 500

    def winfo_reqheight(self):
        return 300

    def grab_current(self):
        return self.env.current_grab

    def grab_set(self):
        self.grab_set_calls += 1
        self.env.current_grab = self

    def grab_release(self):
        self.grab_release_calls += 1
        if self.env.current_grab is self:
            self.env.current_grab = None

    def wait_window(self, window):
        if self.destroyed:
            return
        if self.env.action is not None:
            action = self.env.action
            self.env.action = None
            action(self)
        while not self.destroyed:
            event = self.env.next_event()
            if event is None:
                break
            self.env.now = event[0]
            try:
                event[3]()
            except BaseException as exc:
                self.env.callback_errors.append(exc)
                raise

    def destroy(self):
        if self.destroyed:
            return
        self.destroyed = True
        self.env.cancel_owner(self)
        if self.env.current_grab is self:
            self.env.current_grab = None
        error = None
        for callback in self.bindings.get("<Destroy>", []):
            try:
                callback(FakeEvent(self))
            except BaseException as exc:
                self.env.callback_errors.append(exc)
                if error is None:
                    error = exc
        if error is not None:
            raise error


class FakeTkEnvironment:
    def __init__(self, root_state="normal", viewable=True):
        self.now = 0
        self.seq = 0
        self.events = []
        self.root_state = root_state
        self.root_calls = []
        self.viewable = viewable
        self.current_grab = None
        self.windows = []
        self.widgets = []
        self.focus_calls = []
        self.action = None
        self.callback_errors = []
        self.root = FakeRoot(self)

    def assert_no_callback_errors(self):
        if self.callback_errors:
            errors = "; ".join(
                f"{type(error).__name__}: {error}"
                for error in self.callback_errors
            )
            raise AssertionError(
                f"fake Tk callback raised: {errors}"
            ) from self.callback_errors[0]

    def after(self, owner, ms, callback):
        self.seq += 1
        token = self.seq
        self.events.append([self.now + max(0, int(ms)), token, owner, callback])
        return token

    def after_cancel(self, token):
        self.events = [event for event in self.events if event[1] != token]

    def cancel_owner(self, owner):
        self.events = [event for event in self.events if event[2] is not owner]

    def next_event(self):
        if not self.events:
            return None
        self.events.sort(key=lambda event: (event[0], event[1]))
        return self.events.pop(0)


def make_fake_tk(env):
    module = types.ModuleType("tkinter")

    def Toplevel(parent=None, **kwargs):
        window = FakeToplevel(env, parent)
        env.windows.append(window)
        return window

    def Frame(master=None, **kwargs):
        widget = FakeWidget(env, "Frame", master, **kwargs)
        env.widgets.append(widget)
        return widget

    def Label(master=None, **kwargs):
        widget = FakeWidget(env, "Label", master, **kwargs)
        env.widgets.append(widget)
        return widget

    def Button(master=None, **kwargs):
        widget = FakeWidget(env, "Button", master, **kwargs)
        env.widgets.append(widget)
        return widget

    def StringVar(value=""):
        return FakeStringVar(value)

    module.Toplevel = Toplevel
    module.Frame = Frame
    module.Label = Label
    module.Button = Button
    module.StringVar = StringVar
    return module


class PermissionDialogTests(unittest.TestCase):
    def make_env(self, **kwargs):
        env = FakeTkEnvironment(**kwargs)
        self.addCleanup(env.assert_no_callback_errors)
        return env

    def click_allow(self, env):
        for widget in env.widgets:
            if (widget.kind == "Button"
                    and widget.options.get("text") == "Allow this run"):
                return widget.options["command"]
        raise AssertionError("allow button was not created")

    def test_minimized_owner_restored_and_timeout_destroys_dialog(self):
        env = self.make_env(root_state="iconic", viewable=True)
        with mock.patch.dict(sys.modules, {"tkinter": make_fake_tk(env)}):
            allowed = sr.ask_permission_dialog(
                env.root, ORIGIN, timeout_seconds=0.05)
        self.assertFalse(allowed)
        window = env.windows[-1]
        self.assertTrue(window.destroyed)
        self.assertEqual(window.grab_set_calls, 0)
        self.assertEqual(window.grab_release_calls, 0)
        self.assertIsNone(env.current_grab)
        names = [call[0] for call in env.root_calls]
        self.assertIn("deiconify", names)
        self.assertIn("lift", names)
        self.assertLess(names.index("deiconify"), names.index("lift"))
        self.assertEqual(env.root_state, "normal")

    def test_allow_closes_dialog_and_does_not_steal_existing_grab(self):
        env = self.make_env(root_state="normal", viewable=True)
        other_dialog = object()
        env.current_grab = other_dialog
        with mock.patch.dict(sys.modules, {"tkinter": make_fake_tk(env)}):
            env.action = lambda window: self.click_allow(env)()
            allowed = sr.ask_permission_dialog(
                env.root, ORIGIN, timeout_seconds=0.2)
        self.assertTrue(allowed)
        window = env.windows[-1]
        self.assertTrue(window.destroyed)
        self.assertEqual(window.grab_set_calls, 0)
        self.assertEqual(window.grab_release_calls, 0)
        self.assertIs(env.current_grab, other_dialog)
        self.assertNotIn("deiconify",
                         [call[0] for call in env.root_calls])

    def test_invisible_dialog_never_grabs_and_still_destroys(self):
        env = self.make_env(root_state="normal", viewable=False)
        with mock.patch.dict(sys.modules, {"tkinter": make_fake_tk(env)}):
            env.action = lambda window: self.click_allow(env)()
            allowed = sr.ask_permission_dialog(
                env.root, ORIGIN, timeout_seconds=0.2)
        self.assertTrue(allowed)
        window = env.windows[-1]
        self.assertTrue(window.destroyed)
        self.assertEqual(window.grab_set_calls, 0)
        self.assertIsNone(env.current_grab)

    def test_dialog_exception_path_closes_dialog(self):
        env = self.make_env(root_state="normal", viewable=True)

        class BrokenWindow(FakeToplevel):
            def wait_window(self, window):
                raise RuntimeError("display gone")

        def make_broken_tk():
            module = make_fake_tk(env)

            def Toplevel(parent=None, **kwargs):
                window = BrokenWindow(env, parent)
                env.windows.append(window)
                return window

            module.Toplevel = Toplevel
            return module

        with mock.patch.dict(sys.modules, {"tkinter": make_broken_tk()}):
            allowed = sr.ask_permission_dialog(
                env.root, ORIGIN, timeout_seconds=0.2)
        self.assertFalse(allowed)
        window = env.windows[-1]
        self.assertTrue(window.destroyed)
        self.assertEqual(window.grab_set_calls, 0)
        self.assertEqual(window.grab_release_calls, 0)
        self.assertIsNone(env.current_grab)

    def test_wait_window_callback_error_is_recorded_even_if_handled(self):
        env = FakeTkEnvironment(root_state="normal", viewable=True)
        window = FakeToplevel(env, env.root)
        boom = AssertionError("injected wait_window callback failure")
        window.after(0, lambda: (_ for _ in ()).throw(boom))
        handled = []
        try:
            window.wait_window(window)
        except AssertionError as exc:
            self.assertIs(exc, boom)
            handled.append(exc)
        self.assertEqual(handled, [boom])
        self.assertEqual(env.callback_errors, [boom])
        with self.assertRaises(AssertionError):
            env.assert_no_callback_errors()

    def test_destroy_callback_error_is_recorded_even_if_handled(self):
        env = FakeTkEnvironment(root_state="normal", viewable=True)
        window = FakeToplevel(env, env.root)
        boom = AssertionError("injected destroy callback failure")
        window.bind("<Destroy>", lambda event: (_ for _ in ()).throw(boom))
        handled = []
        try:
            window.destroy()
        except AssertionError as exc:
            self.assertIs(exc, boom)
            handled.append(exc)
        self.assertTrue(window.destroyed)
        self.assertEqual(handled, [boom])
        self.assertEqual(env.callback_errors, [boom])
        with self.assertRaises(AssertionError):
            env.assert_no_callback_errors()


if __name__ == "__main__":
    unittest.main()
