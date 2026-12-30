"""Loopback source-import receiver for the browser extension.

The HTTP server only validates the fixed protocol and queues work.  Callbacks
that touch Tk, the job library or ``search_import`` are run exclusively by
``SearchReceiver.pump`` on the Tk main thread.
"""
import http.server
import json
import logging
import queue
import re
import secrets
import sys
import threading
import time
from pathlib import Path

import search_log
from search_sites import PROTOCOLS, valid_id

HOST = "127.0.0.1"
DEFAULT_PORT = 47631
MAX_BODY_BYTES = 1_000_000
TOKEN_TTL = 300.0
START_CONFIRM_TIMEOUT = 20.0
ITEM_TIMEOUT = 8.0
ALLOWED_STATUSES = frozenset(
    {"added", "updated", "existing", "archived", "deleted", "partial"})
EVENT_CODES = search_log.EVENT_CODES
ALLOWED_EVENT_CODES = search_log.EVENT_CODE_SET

WAKE_SCHEME = "jph-import"
WAKE_URL = "jph-import://open"
PROTOCOL_KEY = r"Software\Classes\jph-import"
OPEN_KEY = PROTOCOL_KEY + r"\shell\open"
SHELL_KEY = PROTOCOL_KEY + r"\shell"
COMMAND_KEY = OPEN_KEY + r"\command"
PROTOCOL_DESCRIPTION = "URL:jph-import Protocol"

_ORIGIN_RE = re.compile(r"chrome-extension://[a-p]{32}\Z")
_TOKEN_RE = re.compile(r"[0-9a-f]{64}\Z")
_ITEM_KEYS = ("id", "title", "company", "location", "body", "closed", "easyApply")
_ROUTES = ("/search/start", "/search/item", "/search/end", "/search/event")


def _fail(error):
    return {"ok": False, "error": error}


def _warn_safe(message):
    logging.warning(message)


# ---------------------------------------------------------------------------
# Optional Windows current-user wake protocol (jph-import://open)
# ---------------------------------------------------------------------------

class WakeProtocolError(RuntimeError):
    """The current-user wake protocol could not be read or changed safely."""


class _WinRegistryStore:
    """Small HKCU-only wrapper, kept behind an injectable store for tests."""

    def __init__(self):
        import winreg
        self._winreg = winreg

    def key_exists(self, path):
        w = self._winreg
        try:
            handle = w.OpenKey(w.HKEY_CURRENT_USER, path, 0, w.KEY_READ)
        except FileNotFoundError:
            return False
        try:
            return True
        finally:
            w.CloseKey(handle)

    def get_value(self, path, name):
        w = self._winreg
        try:
            handle = w.OpenKey(w.HKEY_CURRENT_USER, path, 0, w.KEY_READ)
        except FileNotFoundError:
            return None
        try:
            try:
                value, kind = w.QueryValueEx(handle, name)
            except FileNotFoundError:
                return None
            if kind != w.REG_SZ or not isinstance(value, str):
                return None
            return value
        finally:
            w.CloseKey(handle)

    def set_value(self, path, name, value):
        w = self._winreg
        handle = w.CreateKeyEx(w.HKEY_CURRENT_USER, path, 0, w.KEY_WRITE)
        try:
            w.SetValueEx(handle, name, 0, w.REG_SZ, value)
        finally:
            w.CloseKey(handle)

    def delete_key(self, path):
        w = self._winreg
        w.DeleteKey(w.HKEY_CURRENT_USER, path)


def default_pythonw():
    """Return the pythonw.exe next to the running interpreter."""
    text = str(sys.executable or "").strip()
    if not text:
        return Path("pythonw.exe")
    exe = Path(text)
    if exe.name.lower() == "pythonw.exe":
        return exe
    return exe.with_name("pythonw.exe")


