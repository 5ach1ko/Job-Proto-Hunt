"""Offline tests using only ephemeral loopback ports and a mock registry.

Run manually with ``python -B -m unittest -v test_search_receiver``.  These
tests never import app.py, never open Tk, and never touch the real registry.
"""
import http.client
import json
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path

import search_receiver as sr

ORIGIN = "chrome-extension://" + "a" * 32
ORIGIN2 = "chrome-extension://" + "b" * 32
ITEM = {
    "id": "123",
    "title": "Data Analyst",
    "company": "Example Co",
    "location": "Melbourne VIC",
    "body": "About the job\nSynthetic test description.",
    "closed": False,
    "easyApply": False,
}


def http_post(port, path, payload=None, *, raw=None, origin=ORIGIN, token=None,
              headers=None, method="POST", host=None, content_type="application/json",
              search_header="1"):
    if raw is None:
        raw = json.dumps({} if payload is None else payload,
                         ensure_ascii=False).encode("utf-8")
    h = {"Host": host if host is not None else f"127.0.0.1:{port}"}
    if origin is not None:
        h["Origin"] = origin
    if content_type is not None:
        h["Content-Type"] = content_type
    if search_header is not None:
        h["X-JPH-Search"] = search_header
    if token is not None:
        h["X-JPH-Session"] = token
    for key, value in (headers or {}).items():
        if value is None:
            h.pop(key, None)
        else:
            h[key] = value
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        if method == "POST":
            conn.request("POST", path, body=raw, headers=h)
        else:
            conn.request(method, path, headers=h)
        response = conn.getresponse()
        body = response.read()
        decoded = json.loads(body.decode("utf-8"))
        return response.status, {k.lower(): v for k, v in response.getheaders()}, decoded
    finally:
        conn.close()


class Harness:
    def __init__(self, **kwargs):
        self.auth_calls = []
        self.imported = []
        self.end_calls = []
        self.authorize = lambda origin: True
        self.import_handler = lambda item: "added"
        self.stop_event = threading.Event()
        self._pump_lock = threading.Lock()
        self._pump_error = None
        self.receiver = sr.SearchReceiver(
            port=0,
            authorize=self._authorize,
            import_job=self._import,
            on_end=self._on_end,
            token_ttl=kwargs.pop("token_ttl", 30.0),
            start_timeout=kwargs.pop("start_timeout", 3.0),
            item_timeout=kwargs.pop("item_timeout", 3.0),
        )
        if kwargs:
            raise TypeError(f"unexpected options: {kwargs}")
        self.receiver.start()
        self.port = self.receiver.port
        self.pump_thread = threading.Thread(target=self._pump_loop, daemon=True)
        self.pump_thread.start()
        self.closed = False

    def _authorize(self, origin):
        self.auth_calls.append(origin)
        return self.authorize(origin)

    def _import(self, item):
        self.imported.append(dict(item))
        return self.import_handler(item)

    def _on_end(self, origin):
        self.end_calls.append(origin)

    def _pump_loop(self):
        while not self.stop_event.is_set():
            try:
                self.receiver.pump()
            except BaseException as exc:
                with self._pump_lock:
                    if self._pump_error is None:
                        self._pump_error = exc
                return
            time.sleep(0.005)

    def post(self, path, payload=None, **kwargs):
        return http_post(self.port, path, payload, **kwargs)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.stop_event.set()
        stop_error = None
        try:
            self.receiver.stop()
        except BaseException as exc:
            stop_error = exc
        try:
            self.pump_thread.join(timeout=1.0)
        except BaseException as exc:
            if stop_error is None:
                stop_error = exc
        with self._pump_lock:
            pump_error = self._pump_error
        if self.pump_thread.is_alive():
            raise AssertionError("pump thread did not stop")
        if pump_error is not None:
            raise pump_error
        if stop_error is not None:
            raise stop_error


