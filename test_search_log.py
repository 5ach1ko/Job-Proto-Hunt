"""Offline temporary-directory tests for safe source-import logs.

Run manually with ``python -B -m unittest -v test_search_log``.  These tests
use ephemeral loopback ports and temporary directories only.
"""
import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import search_log as sl
import search_receiver as sr

ORIGIN = "chrome-extension://" + "a" * 32
ORIGIN2 = "chrome-extension://" + "b" * 32
ITEM = {
    "id": "123",
    "title": "SECRET_TITLE_TEXT",
    "company": "SECRET_COMPANY_TEXT",
    "location": "SECRET_LOCATION_TEXT",
    "body": "SECRET_BODY_TEXT https://secret.invalid/tracker",
    "closed": False,
    "easyApply": False,
}
EVENT = {"page": 2, "index": 3, "id": "987", "code": "card_invalid"}


def http_post(port, path, payload=None, *, raw=None, origin=ORIGIN, token=None,
              headers=None, method="POST", host=None,
              content_type="application/json", search_header="1"):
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
        return response.status, json.loads(body.decode("utf-8"))
    finally:
        conn.close()


class ReceiverHarness:
    def __init__(self, **kwargs):
        self.authorize = lambda origin: True
        self.import_handler = lambda item: "added"
        self.stop_event = threading.Event()
        self._pump_lock = threading.Lock()
        self._pump_error = None
        self.receiver = sr.SearchReceiver(
            port=0,
            authorize=lambda origin: self.authorize(origin),
            import_job=self._import,
            on_end=lambda origin: None,
            token_ttl=kwargs.pop("token_ttl", 30.0),
            start_timeout=kwargs.pop("start_timeout", 3.0),
            item_timeout=kwargs.pop("item_timeout", 3.0),
            log_dir=kwargs.pop("log_dir", None),
        )
        if kwargs:
            raise TypeError(f"unexpected options: {kwargs}")
        self.receiver.start()
        self.port = self.receiver.port
        self.pump_thread = threading.Thread(
            target=self._pump_loop, daemon=True)
        self.pump_thread.start()
        self.closed = False

    def _import(self, item):
        return self.import_handler(item)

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

    def start(self, origin=ORIGIN):
        code, data = self.post("/search/start", {}, origin=origin)
        if code != 200:
            raise AssertionError((code, data))
        return data["token"]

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


class EventValidationTests(unittest.TestCase):
    def test_valid_boundaries_and_exact_fields(self):
        for page in (1, 25, 100000):
            for index in (0, 1000):
                for job_id in ("", "0", "1234567890", "9" * 32):
                    for code in sl.EVENT_CODES:
                        event = {"page": page, "index": index,
                                 "id": job_id, "code": code}
                        self.assertEqual(sr.validate_event(event), event)

    def test_invalid_shapes_ranges_types_and_codes(self):
        bad = [
            [],
            {},
            {k: v for k, v in EVENT.items() if k != "page"},
            {**EVENT, "extra": 1},
            {**EVENT, "page": 0},
            {**EVENT, "page": 100001},
            {**EVENT, "page": True},
            {**EVENT, "page": 1.0},
            {**EVENT, "page": "2"},
            {**EVENT, "index": -1},
            {**EVENT, "index": 1001},
            {**EVENT, "index": False},
            {**EVENT, "index": 0.0},
            {**EVENT, "id": None},
            {**EVENT, "id": 123},
            {**EVENT, "id": "abc"},
            {**EVENT, "id": "12a"},
            {**EVENT, "id": " "},
            {**EVENT, "id": "1" * 33},
            {**EVENT, "code": "unknown"},
            {**EVENT, "code": "BEGIN"},
            {**EVENT, "code": None},
        ]
        for event in bad:
            with self.assertRaises((TypeError, ValueError), msg=repr(event)):
                sr.validate_event(event)

    def test_page_convention(self):
        self.assertEqual(sr.page_from_start(0), 1)
        self.assertEqual(sr.page_from_start(24), 1)
        self.assertEqual(sr.page_from_start(25), 2)
        self.assertEqual(sr.page_from_start(50), 3)
        with self.assertRaises(ValueError):
            sr.page_from_start(-1)
        with self.assertRaises(ValueError):
            sr.page_from_start(True)