def wake_command(pythonw=None, app_path=None):
    """Fixed command: pythonw + app.py, never a URL and never extra arguments."""
    py = Path(pythonw) if pythonw is not None else default_pythonw()
    app = Path(app_path) if app_path is not None else Path(__file__).resolve().with_name("app.py")
    try:
        py = py.expanduser().resolve()
    except (OSError, RuntimeError):
        py = py.absolute()
    try:
        app = app.expanduser().resolve()
    except (OSError, RuntimeError):
        app = app.absolute()
    return f'"{py}" "{app}"'


def _store_or_default(registry):
    if registry is not None:
        return registry
    return _WinRegistryStore()


def _status_with(store, expected):
    if not store.key_exists(PROTOCOL_KEY):
        return "disabled"
    description = store.get_value(PROTOCOL_KEY, "")
    marker = store.get_value(PROTOCOL_KEY, "URL Protocol")
    command = store.get_value(COMMAND_KEY, "")
    if (description == PROTOCOL_DESCRIPTION and marker == ""
            and command == expected):
        return "enabled"
    return "other"


def wake_protocol_status(registry=None, *, pythonw=None, app_path=None):
    """Return disabled / enabled / other / unsupported without writing."""
    try:
        store = _store_or_default(registry)
    except ImportError:
        return "unsupported"
    expected = wake_command(pythonw=pythonw, app_path=app_path)
    try:
        return _status_with(store, expected)
    except OSError as exc:
        raise WakeProtocolError("Cannot read user launch protocol settings.") from exc


def enable_wake_protocol(registry=None, *, pythonw=None, app_path=None):
    """Manually register HKCU\\Software\\Classes\\jph-import, never overwriting."""
    try:
        store = _store_or_default(registry)
    except ImportError as exc:
        raise WakeProtocolError("Windows user protocol registration unsupported.") from exc
    expected = wake_command(pythonw=pythonw, app_path=app_path)
    try:
        current = _status_with(store, expected)
    except OSError as exc:
        raise WakeProtocolError("Cannot read user launch protocol settings.") from exc
    if current == "enabled":
        return "enabled"
    if current == "other":
        raise WakeProtocolError("Another jph-import handler exists. Not overwritten.")
    try:
        store.set_value(PROTOCOL_KEY, "", PROTOCOL_DESCRIPTION)
        store.set_value(PROTOCOL_KEY, "URL Protocol", "")
        store.set_value(COMMAND_KEY, "", expected)
    except OSError as exc:
        # The tree did not exist before this attempt, so removing only our own
        # fixed keys cannot disturb another handler.
        for path in (COMMAND_KEY, OPEN_KEY, SHELL_KEY, PROTOCOL_KEY):
            try:
                store.delete_key(path)
            except OSError:
                pass
        raise WakeProtocolError("Cannot register protocol for current user.") from exc
    return "enabled"


def disable_wake_protocol(registry=None, *, pythonw=None, app_path=None):
    """Manually remove only our own HKCU wake registration."""
    try:
        store = _store_or_default(registry)
    except ImportError as exc:
        raise WakeProtocolError("Windows user protocol registration unsupported.") from exc
    expected = wake_command(pythonw=pythonw, app_path=app_path)
    try:
        current = _status_with(store, expected)
    except OSError as exc:
        raise WakeProtocolError("Cannot read user launch protocol settings.") from exc
    if current == "disabled":
        return "disabled"
    if current == "other":
        raise WakeProtocolError("Another jph-import handler exists. Unchanged.")
    try:
        for path in (COMMAND_KEY, OPEN_KEY, SHELL_KEY, PROTOCOL_KEY):
            try:
                store.delete_key(path)
            except FileNotFoundError:
                continue
    except OSError as exc:
        raise WakeProtocolError("Cannot remove protocol. Other handlers unchanged.") from exc
    return "disabled"


# ---------------------------------------------------------------------------
# Tk-thread helpers
# ---------------------------------------------------------------------------