class ReceiverTests(unittest.TestCase):
    def make_harness(self, **kwargs):
        harness = Harness(**kwargs)
        self.addCleanup(harness.close)
        return harness

    def assert_short_error(self, data):
        self.assertIsInstance(data, dict)
        self.assertIs(data.get("ok"), False, data)
        error = data.get("error")
        self.assertIsInstance(error, str)
        self.assertTrue(0 < len(error) <= 20, error)
        self.assertTrue(error.isascii() and any(ch.isalpha() for ch in error), error)

    def start(self, harness, origin=ORIGIN):
        code, headers, data = harness.post("/search/start", {}, origin=origin)
        self.assertEqual(code, 200, data)
        self.assertIs(data.get("ok"), True)
        self.assertRegex(data.get("token", ""), r"^[0-9a-f]{64}$")
        return data["token"], headers

    def test_start_item_end_flow_origin_reuse_and_revocation(self):
        h = self.make_harness()
        token, headers = self.start(h)
        self.assertEqual(headers.get("content-type"), "application/json")
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(h.auth_calls, [ORIGIN])

        second_token, _ = self.start(h)
        self.assertNotEqual(token, second_token)
        self.assertEqual(h.auth_calls, [ORIGIN])

        third_token, _ = self.start(h, origin=ORIGIN2)
        self.assertNotEqual(token, third_token)
        self.assertEqual(h.auth_calls, [ORIGIN, ORIGIN2])

        # A token is bound to the extension origin that obtained it.
        code, _, res = h.post("/search/item", ITEM, token=token, origin=ORIGIN2)
        self.assertEqual(code, 403)
        self.assert_short_error(res)
        self.assertEqual(h.imported, [])

        h.import_handler = lambda item: "updated"
        code, _, res = h.post("/search/item", ITEM, token=token)
        self.assertEqual((code, res), (200, {"ok": True, "status": "updated"}))
        self.assertEqual(h.imported, [ITEM])

        code, _, res = h.post("/search/end", {}, token=token)
        self.assertEqual((code, res), (200, {"ok": True}))
        deadline = time.monotonic() + 1.0
        while ORIGIN not in h.end_calls and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(h.end_calls, [ORIGIN])

        # End revokes only that session; the other token from the same origin
        # remains valid and the revoked token cannot be reused.
        code, _, res = h.post("/search/item", ITEM, token=token)
        self.assertEqual(code, 403)
        self.assert_short_error(res)
        code, _, res = h.post("/search/end", {}, token=token)
        self.assertEqual(code, 403)
        self.assert_short_error(res)
        h.import_handler = lambda item: "existing"
        code, _, res = h.post("/search/item", ITEM, token=second_token)
        self.assertEqual((code, res), (200, {"ok": True, "status": "existing"}))
        code, _, res = h.post("/search/end", {}, token=third_token, origin=ORIGIN2)
        self.assertEqual((code, res), (200, {"ok": True}))

    def test_all_allowed_statuses_and_invalid_return(self):
        h = self.make_harness()
        token, _ = self.start(h)
        for n, status in enumerate(sorted(sr.ALLOWED_STATUSES)):
            h.import_handler = lambda item, value=status: value
            code, _, res = h.post("/search/item", ITEM, token=token)
            self.assertEqual((code, res), (200, {"ok": True, "status": status}))
        self.assertEqual(len(h.imported), len(sr.ALLOWED_STATUSES))
        h.import_handler = lambda item: "surprise"
        code, _, res = h.post("/search/item", ITEM, token=token)
        self.assertEqual(code, 500)
        self.assert_short_error(res)

    def test_strict_headers_paths_json_and_size_limit(self):
        h = self.make_harness()
        token, _ = self.start(h)
        self.assertEqual(h.auth_calls, [ORIGIN])

        code, _, res = h.post("/search/nope", {})
        self.assertEqual(code, 404)
        self.assert_short_error(res)

        code, headers, res = h.post("/search/start", method="GET")
        self.assertEqual(code, 405)
        self.assert_short_error(res)
        self.assertNotIn("access-control-allow-origin", headers)

        for bad_origin in ("https://example.com", "null",
                           "chrome-extension://" + "a" * 31,
                           "chrome-extension://" + "a" * 33,
                           "chrome-extension://" + "A" * 32,
                           "chrome-extension://" + "z" * 32,
                           None):
            code, _, res = h.post("/search/start", {}, origin=bad_origin)
            self.assertEqual(code, 403, (bad_origin, res))
            self.assert_short_error(res)
        self.assertEqual(h.auth_calls, [ORIGIN])

        code, _, res = h.post("/search/start", {}, host=f"localhost:{h.port}")
        self.assertEqual(code, 403)
        self.assert_short_error(res)
        code, _, res = h.post("/search/start", {}, search_header=None)
        self.assertEqual(code, 403)
        self.assert_short_error(res)
        code, _, res = h.post("/search/start", {}, search_header="0")
        self.assertEqual(code, 403)
        self.assert_short_error(res)
        code, _, res = h.post("/search/start", {}, content_type="text/plain")
        self.assertEqual(code, 415)
        self.assert_short_error(res)
        code, _, res = h.post("/search/start", {}, content_type=None)
        self.assertEqual(code, 415)
        self.assert_short_error(res)

        for raw in (b"{", b"[]", b'{"a":1,"a":2}', b"\xff", b""):
            code, _, res = h.post("/search/start", raw=raw)
            self.assertEqual(code, 400, raw)
            self.assert_short_error(res)
        code, _, res = h.post("/search/start", {"extra": True})
        self.assertEqual(code, 400)
        self.assert_short_error(res)

        # Declared size above 1,000,000 bytes is rejected before reading.
        code, _, res = h.post("/search/start", raw=b"",
                              headers={"Content-Length": str(sr.MAX_BODY_BYTES + 1)})
        self.assertEqual(code, 413)
        self.assert_short_error(res)

        # Missing or malformed session headers.
        code, _, res = h.post("/search/item", ITEM)
        self.assertEqual(code, 403)
        self.assert_short_error(res)
        for bad_token in ("a" * 63, "A" * 64, "g" * 64, "f" * 64):
            code, _, res = h.post("/search/item", ITEM, token=bad_token)
            self.assertEqual(code, 403, bad_token)
            self.assert_short_error(res)

        # Item schema: missing, extra, wrong types, empty id, non-bool flags.
        bad_items = [
            {k: v for k, v in ITEM.items() if k != "id"},
            {**ITEM, "extra": "x"},
            {**ITEM, "id": "   "},
            {**ITEM, "title": 123},
            {**ITEM, "body": None},
            {**ITEM, "closed": "false"},
            {**ITEM, "easyApply": 0},
        ]
        for bad in bad_items:
            code, _, res = h.post("/search/item", bad, token=token)
            self.assertEqual(code, 400, bad)
            self.assert_short_error(res)
        self.assertEqual(h.imported, [])

        # End requires an empty object and must not revoke on a malformed body.
        code, _, res = h.post("/search/end", {"extra": True}, token=token)
        self.assertEqual(code, 400)
        self.assert_short_error(res)
        h.import_handler = lambda item: "added"
        code, _, res = h.post("/search/item", ITEM, token=token)
        self.assertEqual((code, res), (200, {"ok": True, "status": "added"}))

    def test_first_connection_permission_denial_and_timeout(self):
        h = self.make_harness()
        h.authorize = lambda origin: False
        code, _, res = h.post("/search/start", {})
        self.assertEqual(code, 403)
        self.assert_short_error(res)
        self.assertEqual(h.auth_calls, [ORIGIN])
        self.assertEqual(h.receiver.approved_origins(), [])

        h.authorize = lambda origin: True
        token, _ = self.start(h)
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        self.assertEqual(h.auth_calls, [ORIGIN, ORIGIN])
        self.start(h)
        self.assertEqual(h.auth_calls, [ORIGIN, ORIGIN])
        self.assertEqual(h.receiver.approved_origins(), [ORIGIN])

    def test_start_confirmation_timeout_does_not_grant_access(self):
        h = self.make_harness(start_timeout=0.12)

        def slow_authorize(origin):
            time.sleep(0.35)
            return True

        h.authorize = slow_authorize
        began = time.monotonic()
        code, _, res = h.post("/search/start", {})
        elapsed = time.monotonic() - began
        self.assertEqual(code, 408, res)
        self.assert_short_error(res)
        self.assertLess(elapsed, 0.9)
        # Let the slow callback finish, then verify it did not approve/create.
        time.sleep(0.4)
        self.assertEqual(h.receiver.approved_origins(), [])
        self.assertEqual(h.receiver.active_sessions(), 0)

        h.authorize = lambda origin: True
        token, _ = self.start(h)
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        self.assertEqual(len(h.auth_calls), 2)
        self.assertEqual(h.receiver.approved_origins(), [ORIGIN])

    def test_token_expiry_and_item_timeout(self):
        h = self.make_harness(token_ttl=0.15, item_timeout=0.12)
        token, _ = self.start(h)
        time.sleep(0.3)
        code, _, res = h.post("/search/item", ITEM, token=token)
        self.assertEqual(code, 403)
        self.assert_short_error(res)
        code, _, res = h.post("/search/end", {}, token=token)
        self.assertEqual(code, 403)
        self.assert_short_error(res)
        self.assertEqual(h.imported, [])

        fresh, _ = self.start(h)
        gate = threading.Event()

        def slow_import(item):
            gate.wait(1.0)
            return "added"

        h.import_handler = slow_import
        began = time.monotonic()
        code, _, res = h.post("/search/item", ITEM, token=fresh)
        elapsed = time.monotonic() - began
        self.assertEqual(code, 504, res)
        self.assert_short_error(res)
        self.assertLess(elapsed, 0.9)
        gate.set()
        time.sleep(0.1)

    def test_missing_desktop_surface_reports_manual_start(self):
        receiver = sr.SearchReceiver(port=0)
        receiver.start()
        self.addCleanup(receiver.stop)
        code, _, res = http_post(receiver.port, "/search/start", {})
        self.assertEqual(code, 503, res)
        self.assert_short_error(res)
        self.assertIn("Open desktop app", res["error"])
        code, _, res = http_post(receiver.port, "/search/item", ITEM,
                                 token="a" * 64)
        self.assertEqual(code, 503, res)
        self.assert_short_error(res)

    def test_pump_processes_at_most_one_task_per_call(self):
        receiver = sr.SearchReceiver(port=0)
        self.addCleanup(receiver.stop)
        order = []
        for index in range(3):
            def task(_task, value=index):
                order.append(value)
                return (200, {"ok": True})
            receiver._queue_notice(task)
        self.assertEqual(receiver.pump(limit=32), 1)
        self.assertEqual(order, [0])
        self.assertEqual(receiver.pump(limit=32), 1)
        self.assertEqual(order, [0, 1])
        self.assertEqual(receiver.pump(), 1)
        self.assertEqual(order, [0, 1, 2])
        self.assertEqual(receiver.pump(), 0)


