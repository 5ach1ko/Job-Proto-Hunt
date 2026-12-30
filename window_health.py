"""JPH-35 Tk window restoration and lightweight UI stall health logging.

All Tk access stays on the Tk thread.  The daemon monitor only reads Python
snapshots, clocks and the interpreter's frame table, and writes fixed-schema
JSON lines containing no window titles, paths or variable values.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import threading
import time
import tkinter as tk

HEARTBEAT_INTERVAL_MS = 2000
STALL_THRESHOLD_SECONDS = 12.0
HEALTH_CHECK_INTERVAL_SECONDS = 0.5
RECOVERY_DEBOUNCE_MS = 120
HEALTH_LOG_MAX_BYTES = 256 * 1024
_TASKBAR_POLL_MS = 100
_TASKBAR_FOLLOWUP_MS = 150

_HIDDEN_STATES = frozenset(("iconic", "withdrawn"))
_MAX_STACK_FRAMES = 64
_GUARD_OFFSCREEN = -30000
_GUARD_COOLDOWN = 15.0
_WIN_GUARD_API = None


def _win_guard_api():
    global _WIN_GUARD_API
    if _WIN_GUARD_API is None:
        import ctypes
        from ctypes import wintypes

        u, P, R = ctypes.WinDLL("user32", use_last_error=True), ctypes.POINTER, wintypes.RECT
        for name, args, res in (
            ("GetAncestor", (wintypes.HWND, wintypes.UINT), wintypes.HWND),
            ("IsIconic", (wintypes.HWND,), wintypes.BOOL),
            ("IsWindowVisible", (wintypes.HWND,), wintypes.BOOL),
            ("IsZoomed", (wintypes.HWND,), wintypes.BOOL),
            ("GetWindowRect", (wintypes.HWND, P(R)), wintypes.BOOL),
            ("MonitorFromRect", (P(R), wintypes.DWORD), wintypes.HANDLE),
        ):
            fn = getattr(u, name)
            fn.argtypes, fn.restype = args, res
        _WIN_GUARD_API = (ctypes, wintypes, u)
    return _WIN_GUARD_API


def default_log_path():
    return os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "logs", "ui", "health.log"
    )


def _exists(widget):
    if widget is None:
        return False
    try:
        return bool(int(widget.winfo_exists()))
    except Exception:
        return False


def _state(widget):
    try:
        return str(widget.state())
    except Exception:
        try:
            return str(widget.wm_state())
        except Exception:
            return "unknown"


def _viewable(widget):
    try:
        return bool(int(widget.winfo_viewable()))
    except Exception:
        return False


def _toplevel(widget):
    if widget is None:
        return None
    try:
        return widget.winfo_toplevel()
    except Exception:
        return widget


def _is_app_widget(widget, root):
    if widget is None:
        return False
    current = widget
    seen = set()
    while current is not None and id(current) not in seen:
        if current is root:
            return True
        seen.add(id(current))
        master = getattr(current, "master", None)
        if master is None:
            top = _toplevel(current)
            if top is current:
                break
            current = top
        else:
            current = master
    return False


def _is_within(widget, ancestor):
    current = widget
    seen = set()
    while current is not None and id(current) not in seen:
        if current is ancestor:
            return True
        seen.add(id(current))
        current = getattr(current, "master", None)
    return False


def _transient_owner(root, window):
    try:
        raw = window.transient()
    except Exception:
        return None
    if not raw:
        return None
    if isinstance(raw, tk.Misc) or hasattr(raw, "winfo_exists"):
        owner = raw
    else:
        name = raw if isinstance(raw, str) else str(raw)
        try:
            owner = root.nametowidget(name)
        except Exception:
            try:
                owner = root._nametowidget(name)
            except Exception:
                return None
    if owner is window or not _exists(owner):
        return None
    return owner


def _owner_chain(root, grabbed):
    """Return [root-ward owner, ..., grabbed] bottom-up; missing owners stop."""
    chain = []
    seen = set()
    current = grabbed
    while current is not None and id(current) not in seen and _exists(current):
        seen.add(id(current))
        chain.append(current)
        owner = _transient_owner(root, current)
        if owner is None:
            break
        current = owner
    chain.reverse()
    return chain


def _owned_transient_toplevels(root):
    """Return app-owned transient toplevels bottom-up (owner before child)."""
    found = []
    seen = set()
    stack = [root]
    while stack:
        widget = stack.pop()
        if widget is None or id(widget) in seen or not _exists(widget):
            continue
        seen.add(id(widget))
        if widget is not root:
            try:
                is_top = widget.winfo_toplevel() is widget
            except Exception:
                is_top = False
            if is_top:
                owner = _transient_owner(root, widget)
                if owner is not None and _is_app_widget(owner, root):
                    found.append(widget)
        try:
            children = list(widget.winfo_children())
        except Exception:
            children = []
        stack.extend(reversed(children))
    found.sort(key=lambda window: len(_owner_chain(root, window)))
    return found


def grabbed_toplevel(root):
    try:
        holder = root.grab_current()
    except Exception:
        return None
    if holder is None or not _exists(holder):
        return None
    top = _toplevel(holder)
    if top is None or not _exists(top):
        return None
    return top


def _foreground_is_app(root, candidates):
    """True/False on real Windows Tk windows, None when it cannot be known."""
    if os.name != "nt" or not isinstance(root, tk.Misc):
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetForegroundWindow.restype = wintypes.HWND
        app_windows = set()
        app_roots = set()
        for widget in candidates:
            try:
                hwnd = int(widget.winfo_id())
            except Exception:
                continue
            if hwnd <= 0:
                continue
            root_hwnd = user32.GetAncestor(hwnd, 2) or hwnd
            app_windows.add(int(root_hwnd))
            owner_root = user32.GetAncestor(hwnd, 3) or root_hwnd
            app_roots.add(int(owner_root))
        if not app_windows:
            return None
        foreground = user32.GetForegroundWindow()
        if not foreground:
            return None
        if int(foreground) in app_windows:
            return True
        parent = user32.GetAncestor(foreground, 2)
        if parent and int(parent) in app_windows:
            return True
        owner = user32.GetAncestor(foreground, 3)
        return bool(owner and int(owner) in app_roots)
    except Exception:
        return None


def capture_window_state(root):
    """Sanitized structural snapshot: no titles, widget names or paths."""
    tops = []
    seen = set()
    stack = [root]
    while stack:
        widget = stack.pop()
        if widget is None or id(widget) in seen:
            continue
        seen.add(id(widget))
        try:
            if widget is root:
                is_top = True
            else:
                try:
                    is_top = widget.winfo_toplevel() is widget
                except Exception:
                    is_top = False
            if is_top:
                tops.append(widget)
            try:
                children = list(widget.winfo_children())
            except Exception:
                children = []
            stack.extend(reversed(children))
        except Exception:
            continue

    try:
        holder = root.grab_current()
    except Exception:
        holder = None
    grab_top = None
    if holder is not None and _exists(holder):
        grab_top = _toplevel(holder)
        if (
            grab_top is not None
            and _exists(grab_top)
            and not any(widget is grab_top for widget in tops)
        ):
            tops.append(grab_top)
    if grab_top is not None:
        grab = {
            "held": True,
            "is_toplevel": grab_top is holder,
            "state": _state(grab_top),
            "viewable": _viewable(grab_top),
        }
    else:
        grab = {"held": False}

    entries = []
    for widget in tops:
        if not _exists(widget):
            continue
        entries.append(
            {
                "kind": "root" if widget is root else "toplevel",
                "state": _state(widget),
                "viewable": _viewable(widget),
                "grab": widget is grab_top,
            }
        )

    try:
        focus = root.focus_get()
    except Exception:
        focus = None
    return {
        "root_state": _state(root) if _exists(root) else "missing",
        "toplevels": entries,
        "grab": grab,
        "focus_on_root": focus is root,
        "focus_in_grab": bool(
            focus is not None and grab_top is not None and _is_within(focus, grab_top)
        ),
    }


def _basename(filename):
    text = str(filename)
    return text.replace("\\", "/").rsplit("/", 1)[-1]


def capture_thread_stacks(frames=None):
    """Return only basename, function and line for each frame."""
    if frames is None:
        try:
            frames = sys._current_frames()
        except Exception:
            return []
    try:
        items = list(frames.items())
    except Exception:
        return []
    main_ident = getattr(threading.main_thread(), "ident", None)
    items.sort(key=lambda item: (0 if item[0] == main_ident else 1, str(item[0])))
    result = []
    for ident, frame in items:
        stack = []
        seen = set()
        current = frame
        while (
            current is not None
            and len(stack) < _MAX_STACK_FRAMES
            and id(current) not in seen
        ):
            seen.add(id(current))
            try:
                code = getattr(current, "f_code", None)
                filename = _basename(getattr(code, "co_filename", ""))
                function = str(getattr(code, "co_name", ""))
                line = int(getattr(current, "f_lineno", 0) or 0)
            except Exception:
                break
            stack.append({"file": filename, "function": function, "line": line})
            try:
                current = getattr(current, "f_back", None)
            except Exception:
                break
        result.append(
            {"thread_id": ident if isinstance(ident, int) else 0, "stack": stack}
        )
    return result


def _utc_stamp():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class HealthMonitor:
    """Daemon stall watcher; never calls into Tk."""

    def __init__(
        self,
        log_path,
        *,
        threshold=STALL_THRESHOLD_SECONDS,
        check_interval=HEALTH_CHECK_INTERVAL_SECONDS,
        max_bytes=HEALTH_LOG_MAX_BYTES,
        clock=None,
        frames=None,
    ):
        self.log_path = os.fspath(log_path)
        self.threshold = float(threshold)
        self.check_interval = float(check_interval)
        self.max_bytes = int(max_bytes)
        self._clock = clock
        self._frames = frames
        self._lock = threading.RLock()
        self._log_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None
        self._last_beat = None
        self._state = None
        self._stall_logged = False
        self._stall_since = None
        self._stall_beat = None
        self._closed = False

    def _now(self):
        return (self._clock or time.monotonic)()

    def _current_frames(self):
        return (self._frames or sys._current_frames)()

    def start(self):
        with self._lock:
            if self._closed or self._thread is not None:
                return self
            thread = threading.Thread(
                target=self._run, name="window-health-monitor", daemon=True
            )
            self._thread = thread
            thread.start()
        return self

    def beat(self, state=None, now=None):
        timestamp = self._now() if now is None else now
        with self._lock:
            if self._closed:
                return
            self._last_beat = timestamp
            if state is not None:
                self._state = copy.deepcopy(state)

    def record_state(self, state):
        with self._lock:
            if not self._closed:
                self._state = copy.deepcopy(state)

    def _snapshot(self):
        with self._lock:
            return copy.deepcopy(self._state)

    def _record(self, event, state, **fields):
        state = state if isinstance(state, dict) else {}
        grab = state.get("grab")
        grab = copy.deepcopy(grab) if isinstance(grab, dict) else {"held": False}
        record = {
            "time": _utc_stamp(),
            "event": event,
            "window": copy.deepcopy(state),
            "grab": grab,
        }
        record.update(fields)
        return record

    def log_ui_recovery(
        self, *, trigger, restored, lifted, focused, state=None
    ):
        with self._lock:
            if self._closed:
                return None
        safe_trigger = "Map" if trigger == "Map" else "FocusIn"
        snapshot = state if state is not None else self._snapshot()
        record = self._record(
            "window_recovery",
            snapshot,
            trigger=safe_trigger,
            restored=int(restored),
            lifted=bool(lifted),
            focused=bool(focused),
            threads=capture_thread_stacks(self._current_frames()),
        )
        self._append(record)
        return record

    def _append(self, record):
        try:
            data = (
                json.dumps(record, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
                + "\n"
            ).encode("ascii")
            with self._log_lock:
                directory = os.path.dirname(self.log_path)
                if directory:
                    os.makedirs(directory, exist_ok=True)
                existing = b""
                try:
                    if os.path.exists(self.log_path):
                        with open(self.log_path, "rb") as handle:
                            existing = handle.read()
                except OSError:
                    existing = b""
                if len(data) > self.max_bytes:
                    data = data[-self.max_bytes :]
                if len(existing) + len(data) > self.max_bytes:
                    keep = max(0, self.max_bytes - len(data))
                    tail = existing[-keep:] if keep else b""
                    if keep and len(existing) > keep:
                        newline = tail.find(b"\n")
                        if newline != -1:
                            tail = tail[newline + 1 :]
                    with open(self.log_path, "wb") as handle:
                        if tail:
                            handle.write(tail)
                        handle.write(data)
                else:
                    with open(self.log_path, "ab") as handle:
                        handle.write(data)
            return True
        except Exception:
            return False

    def _check_once(self, now=None):
        timestamp = self._now() if now is None else now
        with self._lock:
            if self._closed or self._last_beat is None:
                return None
            last = self._last_beat
            elapsed = timestamp - last
            if elapsed > self.threshold and not self._stall_logged:
                self._stall_logged = True
                self._stall_since = last
                self._stall_beat = last
                state = copy.deepcopy(self._state)
                action = "stall"
                stall_elapsed = elapsed
            elif self._stall_logged and last > self._stall_beat:
                stall_seconds = max(self.threshold, last - self._stall_since)
                self._stall_logged = False
                self._stall_since = None
                self._stall_beat = None
                state = copy.deepcopy(self._state)
                action = "recovery"
            else:
                return None

        threads = capture_thread_stacks(self._current_frames())
        if action == "stall":
            record = self._record(
                "stall",
                state,
                elapsed_seconds=round(stall_elapsed, 3),
                threshold_seconds=self.threshold,
                threads=threads,
            )
        else:
            record = self._record(
                "recovery",
                state,
                stall_seconds=round(stall_seconds, 3),
                reason="heartbeat_resumed",
                threads=threads,
            )
        self._append(record)
        return record

    def _run(self):
        while not self._stop_event.is_set():
            try:
                self._check_once()
            except Exception:
                pass
            self._stop_event.wait(self.check_interval)

    def shutdown(self, timeout=1.0):
        with self._lock:
            self._closed = True
            self._stop_event.set()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        return not (thread is not None and thread.is_alive())


class WindowRecovery:
    """Additive FocusIn/Map hooks with debounce; never grabs or releases."""

    def __init__(
        self,
        root,
        *,
        monitor=None,
        debounce_ms=RECOVERY_DEBOUNCE_MS,
        schedule=None,
        cancel=None,
    ):
        self.root = root
        self.monitor = monitor
        self.debounce_ms = int(debounce_ms)
        self._schedule = schedule or root.after
        self._cancel = cancel or root.after_cancel
        self._pending = None
        self._pending_trigger = "FocusIn"
        self._stopped = False
        self._recovering = False
        self._bindings = []
        self._bind()

    def _bind(self):
        for sequence, handler in (
            ("<FocusIn>", self._on_focus_in),
            ("<Map>", self._on_map),
        ):
            try:
                funcid = self.root.bind(sequence, handler, add="+")
            except Exception:
                funcid = None
            self._bindings.append((sequence, funcid))

    def _on_focus_in(self, event=None):
        self._queue("FocusIn")
        return None

    def _on_map(self, event=None):
        widget = getattr(event, "widget", None) if event is not None else None
        if widget is not None and widget is not self.root:
            return None
        self._queue("Map")
        return None

    def _queue(self, trigger):
        if self._stopped or self._recovering:
            return
        self._pending_trigger = trigger
        if self._pending is not None:
            return
        try:
            self._pending = self._schedule(self.debounce_ms, self._on_debounce)
        except Exception:
            self._pending = None

    def _on_debounce(self):
        self._pending = None
        if self._stopped:
            return
        self.recover(self._pending_trigger)

    def recover(self, trigger="FocusIn"):
        if self._stopped or self._recovering:
            return None
        try:
            if not _exists(self.root):
                return None
        except Exception:
            return None
        self._recovering = True
        try:
            return self._recover(trigger)
        except Exception:
            return None
        finally:
            self._recovering = False

    def _recover(self, trigger):
        safe_trigger = "Map" if trigger == "Map" else "FocusIn"
        modal = grabbed_toplevel(self.root)
        if modal is None:
            return None
        chain = _owner_chain(self.root, modal)
        if not chain:
            return None

        try:
            focus = self.root.focus_get()
        except Exception:
            focus = None
        foreground = _foreground_is_app(self.root, [self.root] + chain)
        if foreground is False:
            return None
        if foreground is None:
            if not _is_app_widget(focus, self.root):
                return None
        elif focus is not None and not _is_app_widget(focus, self.root):
            return None

        restored = []
        root_restored = False
        modal_was_hidden = False
        for window in chain:
            if not _exists(window):
                continue
            hidden = _state(window) in _HIDDEN_STATES
            if window is modal:
                modal_was_hidden = hidden
            if not hidden:
                continue
            try:
                window.deiconify()
            except Exception:
                continue
            restored.append(window)
            if window is self.root:
                root_restored = True

        if not _exists(modal):
            return None
        try:
            focus_now = self.root.focus_get()
        except Exception:
            focus_now = None
        focus_inside = focus_now is not None and _is_within(focus_now, modal)
        need_focus = modal_was_hidden or not focus_inside
        lifted = False
        focused = False
        if need_focus and _state(modal) not in _HIDDEN_STATES:
            try:
                modal.lift()
                lifted = True
            except Exception:
                pass
            try:
                modal.focus_set()
                focused = True
            except Exception:
                pass

        if not (restored or lifted or focused):
            return None
        state = capture_window_state(self.root)
        self._report(safe_trigger, len(restored), lifted, focused, state)
        return {
            "trigger": safe_trigger,
            "restored": len(restored),
            "root_restored": root_restored,
            "modal_restored": modal_was_hidden
            and any(window is modal for window in restored),
            "lifted": lifted,
            "focused": focused,
        }

    def _report(self, trigger, restored, lifted, focused, state):
        if self.monitor is None:
            return
        try:
            record_state = getattr(self.monitor, "record_state", None)
            if callable(record_state):
                record_state(state)
        except Exception:
            pass
        try:
            log_recovery = getattr(self.monitor, "log_ui_recovery", None)
            if callable(log_recovery):
                log_recovery(
                    trigger=trigger,
                    restored=restored,
                    lifted=lifted,
                    focused=focused,
                    state=state,
                )
        except Exception:
            pass

    def close(self):
        if self._stopped:
            return
        self._stopped = True
        pending = self._pending
        self._pending = None
        if pending is not None:
            try:
                self._cancel(pending)
            except Exception:
                pass
        for sequence, funcid in self._bindings:
            if not funcid:
                continue
            try:
                self.root.unbind(sequence, funcid)
            except Exception:
                pass
        self._bindings = []


class WindowHealth:
    """Tk heartbeat plus window recovery; shutdown is safe from the Tk thread."""

    def __init__(
        self,
        root,
        monitor,
        *,
        debounce_ms=RECOVERY_DEBOUNCE_MS,
        heartbeat_ms=HEARTBEAT_INTERVAL_MS,
        schedule=None,
        cancel=None,
    ):
        self.root = root
        self.monitor = monitor
        self.heartbeat_ms = int(heartbeat_ms)
        self._schedule = schedule or root.after
        self._cancel = cancel or root.after_cancel
        self._heartbeat_id = None
        self._stopped = False
        self._guard = {
            "last_good": None, "bad": 0, "minimized": False,
            "abnormal": False, "pending": False, "last_repair": None,
            "throttled": False,
        }
        self._watch_id = None
        self._followup_id = None
        self._armed = False
        self._hits = 0
        self._unmap_binding = None
        self._map_binding = None
        self._active_windows = {}
        self._toplevel_bindings = {}
        self.recovery = WindowRecovery(
            root,
            monitor=monitor,
            debounce_ms=debounce_ms,
            schedule=self._schedule,
            cancel=self._cancel,
        )
        if os.name == "nt":
            try:
                self._unmap_binding = root.bind(
                    "<Unmap>", self._on_unmap, add="+"
                )
            except Exception as exc:
                self._guard_log(
                    _state(root),
                    result="error",
                    error=type(exc).__name__,
                )
            try:
                self._map_binding = root.bind("<Map>", self._on_map, add="+")
            except Exception as exc:
                self._guard_log(
                    _state(root),
                    result="error",
                    error=type(exc).__name__,
                )
        self._beat()

    def _beat(self):
        if self._stopped:
            return
        try:
            state = capture_window_state(self.root)
        except Exception:
            state = None
        try:
            self.monitor.beat(state)
        except Exception:
            pass
        if os.name == "nt":
            try:
                self._sync_watched_windows()
            except Exception as exc:
                self._guard_log(
                    _state(self.root),
                    result="error",
                    error=type(exc).__name__,
                )
        try:
            try:
                self._guard_window()
            except Exception as exc:
                self._guard_log(
                    _state(self.root),
                    grab_held=grabbed_toplevel(self.root) is not None,
                    result="error", error=type(exc).__name__,
                )
        finally:
            try:
                self._heartbeat_id = self._schedule(self.heartbeat_ms, self._beat)
            except Exception:
                self._heartbeat_id = None

    def _guard_log(self, tk_state, **fields):
        append = getattr(self.monitor, "_append", None)
        if not callable(append):
            return
        record = {
            "time": _utc_stamp(), "event": "window_guard", "pid": os.getpid(),
            "tk_state": tk_state, "rect": None, "grab_held": False,
            "minimized": False, "restored": False, "abnormal": False,
            "repair_requested": False, "result": None, "error": None,
        }
        fields["rect"] = list(fields["rect"]) if fields.get("rect") is not None else None
        record.update(fields)
        append(record)

    def _cancel_after(self, pending):
        if pending is None:
            return
        try:
            self._cancel(pending)
        except Exception as exc:
            self._guard_log(
                _state(self.root),
                result="error",
                error=type(exc).__name__,
            )

    def _cancel_watch(self):
        watch_id = self._watch_id
        self._watch_id = None
        self._cancel_after(watch_id)

    def _cancel_followup(self):
        followup_id = self._followup_id
        self._followup_id = None
        self._cancel_after(followup_id)

    def _is_owned_transient(self, window):
        if window is None or window is self.root or not _exists(window):
            return False
        owner = _transient_owner(self.root, window)
        return owner is not None and _is_app_widget(owner, self.root)

    def _mark_active(self, window):
        if self._is_owned_transient(window):
            self._active_windows[id(window)] = window

    def _unmark_active(self, window):
        if self._active_windows.get(id(window)) is window:
            del self._active_windows[id(window)]

    def _track_toplevel_events(self, window):
        key = id(window)
        entry = self._toplevel_bindings.get(key)
        if entry is not None and entry[0] is window:
            return
        bind = getattr(window, "bind", None)
        if not callable(bind):
            return
        map_id = unmap_id = None
        try:
            map_id = bind("<Map>", self._on_toplevel_map, add="+")
            unmap_id = bind("<Unmap>", self._on_toplevel_unmap, add="+")
        except Exception as exc:
            if map_id or unmap_id:
                self._toplevel_bindings[key] = (window, map_id, unmap_id)
            self._guard_log(
                _state(window),
                result="error",
                error=type(exc).__name__,
            )
            return
        self._toplevel_bindings[key] = (window, map_id, unmap_id)

    def _sync_watched_windows(self):
        if self._stopped or not _exists(self.root):
            return
        root_hidden = _state(self.root) in _HIDDEN_STATES or not _viewable(self.root)
        current = _owned_transient_toplevels(self.root)
        current_ids = set()
        for window in current:
            key = id(window)
            current_ids.add(key)
            self._track_toplevel_events(window)
            state = _state(window)
            if state != "withdrawn" and (
                _viewable(window)
                or (root_hidden and state in ("normal", "zoomed"))
            ):
                self._mark_active(window)
        for key, window in list(self._active_windows.items()):
            if not _exists(window) or key not in current_ids:
                del self._active_windows[key]
        for key, entry in list(self._toplevel_bindings.items()):
            if not _exists(entry[0]):
                del self._toplevel_bindings[key]

    def _candidate_windows(self, modal):
        windows = [
            window for window in _owned_transient_toplevels(self.root)
            if _exists(window)
        ]
        if modal is not None:
            for window in _owner_chain(self.root, modal):
                if window is self.root or not _exists(window):
                    continue
                if not any(window is existing for existing in windows):
                    windows.append(window)
        return windows

    def _hidden_active_windows(self):
        hidden = []
        for key, window in list(self._active_windows.items()):
            if not _exists(window):
                del self._active_windows[key]
                continue
            if _state(window) in _HIDDEN_STATES or not _viewable(window):
                hidden.append(window)
        hidden.sort(key=lambda window: len(_owner_chain(self.root, window)))
        return hidden

    def _on_toplevel_map(self, event=None):
        if self._stopped:
            return
        window = getattr(event, "widget", None)
        if window is None or window is self.root:
            return
        if _state(window) != "withdrawn":
            self._mark_active(window)

    def _on_toplevel_unmap(self, event=None):
        if self._stopped:
            return
        window = getattr(event, "widget", None)
        if window is None or window is self.root:
            return
        if _state(self.root) in _HIDDEN_STATES or not _viewable(self.root):
            return
        if _state(window) in _HIDDEN_STATES:
            self._unmark_active(window)

    def _unbind_toplevel(self, window, map_id, unmap_id):
        unbind = getattr(window, "unbind", None)
        if not callable(unbind):
            return
        for sequence, funcid in (("<Map>", map_id), ("<Unmap>", unmap_id)):
            if not funcid:
                continue
            try:
                unbind(sequence, funcid)
            except Exception as exc:
                self._guard_log(
                    _state(window),
                    result="error",
                    error=type(exc).__name__,
                )

    def _on_map(self, event=None):
        widget = getattr(event, "widget", None)
        if widget is not None and widget is not self.root:
            return
        if self._stopped:
            return
        self._cancel_watch()
        self._armed = False
        self._hits = 0
        if os.name == "nt":
            try:
                self._sync_watched_windows()
            except Exception as exc:
                self._guard_log(
                    _state(self.root),
                    result="error",
                    error=type(exc).__name__,
                )

    def _on_unmap(self, event=None):
        if self._stopped:
            return
        if getattr(event, "widget", None) is not self.root:
            return
        self._cancel_followup()
        self._armed = False
        self._hits = 0
        if os.name == "nt":
            try:
                self._sync_watched_windows()
            except Exception as exc:
                self._guard_log(
                    _state(self.root),
                    result="error",
                    error=type(exc).__name__,
                )
        if self._watch_id is None:
            self._schedule_watch(_TASKBAR_POLL_MS)

    def _schedule_watch(self, ms):
        if self._stopped or self._watch_id is not None:
            return
        try:
            self._watch_id = self._schedule(ms, self._watch_tick)
        except Exception as exc:
            self._watch_id = None
            self._guard_log(
                _state(self.root),
                result="error",
                error=type(exc).__name__,
            )

    def _watch_tick(self):
        self._watch_id = None
        if self._stopped:
            return
        try:
            self._watch_step()
        except Exception as exc:
            self._armed = False
            self._hits = 0
            self._guard_log(
                _state(self.root),
                grab_held=grabbed_toplevel(self.root) is not None,
                result="error",
                error=type(exc).__name__,
            )

    def _watch_step(self):
        self._sync_watched_windows()
        if not _exists(self.root) or _state(self.root) != "iconic":
            self._armed = False
            self._hits = 0
            return
        _, _, user32 = _win_guard_api()
        hwnd = int(self.root.winfo_id())
        root_hwnd = int(user32.GetAncestor(hwnd, 2) or hwnd)
        if not (user32.IsIconic(root_hwnd) and user32.IsWindowVisible(root_hwnd)):
            self._armed = False
            self._hits = 0
            return
        modal = grabbed_toplevel(self.root)
        candidates = [self.root] + self._candidate_windows(modal)
        foreground = _foreground_is_app(self.root, candidates)
        if foreground is False:
            self._armed = True
            self._hits = 0
        elif foreground is True and self._armed:
            self._hits += 1
            if self._hits >= 2:
                self._armed = False
                self._hits = 0
                self._restore_taskbar(modal)
                return
        else:
            self._hits = 0
        self._schedule_watch(_TASKBAR_POLL_MS)

    def _restore_taskbar(self, modal):
        if not _exists(self.root) or _state(self.root) != "iconic":
            return
        try:
            self.root.deiconify()
        except Exception as exc:
            self._guard_log(
                _state(self.root),
                grab_held=modal is not None,
                result="error",
                error=type(exc).__name__,
            )
            return
        self._guard_log(
            _state(self.root),
            grab_held=modal is not None,
            minimized=True,
            repair_requested=True,
            result="requested",
            error=None,
        )
        self.recovery.recover("Map")
        if self._followup_id is not None:
            return
        try:
            self._followup_id = self._schedule(
                _TASKBAR_FOLLOWUP_MS, self._watch_followup
            )
        except Exception as exc:
            self._followup_id = None
            self._guard_log(
                _state(self.root),
                grab_held=modal is not None,
                result="error",
                error=type(exc).__name__,
            )

    def _watch_followup(self):
        self._followup_id = None
        if self._stopped:
            return
        try:
            if not _exists(self.root):
                return
            root_state = _state(self.root)
            root_restored = (
                root_state in ("normal", "zoomed") and _viewable(self.root)
            )
            modal = grabbed_toplevel(self.root)
            hidden = self._hidden_active_windows()
            candidates = [self.root] + self._candidate_windows(modal)
            foreground = _foreground_is_app(self.root, candidates)
            if root_restored and hidden and foreground is True:
                for window in hidden:
                    window.deiconify()
                self.recovery.recover("Map")
                if modal is not None and _exists(modal):
                    modal.lift()
                modal = grabbed_toplevel(self.root)
                hidden = self._hidden_active_windows()
            root_state = _state(self.root)
            root_restored = (
                root_state in ("normal", "zoomed") and _viewable(self.root)
            )
            ok = (
                root_restored
                and not hidden
                and (modal is None or _viewable(modal))
            )
            self._guard_log(
                _state(self.root),
                grab_held=modal is not None,
                minimized=not ok,
                restored=ok,
                result="confirmed" if ok else "error",
                error=None if ok else "followup_unconfirmed",
            )
        except Exception as exc:
            self._guard_log(
                _state(self.root),
                result="error",
                error=type(exc).__name__,
            )

    def _guard_fallback_geometry(self):
        sw = max(800, int(self.root.winfo_screenwidth()))
        sh = max(600, int(self.root.winfo_screenheight()))
        w = min(800, sw - 80)
        h = min(600, sh - 120)
        return "%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2), max(0, (sh - h) // 2))

    def _guard_window(self):
        if os.name != "nt" or not isinstance(self.root, tk.Misc) or not _exists(self.root):
            return
        g = self._guard
        grab = grabbed_toplevel(self.root) is not None
        tk_state = _state(self.root)
        tk_ok = tk_state == "normal" and _viewable(self.root)
        try:
            hwnd = int(self.root.winfo_id())
        except Exception as exc:
            self._guard_log(tk_state, grab_held=grab, result="error", error=type(exc).__name__)
            return
        if hwnd <= 0:
            return
        ctypes, wintypes, user32 = _win_guard_api()
        root_hwnd = int(user32.GetAncestor(hwnd, 2) or hwnd)
        rect = wintypes.RECT()
        if not user32.GetWindowRect(root_hwnd, ctypes.byref(rect)):
            self._guard_log(tk_state, grab_held=grab, result="error",
                            error="GetWindowRect:%d" % ctypes.get_last_error())
            return
        bounds = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        iconic = bool(user32.IsIconic(root_hwnd))
        visible = bool(user32.IsWindowVisible(root_hwnd))
        zoomed = bool(user32.IsZoomed(root_hwnd))
        on_monitor = bool(user32.MonitorFromRect(ctypes.byref(rect), 0))
        offscreen = (bounds[0] <= _GUARD_OFFSCREEN and bounds[1] <= _GUARD_OFFSCREEN
                     and not on_monitor)
        abnormal = bool(tk_ok and visible and not iconic and not zoomed and offscreen)
        minimized = bool(iconic or not visible or tk_state in _HIDDEN_STATES)
        normal = bool(tk_ok and visible and not iconic and not zoomed
                      and on_monitor and not offscreen)
        prev_min, prev_abn = g["minimized"], g["abnormal"]
        restored = bool(prev_min and not minimized)
        changed = prev_min != minimized or prev_abn != abnormal
        if normal:
            try:
                geom = str(self.root.geometry())
            except Exception as exc:
                self._guard_log(tk_state, rect=bounds, grab_held=grab,
                                minimized=minimized, restored=restored,
                                abnormal=abnormal, result="error",
                                error=type(exc).__name__)
            else:
                if geom:
                    g["last_good"] = geom
        result = error = None
        requested = False
        if g["pending"]:
            if normal:
                result = "confirmed"
            if normal or not abnormal:
                g["pending"], g["throttled"], g["last_repair"] = False, False, None
        if abnormal:
            g["bad"] += 1
            if g["bad"] >= 2:
                now = time.monotonic()
                last = g["last_repair"]
                if last is None or now - last >= _GUARD_COOLDOWN:
                    geom = g["last_good"] or self._guard_fallback_geometry()
                    g["last_repair"], g["pending"], g["throttled"] = now, True, False
                    requested, result = True, "requested"
                    try:
                        self.root.geometry(geom)
                    except Exception as exc:
                        g["pending"], result, error = False, "error", type(exc).__name__
                elif not g["throttled"]:
                    g["throttled"], result = True, "throttled"
        else:
            g["bad"] = 0
        if result is None and changed:
            result = ("restored" if restored else "minimized" if minimized
                      else "abnormal" if abnormal else "normal")
        g["minimized"], g["abnormal"] = minimized, abnormal
        if result is not None:
            self._guard_log(tk_state, rect=bounds, grab_held=grab,
                            minimized=minimized, restored=restored,
                            abnormal=abnormal, repair_requested=requested,
                            result=result, error=error)

    def shutdown(self):
        if self._stopped:
            return
        self._stopped = True
        heartbeat_id = self._heartbeat_id
        self._heartbeat_id = None
        self._cancel_after(heartbeat_id)
        self._cancel_watch()
        self._cancel_followup()
        self._armed = False
        self._hits = 0
        bindings = (
            ("<Unmap>", self._unmap_binding),
            ("<Map>", self._map_binding),
        )
        self._unmap_binding = None
        self._map_binding = None
        for sequence, binding in bindings:
            if not binding:
                continue
            try:
                self.root.unbind(sequence, binding)
            except Exception as exc:
                self._guard_log(
                    _state(self.root),
                    result="error",
                    error=type(exc).__name__,
                )
        for _, (window, map_id, unmap_id) in list(
            self._toplevel_bindings.items()
        ):
            self._unbind_toplevel(window, map_id, unmap_id)
        self._toplevel_bindings.clear()
        self._active_windows.clear()
        try:
            self.recovery.close()
        except Exception:
            pass
        try:
            self.monitor.shutdown()
        except Exception:
            pass


def install(
    root,
    log_path=None,
    *,
    monitor=None,
    debounce_ms=RECOVERY_DEBOUNCE_MS,
    heartbeat_ms=HEARTBEAT_INTERVAL_MS,
    schedule=None,
    cancel=None,
    threshold=STALL_THRESHOLD_SECONDS,
    check_interval=HEALTH_CHECK_INTERVAL_SECONDS,
    max_bytes=HEALTH_LOG_MAX_BYTES,
    clock=None,
    frames=None,
):
    if monitor is None:
        monitor = HealthMonitor(
            log_path if log_path is not None else default_log_path(),
            threshold=threshold,
            check_interval=check_interval,
            max_bytes=max_bytes,
            clock=clock,
            frames=frames,
        )
        monitor.start()
    return WindowHealth(
        root,
        monitor,
        debounce_ms=debounce_ms,
        heartbeat_ms=heartbeat_ms,
        schedule=schedule,
        cancel=cancel,
    )