def _restore_owner_window(top):
    """Restore and raise an owner window so a modal prompt is never hidden."""
    if top is None:
        return
    state = None
    try:
        state = top.state()
    except Exception:
        state = None
    if state in (None, "", "iconic", "withdrawn"):
        try:
            top.deiconify()
        except Exception:
            pass
        try:
            top.state("normal")
        except Exception:
            pass
    try:
        top.lift()
    except Exception:
        pass


_permission_dialog_active = False


def ask_permission_dialog(parent, origin, timeout_seconds=START_CONFIRM_TIMEOUT):
    """Ask on the Tk thread whether this extension may import for this launch."""
    global _permission_dialog_active
    try:
        import tkinter as tk
    except Exception:
        return False
    if _permission_dialog_active:
        return False
    _permission_dialog_active = True
    try:
        state = {"open": True, "allowed": False}
        timers = {"timeout": None, "tick": None}
        top = None
        try:
            top = parent.winfo_toplevel()
        except Exception:
            top = None
        _restore_owner_window(top)
        try:
            win = tk.Toplevel(parent)
        except Exception:
            return False
        win.title("Browser import · Approve extension")
        win.resizable(False, False)
        if top is not win:
            try:
                win.transient(top)
            except Exception:
                pass

        frame = tk.Frame(win, padx=22, pady=18, bg="#f5f7fa")
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text="Allow this extension to import jobs until the app closes?",
                 font=("Microsoft YaHei UI", 12, "bold"), bg="#f5f7fa", fg="#143247",
                 anchor="w", justify="left").pack(fill="x")
        tk.Label(frame, text=origin, font=("Consolas", 10), bg="#f5f7fa", fg="#006957",
                 anchor="w").pack(fill="x", pady=(6, 10))
        tk.Label(frame, text=("The extension can send one search result at a time. \n"
                              "No further prompts for this origin during this run. Local requests only. No automatic pagination.\n"
                              "Sessions expire at completion, timeout or exit."),
                 justify="left", bg="#f5f7fa", fg="#143247",
                 font=("Microsoft YaHei UI", 10), wraplength=470).pack(fill="x")
        countdown = tk.StringVar(value="")
        tk.Label(frame, textvariable=countdown, bg="#f5f7fa", fg="#8a3b12",
                 font=("Microsoft YaHei UI", 10), anchor="w").pack(fill="x", pady=(10, 4))
        row = tk.Frame(frame, bg="#f5f7fa")
        row.pack(fill="x", pady=(8, 0))

        def close(allowed):
            if not state["open"]:
                return
            state["open"] = False
            state["allowed"] = bool(allowed)
            for key in ("timeout", "tick"):
                timer_id = timers.get(key)
                timers[key] = None
                if timer_id is not None:
                    try:
                        win.after_cancel(timer_id)
                    except Exception:
                        pass
            try:
                win.destroy()
            except Exception:
                state["allowed"] = False

        allow_button = tk.Button(
            row, text="Allow this run", command=lambda: close(True), bg="#007666",
            fg="white", relief="flat", font=("Microsoft YaHei UI", 10),
            activebackground="#005a4d", padx=14, pady=5, cursor="hand2")
        allow_button.pack(side="right", padx=(8, 0))
        tk.Button(
            row, text="Deny", command=lambda: close(False), bg="white", fg="#143247",
            relief="flat", font=("Microsoft YaHei UI", 10),
            activebackground="#c8e6e2", padx=14, pady=5, cursor="hand2").pack(side="right")
        win.protocol("WM_DELETE_WINDOW", lambda: close(False))

        def on_window_destroy(event):
            if event.widget is win:
                if state["open"]:
                    state["allowed"] = False
                state["open"] = False
                timers["timeout"] = None
                timers["tick"] = None

        win.bind("<Destroy>", on_window_destroy, add="+")

        try:
            timeout = max(0.1, float(timeout_seconds))
        except (TypeError, ValueError):
            timeout = START_CONFIRM_TIMEOUT
        deadline = time.monotonic() + timeout

        def timeout_now():
            timers["timeout"] = None
            if not state["open"]:
                return
            try:
                countdown.set("Approval timed out. Connection denied.")
            except Exception:
                pass
            close(False)

        def tick():
            if not state["open"]:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timeout_now()
                return
            try:
                countdown.set(
                    f"Respond within {max(1, int(remaining + 0.999))} seconds or the connection will be denied.")
            except Exception:
                pass
            try:
                timers["tick"] = win.after(200, tick)
            except Exception:
                timers["tick"] = None

        try:
            win.update_idletasks()
            if top is not None:
                try:
                    x = top.winfo_rootx() + max(0, (top.winfo_width() - win.winfo_reqwidth()) // 2)
                    y = top.winfo_rooty() + max(0, (top.winfo_height() - win.winfo_reqheight()) // 2)
                    win.geometry(f"+{x}+{y}")
                except Exception:
                    pass
            win.deiconify()
            win.lift()
            try:
                win.update_idletasks()
            except Exception:
                pass
            try:
                timers["timeout"] = win.after(
                    max(1, int(timeout * 1000)), timeout_now)
            except Exception:
                timers["timeout"] = None
            try:
                allow_button.focus_set()
            except Exception:
                pass
            tick()
            win.wait_window(win)
        except Exception:
            close(False)
        finally:
            if state["open"]:
                close(False)
        return bool(state["allowed"])
    finally:
        _permission_dialog_active = False


# ---------------------------------------------------------------------------
# HTTP receiver and Tk task queue
# ---------------------------------------------------------------------------

def _reject_constant(value):
    raise ValueError("invalid JSON constant")


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj


def _parse_json(raw):
    text = raw.decode("utf-8")
    return json.loads(text, object_pairs_hook=_unique_object,
                      parse_constant=_reject_constant)


def validate_item(data):
    """Validate and sanitize the fixed single-job item payload."""
    if not isinstance(data, dict):
        raise ValueError("item must be an object")
    if set(data) != set(_ITEM_KEYS):
        raise ValueError("unexpected item fields")
    if not isinstance(data["id"], str) or not data["id"].strip():
        raise ValueError("invalid id")
    for key in ("title", "company", "location", "body"):
        if not isinstance(data[key], str):
            raise ValueError("invalid text field")
    for key in ("closed", "easyApply"):
        if type(data[key]) is not bool:
            raise ValueError("invalid boolean field")
    return {key: data[key] for key in _ITEM_KEYS}


def validate_event(data, source="linkedin"):
    """Validate and sanitize the fixed four-field diagnostic event."""
    return search_log.validate_event(data, source)


def page_from_start(start):
    """Extension page convention: 1 + floor(start / 25)."""
    if type(start) is not int or start < 0:
        raise ValueError("invalid start")
    return 1 + start // 25


class _Task:
    def __init__(self, fn):
        self.fn = fn
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.cancelled = False
        self.started = False
        self.result = None
        self.deadline = None

    def cancel(self, result):
        with self.lock:
            if self.done.is_set():
                return False
            self.cancelled = True
            self.result = result
            self.done.set()
            return True


class SearchReceiver:
    """Loopback HTTP receiver with a Tk-thread pump."""

    def __init__(self, port=DEFAULT_PORT, *, authorize=None, import_job=None,
                 on_end=None, token_ttl=TOKEN_TTL,
                 start_timeout=START_CONFIRM_TIMEOUT, item_timeout=ITEM_TIMEOUT,
                 log_dir=None):
        port = int(port)
        if not 0 <= port <= 65535:
            raise ValueError("invalid port")
        self.host = HOST
        self.port = port
        self.authorize = authorize
        self.import_job = import_job
        self.on_end = on_end
        self.token_ttl = float(token_ttl)
        self.start_timeout = float(start_timeout)
        self.item_timeout = float(item_timeout)
        self.log_dir = log_dir
        self._log_manager = None
        if log_dir is not None:
            try:
                self._log_manager = search_log.SearchLogManager(log_dir)
            except Exception:
                self._log_manager = None
                _warn_safe("source import log setup failed")
        self._server = None
        self._thread = None
        self._closed = threading.Event()
        self._lock = threading.RLock()
        self._tasks = queue.Queue()
        self._pending = set()
        self._approved = set()
        self._sessions = {}
        self._pump_guard = threading.Lock()

    @property
    def closed(self):
        return self._closed.is_set()

    @property
    def running(self):
        return self._server is not None and not self.closed

    @property
    def server_port(self):
        return self._server.server_port if self._server is not None else self.port

    @property
    def host_header(self):
        return f"{self.host}:{self.server_port}"

    @property
    def base_url(self):
        return f"http://{self.host_header}"

    def start(self):
        if self._server is not None:
            return self.port
        if self.closed:
            raise RuntimeError("receiver already closed")
        server = _HTTPServer((self.host, self.port), self)
        self._server = server
        self.port = server.server_port
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05},
            name="jph-search-receiver", daemon=True)
        self._thread = thread
        try:
            thread.start()
        except Exception:
            self._thread = None
            self._server = None
            server.server_close()
            raise
        return self.port

    def stop(self):
        self._closed.set()
        with self._lock:
            pending = list(self._pending)
        for task in pending:
            task.cancel((503, _fail("Service stopping")))
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        thread = self._thread
        self._thread = None
        if (thread is not None and thread.is_alive()
                and thread is not threading.current_thread()):
            thread.join(timeout=1.0)
        with self._lock:
            logs = [session.get("log") for session in self._sessions.values()]
        for log in logs:
            self._safe_log_end(log)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.stop()
        return False

    def approved_origins(self):
        with self._lock:
            return sorted(self._approved)

    def active_sessions(self):
        now = time.monotonic()
        with self._lock:
            return sum(1 for session in self._sessions.values()
                       if session["expires"] > now)

    # -- HTTP-thread entry points -------------------------------------------

    def start_request(self, origin, source="linkedin"):
        if self.closed:
            return 503, _fail("Service stopping")
        if not callable(self.authorize):
            return 503, _fail("Open desktop app")

        def run(task):
            with self._lock:
                allowed = origin in self._approved
            if not allowed:
                try:
                    allowed = bool(self.authorize(origin))
                except Exception:
                    allowed = False
                if task.cancelled or (task.deadline is not None
                                      and time.monotonic() >= task.deadline):
                    return 408, _fail("Approval timed out")
                if not allowed:
                    return 403, _fail("Import denied")
                with self._lock:
                    self._approved.add(origin)
            if task.cancelled or (task.deadline is not None
                                  and time.monotonic() >= task.deadline):
                return 408, _fail("Approval timed out")
            token = self._issue_session(origin, source)
            return 200, {"ok": True, "token": token}

        return self._submit(run, self.start_timeout,
                            (408, _fail("Approval timed out")))

    def item_request(self, origin, token, item):
        if self.closed:
            log, page = self._session_log_context(origin, token)
            self._safe_log_item(log, page=page, job_id=(
                item.get("id") if isinstance(item, dict) else ""),
                failure="service_closed")
            return 503, _fail("Service stopping")
        if not callable(self.import_job):
            log, page = self._session_log_context(origin, token)
            self._safe_log_item(log, page=page, job_id=(
                item.get("id") if isinstance(item, dict) else ""),
                failure="desktop_unavailable")
            return 503, _fail("Open desktop app")
        try:
            item = validate_item(item)
        except (ValueError, TypeError):
            log, page = self._session_log_context(origin, token)
            self._safe_log_item(log, page=page, job_id=(
                item.get("id") if isinstance(item, dict) else ""),
                failure="invalid_item")
            return 400, _fail("Job field mismatch")
        source = self.session_source(origin, token)
        if not source:
            return 403, _fail("Invalid session")
        if source != "linkedin":
            if not valid_id(source, item["id"]):
                return 400, _fail("Invalid posting ID")
            item["source"] = source
        log, page = self._session_log_context(origin, token)

        def run(task):
            if task.cancelled or not self._session_ok(origin, token):
                return 403, _fail("Invalid session")
            try:
                status = self.import_job(item)
            except Exception:
                return 500, _fail("Job save failed")
            if not isinstance(status, str) or status not in ALLOWED_STATUSES:
                return 500, _fail("Unexpected result")
            return 200, {"ok": True, "status": status}

        result = self._submit(run, self.item_timeout,
                              (504, _fail("Desktop timed out")))
        self._safe_log_item_result(
            log, page=page, job_id=item.get("id"), result=result)
        return result

    def event_request(self, origin, token, event):
        if self.closed:
            return 503, _fail("Service stopping")
        source = self.session_source(origin, token)
        if not source:
            return 403, _fail("Invalid session")
        try:
            event = validate_event(event, source)
        except (ValueError, TypeError):
            return 400, _fail("Event field mismatch")
        with self._lock:
            if not self._session_ok_locked(origin, token):
                return 403, _fail("Invalid session")
            session = self._sessions.get(token)
            if session is None:
                return 403, _fail("Invalid session")
            session["page"] = event["page"]
            log = session.get("log")
        if log is not None:
            try:
                log.log_event(event)
            except Exception:
                _warn_safe("source import event log write failed")
        return 200, {"ok": True}

    def end_request(self, origin, token):
        if self.closed:
            return 503, _fail("Service stopping")
        if not self._revoke_session(origin, token):
            return 403, _fail("Invalid session")
        if callable(self.on_end):
            def notice(_task):
                try:
                    self.on_end(origin)
                except Exception:
                    _warn_safe("source import end callback failed")
                return 200, {"ok": True}
            self._queue_notice(notice)
        return 200, {"ok": True}

    # -- Session state -------------------------------------------------------

    def _issue_session(self, origin, source):
        now = time.monotonic()
        log = None
        if self._log_manager is not None:
            try:
                log = self._log_manager.open_session(source)
            except Exception:
                log = None
                _warn_safe("source import session log open failed")
        with self._lock:
            expired = [key for key, value in self._sessions.items()
                       if value["expires"] <= now]
            for key in expired:
                old = self._sessions.pop(key, None)
                if old is not None:
                    self._safe_log_end(old.get("log"))
            if len(self._sessions) >= 128:
                oldest = min(self._sessions,
                             key=lambda key: self._sessions[key]["expires"])
                old = self._sessions.pop(oldest, None)
                if old is not None:
                    self._safe_log_end(old.get("log"))
            token = secrets.token_hex(32)
            while token in self._sessions:
                token = secrets.token_hex(32)
            self._sessions[token] = {
                "origin": origin, "expires": now + self.token_ttl,
                "log": log, "page": 1, "source": source}
        return token

    def session_source(self, origin, token):
        with self._lock:
            if self._session_ok_locked(origin, token):
                return self._sessions[token]["source"]
        return None

    def _session_ok_locked(self, origin, token):
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            return False
        session = self._sessions.get(token)
        if session is None:
            return False
        if not secrets.compare_digest(session["origin"], origin):
            return False
        if time.monotonic() >= session["expires"]:
            self._sessions.pop(token, None)
            self._safe_log_end(session.get("log"))
            return False
        return True

    def _session_ok(self, origin, token):
        with self._lock:
            return self._session_ok_locked(origin, token)

    def _revoke_session(self, origin, token):
        session = None
        with self._lock:
            if not self._session_ok_locked(origin, token):
                return False
            session = self._sessions.pop(token, None)
        if session is not None:
            self._safe_log_end(session.get("log"))
        return session is not None

    def _session_log_context(self, origin, token):
        with self._lock:
            if not self._session_ok_locked(origin, token):
                return None, None
            session = self._sessions.get(token)
            if session is None:
                return None, None
            return session.get("log"), session.get("page", 1)

    @staticmethod
    def _safe_log_end(log):
        if log is None:
            return
        try:
            log.log_end()
        except Exception:
            _warn_safe("source import log end write failed")

    @staticmethod
    def _safe_log_item(log, *, page, job_id, status=None, failure=None):
        if log is None:
            return
        try:
            log.log_item(
                page=page, job_id=job_id, status=status, failure=failure)
        except Exception:
            _warn_safe("source import item log write failed")

    def _safe_log_item_result(self, log, *, page, job_id, result):
        if log is None:
            return
        try:
            status_code, payload = result
            if status_code == 200 and isinstance(payload, dict):
                status = payload.get("status")
                if status in ALLOWED_STATUSES:
                    self._safe_log_item(
                        log, page=page, job_id=job_id, status=status)
                else:
                    self._safe_log_item(
                        log, page=page, job_id=job_id,
                        failure="invalid_result")
                return
            error = payload.get("error") if isinstance(payload, dict) else ""
            if status_code == 400:
                failure = "invalid_item"
            elif status_code == 403:
                failure = "session_invalid"
            elif status_code == 504:
                failure = "timeout"
            elif status_code == 503:
                failure = (
                    "service_closed" if error == "Service stopping"
                    else "desktop_unavailable")
            elif status_code == 500 and error == "Job save failed":
                failure = "import_failed"
            elif status_code == 500 and error == "Unexpected result":
                failure = "invalid_result"
            else:
                failure = "source_error"
            self._safe_log_item(
                log, page=page, job_id=job_id, failure=failure)
        except Exception:
            _warn_safe("source import item result log write failed")

    # -- Task queue / Tk pump ------------------------------------------------

    def _submit(self, fn, timeout, timeout_result):
        task = _Task(fn)
        task.deadline = time.monotonic() + max(0.0, float(timeout))
        with self._lock:
            self._pending.add(task)
        try:
            if self.closed:
                task.cancel((503, _fail("Service stopping")))
                return task.result
            self._tasks.put(task)
            if not task.done.wait(max(0.0, float(timeout))):
                task.cancel(timeout_result)
            return task.result if task.result is not None else timeout_result
        finally:
            with self._lock:
                self._pending.discard(task)

    def _queue_notice(self, fn):
        if self.closed:
            return
        task = _Task(fn)
        with self._lock:
            self._pending.add(task)
        self._tasks.put(task)

    def pump(self, limit=1):
        """Run at most one queued callback per call on the Tk main thread."""
        if self.closed:
            return 0
        if not self._pump_guard.acquire(blocking=False):
            return 0
        ran = 0
        try:
            cap = min(1, max(0, int(limit)))
            while ran < cap:
                if self.closed:
                    break
                try:
                    task = self._tasks.get_nowait()
                except queue.Empty:
                    break
                with task.lock:
                    skip = task.cancelled or task.done.is_set()
                    if not skip:
                        task.started = True
                if skip:
                    with self._lock:
                        self._pending.discard(task)
                    continue
                try:
                    result = task.fn(task)
                except Exception:
                    result = (500, _fail("Source error"))
                if not (isinstance(result, tuple) and len(result) == 2
                        and isinstance(result[0], int)
                        and isinstance(result[1], dict)):
                    result = (500, _fail("Source error"))
                with task.lock:
                    if not task.done.is_set():
                        task.result = result
                        task.done.set()
                with self._lock:
                    self._pending.discard(task)
                ran += 1
                break
        finally:
            self._pump_guard.release()
        return ran