class MemoryRegistry:
    """Mock registry store matching the small HKCU store interface."""

    def __init__(self):
        self.keys = {}

    def _ensure(self, path):
        current = ""
        for part in path.split("\\"):
            current = part if not current else current + "\\" + part
            self.keys.setdefault(current, {})

    def key_exists(self, path):
        return path in self.keys

    def get_value(self, path, name):
        return self.keys.get(path, {}).get(name)

    def set_value(self, path, name, value):
        self._ensure(path)
        self.keys[path][name] = value

    def delete_key(self, path):
        if path not in self.keys:
            raise FileNotFoundError(path)
        prefix = path + "\\"
        if any(key.startswith(prefix) for key in self.keys):
            raise OSError("subkeys exist")
        del self.keys[path]

    def snapshot(self):
        return {path: dict(values) for path, values in self.keys.items()}


class WakeProtocolTests(unittest.TestCase):
    def paths(self):
        base = Path(tempfile.gettempdir()) / "jph-mock-registry-test"
        return base / "pythonw.exe", base / "Job Proto Hunt" / "app.py"

    def test_status_is_disabled_and_read_only_by_default(self):
        registry = MemoryRegistry()
        py, app = self.paths()
        before = registry.snapshot()
        self.assertEqual(
            sr.wake_protocol_status(registry, pythonw=py, app_path=app),
            "disabled")
        self.assertEqual(registry.snapshot(), before)

    def test_enable_command_and_disable_roundtrip(self):
        registry = MemoryRegistry()
        py, app = self.paths()
        other_key = r"Software\Classes\other-proto\shell\open\command"
        registry.set_value(other_key, "", '"other.exe"')

        self.assertEqual(
            sr.enable_wake_protocol(registry, pythonw=py, app_path=app),
            "enabled")
        self.assertEqual(
            sr.wake_protocol_status(registry, pythonw=py, app_path=app),
            "enabled")
        command = registry.get_value(sr.COMMAND_KEY, "")
        self.assertEqual(command, sr.wake_command(pythonw=py, app_path=app))
        match = re.fullmatch(r'"([^"]+)" "([^"]+)"', command)
        self.assertIsNotNone(match, command)
        self.assertEqual(Path(match.group(1)), py.resolve())
        self.assertEqual(Path(match.group(2)), app.resolve())
        self.assertEqual(Path(match.group(1)).name.lower(), "pythonw.exe")
        self.assertEqual(Path(match.group(2)).name, "app.py")
        self.assertNotIn("%", command)
        self.assertNotIn("jph-import://", command)
        self.assertEqual(registry.get_value(sr.PROTOCOL_KEY, ""),
                         sr.PROTOCOL_DESCRIPTION)
        self.assertEqual(registry.get_value(sr.PROTOCOL_KEY, "URL Protocol"), "")

        # Repeated enable is idempotent and leaves unrelated protocols alone.
        self.assertEqual(
            sr.enable_wake_protocol(registry, pythonw=py, app_path=app),
            "enabled")
        self.assertEqual(registry.get_value(other_key, ""), '"other.exe"')

        self.assertEqual(
            sr.disable_wake_protocol(registry, pythonw=py, app_path=app),
            "disabled")
        self.assertEqual(
            sr.wake_protocol_status(registry, pythonw=py, app_path=app),
            "disabled")
        self.assertNotIn(sr.PROTOCOL_KEY, registry.keys)
        self.assertEqual(registry.get_value(other_key, ""), '"other.exe"')
        self.assertEqual(
            sr.disable_wake_protocol(registry, pythonw=py, app_path=app),
            "disabled")

    def test_other_handler_is_never_overwritten_or_removed(self):
        py, app = self.paths()
        expected = sr.wake_command(pythonw=py, app_path=app)

        # Case 1: another command owns jph-import.
        registry = MemoryRegistry()
        registry.set_value(sr.COMMAND_KEY, "", '"C:\\Other\\tool.exe" "%1"')
        snapshot = registry.snapshot()
        self.assertEqual(
            sr.wake_protocol_status(registry, pythonw=py, app_path=app),
            "other")
        with self.assertRaises(sr.WakeProtocolError):
            sr.enable_wake_protocol(registry, pythonw=py, app_path=app)
        self.assertEqual(registry.snapshot(), snapshot)
        with self.assertRaises(sr.WakeProtocolError):
            sr.disable_wake_protocol(registry, pythonw=py, app_path=app)
        self.assertEqual(registry.snapshot(), snapshot)

        # Case 2: our command string exists under a foreign description.
        registry = MemoryRegistry()
        registry.set_value(sr.PROTOCOL_KEY, "", "URL:Other Protocol")
        registry.set_value(sr.COMMAND_KEY, "", expected)
        snapshot = registry.snapshot()
        self.assertEqual(
            sr.wake_protocol_status(registry, pythonw=py, app_path=app),
            "other")
        with self.assertRaises(sr.WakeProtocolError):
            sr.enable_wake_protocol(registry, pythonw=py, app_path=app)
        with self.assertRaises(sr.WakeProtocolError):
            sr.disable_wake_protocol(registry, pythonw=py, app_path=app)
        self.assertEqual(registry.snapshot(), snapshot)

        # Case 3: a partial pre-existing key is not adopted or overwritten.
        registry = MemoryRegistry()
        registry.set_value(sr.PROTOCOL_KEY, "", sr.PROTOCOL_DESCRIPTION)
        snapshot = registry.snapshot()
        self.assertEqual(
            sr.wake_protocol_status(registry, pythonw=py, app_path=app),
            "other")
        with self.assertRaises(sr.WakeProtocolError):
            sr.enable_wake_protocol(registry, pythonw=py, app_path=app)
        with self.assertRaises(sr.WakeProtocolError):
            sr.disable_wake_protocol(registry, pythonw=py, app_path=app)
        self.assertEqual(registry.snapshot(), snapshot)


if __name__ == "__main__":
    unittest.main()