class SessionLogFileTests(unittest.TestCase):
    def tempdir(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        return Path(holder.name)

    def test_independent_utf8_files_and_safe_content(self):
        directory = self.tempdir()
        manager = sl.SearchLogManager(directory)
        self.assertEqual(list(directory.iterdir()), [])
        log_a = manager.open_session()
        log_b = manager.open_session()
        self.assertIsNotNone(log_a)
        self.assertIsNotNone(log_b)
        self.assertNotEqual(log_a.path, log_b.path)
        for log in (log_a, log_b):
            self.assertRegex(
                log.path.name,
                r"^\d{8}-\d{6}-\d{6}-[0-9a-f]{8}\.log$")
            self.assertEqual(log.path.read_text(encoding="utf-8").count("Session start"),
                             1)
        # Records are flushed immediately, before end/close.
        self.assertTrue(log_a.log_item(
            page=2, job_id="123456", status="added"))
        self.assertIn("JobID=123456",
                      log_a.path.read_text(encoding="utf-8"))
        self.assertTrue(log_a.log_event(EVENT))
        self.assertTrue(log_a.log_event(
            {"page": 3, "index": 0, "id": "", "code": "exception"}))
        # Non-numeric ids and invalid events are never written.
        self.assertTrue(log_a.log_item(
            page=2, job_id="https://secret.invalid/track",
            failure="import_failed"))
        self.assertFalse(log_a.log_event({**EVENT, "code": "bad"}))
        self.assertTrue(log_a.log_end())
        self.assertFalse(log_a.log_end())
        text = log_a.path.read_text(encoding="utf-8")
        for expected in (
                "Session start", " pages=2", "JobID=123456", "Status=added",
                "Added", "Diagnostic event", "Sequence=3", "JobID=987",
                "Status=card_invalid", "Invalid card", "exception",
                "Extension error", "Reason=Job save failed", "JobID=-",
                "Session end", "totals", "Succeeded=1", "Failed=1", "Events=2"):
            self.assertIn(expected, text)
        self.assertNotIn("secret.invalid", text)
        self.assertNotIn("SECRET_", text)
        log_b.log_end()

    def test_record_caps_and_patched_limits(self):
        directory = self.tempdir()
        log = sl.SearchLogManager(directory).open_session()
        with mock.patch.object(sl, "MAX_EVENTS_PER_SESSION", 3), \
                mock.patch.object(sl, "MAX_ITEMS_PER_SESSION", 2):
            for index in range(5):
                log.log_event(
                    {"page": 1, "index": index, "id": "1",
                     "code": "begin"})
            for _ in range(4):
                log.log_item(page=1, job_id="1", status="existing")
        log.log_end()
        text = log.path.read_text(encoding="utf-8")
        self.assertEqual(text.count("Diagnostic event |"), 3)
        self.assertEqual(text.count("Job record |"), 2)
        self.assertIn("Omitted events=2", text)
        self.assertIn("Omitted jobs=2", text)

    def test_page_two_anomalies_and_stop_summary(self):
        directory = self.tempdir()
        log = sl.SearchLogManager(directory).open_session()
        events = (
            ("begin", "Page started"),
            ("title_mismatch", "Title mismatch"),
            ("stale_body", "Previous description still visible"),
            ("missing_body", "Missing description"),
            ("stop", "Import stopped"),
        )
        for index, (code, _) in enumerate(events):
            self.assertTrue(log.log_event(
                {"page": 2, "index": index, "id": "1", "code": code}))
        self.assertTrue(log.log_end())
        text = log.path.read_text(encoding="utf-8")
        for index, (code, reason) in enumerate(events):
            self.assertIn(
                f"Diagnostic event | pages=2 | Sequence={index} | JobID=1 | "
                f"Status={code} | Details={reason}",
                text)
        self.assertIn("Scan failed=2 Missing text=1 End status=Normal end", text)
        self.assertIn("End status=Normal end (user stopped)", text)
        self.assertIn(
            "Desktop totals: records =0 Succeeded=0 Failed=0", text)
        self.assertNotIn("Abnormal end", text)

    def test_abort_events_latch_abnormal_even_after_done(self):
        for code in sorted(sl.ABORT_EVENT_CODES):
            with self.subTest(code=code):
                directory = self.tempdir()
                log = sl.SearchLogManager(directory).open_session()
                for index, event_code in enumerate(
                        ("begin", code, "done")):
                    self.assertTrue(log.log_event(
                        {"page": 1, "index": index, "id": "1",
                         "code": event_code}))
                self.assertTrue(log.log_end())
                text = log.path.read_text(encoding="utf-8")
                self.assertIn("End status=Abnormal end", text)
                self.assertNotIn("End status=Normal end", text)
                self.assertNotIn("Stopped by user", text)

    def test_abort_after_done_or_before_stop_stays_abnormal(self):
        directory = self.tempdir()
        log = sl.SearchLogManager(directory).open_session()
        for index, code in enumerate(("begin", "done", "exception")):
            self.assertTrue(log.log_event(
                {"page": 1, "index": index, "id": "1", "code": code}))
        self.assertTrue(log.log_end())
        text = log.path.read_text(encoding="utf-8")
        self.assertIn("End status=Abnormal end", text)
        self.assertNotIn("End status=Normal end", text)

        directory2 = self.tempdir()
        log2 = sl.SearchLogManager(directory2).open_session()
        for index, code in enumerate(("begin", "exception", "stop")):
            self.assertTrue(log2.log_event(
                {"page": 1, "index": index, "id": "1", "code": code}))
        self.assertTrue(log2.log_end())
        text2 = log2.path.read_text(encoding="utf-8")
        self.assertIn("End status=Abnormal end", text2)
        self.assertNotIn("End status=Normal end", text2)


class ReceiverLogIntegrationTests(unittest.TestCase):
    def tempdir(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        return Path(holder.name)

    def make_harness(self, **kwargs):
        harness = ReceiverHarness(**kwargs)
        self.addCleanup(harness.close)
        return harness

    def test_event_item_end_flow_writes_one_safe_log_per_session(self):
        log_dir = self.tempdir() / "logs" / "search"
        h = self.make_harness(log_dir=log_dir)
        token = h.start()
        files = list(log_dir.glob("*.log"))
        self.assertEqual(len(files), 1)
        self.assertIn("Session start", files[0].read_text(encoding="utf-8"))

        h.import_handler = lambda item: "updated"
        code, data = h.post("/search/event", EVENT, token=token)
        self.assertEqual((code, data), (200, {"ok": True}))
        code, data = h.post("/search/item", ITEM, token=token)
        self.assertEqual(
            (code, data), (200, {"ok": True, "status": "updated"}))
        code, data = h.post(
            "/search/event",
            {"page": 3, "index": 0, "id": "", "code": "exception"},
            token=token)
        self.assertEqual((code, data), (200, {"ok": True}))
        code, data = h.post("/search/end", {}, token=token)
        self.assertEqual((code, data), (200, {"ok": True}))

        text = files[0].read_text(encoding="utf-8")
        for expected in (
                " pages=2", "Sequence=3", "JobID=987", "card_invalid", "Invalid card",
                "JobID=123", "Status=updated", "Updated",
                "exception", "Extension error", "Session end", "totals", "Succeeded=1"):
            self.assertIn(expected, text)
        for secret in (
                token, ORIGIN, "SECRET_TITLE_TEXT", "SECRET_COMPANY_TEXT",
                "SECRET_LOCATION_TEXT", "SECRET_BODY_TEXT",
                "secret.invalid", "chrome-extension://"):
            self.assertNotIn(secret, text)

        second = h.start()
        self.assertNotEqual(token, second)
        self.assertEqual(len(list(log_dir.glob("*.log"))), 2)
        h.post("/search/end", {}, token=second)

    def test_default_none_does_not_open_or_create_logs(self):
        with mock.patch.object(
                sl, "_open_session_log",
                side_effect=AssertionError("logging must stay disabled")):
            h = self.make_harness()
            token = h.start()
            code, data = h.post("/search/item", ITEM, token=token)
            self.assertEqual(
                (code, data), (200, {"ok": True, "status": "added"}))
            code, data = h.post("/search/event", EVENT, token=token)
            self.assertEqual((code, data), (200, {"ok": True}))
            code, data = h.post("/search/end", {}, token=token)
            self.assertEqual((code, data), (200, {"ok": True}))

    def test_event_auth_and_strict_http_validation(self):
        log_dir = self.tempdir() / "search"
        h = self.make_harness(log_dir=log_dir)
        token = h.start()
        bad_payloads = [
            [], {},
            {k: v for k, v in EVENT.items() if k != "id"},
            {**EVENT, "extra": 1},
            {**EVENT, "page": 0},
            {**EVENT, "page": 100001},
            {**EVENT, "page": True},
            {**EVENT, "index": -1},
            {**EVENT, "index": 1001},
            {**EVENT, "index": True},
            {**EVENT, "id": 123},
            {**EVENT, "id": "abc"},
            {**EVENT, "id": "1" * 33},
            {**EVENT, "code": "bogus"},
        ]
        for payload in bad_payloads:
            code, data = h.post("/search/event", payload, token=token)
            self.assertEqual(code, 400, (payload, data))
            self.assertIs(data.get("ok"), False)
            self.assertTrue(0 < len(data.get("error", "")) <= 20, data)

        code, data = h.post("/search/event", EVENT)
        self.assertEqual(code, 403)
        code, data = h.post("/search/event", EVENT, token="a" * 64)
        self.assertEqual(code, 403)
        code, data = h.post(
            "/search/event", EVENT, token=token, origin=ORIGIN2)
        self.assertEqual(code, 403)
        code, data = h.post(
            "/search/event", EVENT, token=token,
            host=f"localhost:{h.port}")
        self.assertEqual(code, 403)
        code, data = h.post(
            "/search/event", EVENT, token=token, search_header=None)
        self.assertEqual(code, 403)
        code, data = h.post(
            "/search/event", raw=b"[]", token=token)
        self.assertEqual(code, 400)
        self.assertEqual(h.post("/search/end", {}, token=token)[0], 200)
        code, data = h.post("/search/event", EVENT, token=token)
        self.assertEqual(code, 403)

    def test_log_failure_never_blocks_import_or_event(self):
        base = self.tempdir()
        blocking_file = base / "not_a_directory"
        blocking_file.write_text("x", encoding="utf-8")
        h = self.make_harness(log_dir=blocking_file)
        token = h.start()
        code, data = h.post("/search/item", ITEM, token=token)
        self.assertEqual(
            (code, data), (200, {"ok": True, "status": "added"}))
        code, data = h.post("/search/event", EVENT, token=token)
        self.assertEqual((code, data), (200, {"ok": True}))
        code, data = h.post("/search/end", {}, token=token)
        self.assertEqual((code, data), (200, {"ok": True}))

    def test_import_failure_and_non_numeric_ids_are_safe(self):
        log_dir = self.tempdir() / "search"
        h = self.make_harness(log_dir=log_dir)
        token = h.start()
        weird = {**ITEM, "id": "non-numeric-secret-id"}
        code, data = h.post("/search/item", weird, token=token)
        self.assertEqual(
            (code, data), (200, {"ok": True, "status": "added"}))

        def fail(item):
            raise RuntimeError("SECRET_EXCEPTION_TEXT")

        h.import_handler = fail
        code, data = h.post("/search/item", ITEM, token=token)
        self.assertEqual(code, 500)
        self.assertEqual(data, {"ok": False, "error": "Job save failed"})
        h.post("/search/end", {}, token=token)
        files = list(log_dir.glob("*.log"))
        self.assertEqual(len(files), 1)
        text = files[0].read_text(encoding="utf-8")
        self.assertIn("JobID=-", text)
        self.assertIn("Job save failed", text)
        self.assertIn("Failed=1", text)
        self.assertNotIn("non-numeric-secret-id", text)
        self.assertNotIn("SECRET_EXCEPTION_TEXT", text)


if __name__ == "__main__":
    unittest.main()