class _HTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, receiver):
        self.receiver = receiver
        super().__init__(address, _Handler)

    def get_request(self):
        sock, address = super().get_request()
        try:
            sock.settimeout(10.0)
        except OSError:
            pass
        return sock, address


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 10.0

    def log_message(self, *args):
        pass

    def version_string(self):
        return "JPH"

    def _all_headers(self, name):
        try:
            values = self.headers.get_all(name)
        except Exception:
            values = None
        return list(values) if values else []

    def _reply(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
        except OSError:
            pass
        finally:
            self.close_connection = True

    def _discard_request_body(self):
        """Consume a small unread body so early rejects close cleanly."""
        if self._all_headers("Transfer-Encoding"):
            return
        lengths = self._all_headers("Content-Length")
        if len(lengths) != 1:
            return
        text = lengths[0].strip()
        if not re.fullmatch(r"[0-9]+", text):
            return
        length = int(text)
        if length <= 0 or length > MAX_BODY_BYTES:
            return
        try:
            self.rfile.read(length)
        except (OSError, ValueError):
            pass

    def _method_not_allowed(self):
        self._reply(405, _fail("Method not allowed"))

    do_GET = _method_not_allowed
    do_HEAD = _method_not_allowed
    do_OPTIONS = _method_not_allowed
    do_PUT = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_PATCH = _method_not_allowed

    def do_POST(self):
        self._body_consumed = False
        try:
            status, payload = self._process()
        except Exception:
            status, payload = 500, _fail("Internal error")
        self._reply(status, payload)
        if not self._body_consumed:
            self._discard_request_body()

    def _process(self):
        receiver = self.server.receiver
        if self.path not in _ROUTES:
            return 404, _fail("Endpoint not found")
        if receiver.closed:
            return 503, _fail("Service stopping")

        # Strict Host, Origin, JSON and protocol headers.  No CORS headers
        # are ever sent, so ordinary web pages cannot use this service.
        if self._all_headers("Host") != [receiver.host_header]:
            return 403, _fail("Source check failed")
        protocols = self._all_headers("X-JPH-Search")
        source = PROTOCOLS.get(protocols[0]) if len(protocols) == 1 else None
        if not source:
            return 403, _fail("Source check failed")
        origins = self._all_headers("Origin")
        if len(origins) != 1 or not _ORIGIN_RE.fullmatch(origins[0]):
            return 403, _fail("Source check failed")
        origin = origins[0]
        content_types = self._all_headers("Content-Type")
        if (len(content_types) != 1
                or content_types[0].strip().lower() != "application/json"):
            return 415, _fail("Malformed request")
        if self._all_headers("Transfer-Encoding"):
            return 400, _fail("Malformed request")
        lengths = self._all_headers("Content-Length")
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0].strip()):
            return 400, _fail("Malformed request")
        length = int(lengths[0].strip())
        if length > MAX_BODY_BYTES:
            return 413, _fail("Request too large")
        if length == 0:
            return 400, _fail("Invalid request data")
        try:
            raw = self.rfile.read(length)
        except (OSError, ValueError):
            self._body_consumed = True
            return 400, _fail("Cannot read request")
        self._body_consumed = True
        if len(raw) != length:
            return 400, _fail("Cannot read request")
        try:
            data = _parse_json(raw)
        except (ValueError, UnicodeError, RecursionError):
            return 400, _fail("Invalid request data")
        if not isinstance(data, dict):
            return 400, _fail("Invalid request data")

        if self.path == "/search/start":
            if data != {}:
                return 400, _fail("Invalid request data")
            return receiver.start_request(origin, source)

        sessions = self._all_headers("X-JPH-Session")
        if len(sessions) != 1 or not _TOKEN_RE.fullmatch(sessions[0]):
            return 403, _fail("Invalid session")
        token = sessions[0]
        bound = receiver.session_source(origin, token)
        if bound is not None and bound != source:
            return 403, _fail("Session mismatch")
        if self.path == "/search/item":
            try:
                item = validate_item(data)
            except (ValueError, TypeError):
                return 400, _fail("Job field mismatch")
            return receiver.item_request(origin, token, item)
        if self.path == "/search/event":
            try:
                event = validate_event(data, source)
            except (ValueError, TypeError):
                return 400, _fail("Event field mismatch")
            return receiver.event_request(origin, token, event)
        if data != {}:
            return 400, _fail("Invalid request data")
        return receiver.end_request(origin, token)
