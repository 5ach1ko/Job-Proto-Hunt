"""Offline regression tests for background receiver pump failures.

Both receiver test harnesses run ``receiver.pump()`` in a daemon thread and
surface a captured fault from ``harness.close()``.  These tests verify that a
failing pump is reported through normal ``unittest`` cleanup rather than being
lost in the background thread.  No HTTP requests, external network, sleeps, or
new dependencies are used.
"""
import threading
import unittest
from unittest import mock

import search_receiver as sr
from test_search_log import ReceiverHarness as SearchLogReceiverHarness
from test_search_receiver import Harness as SearchReceiverHarness


class PumpFaultCleanupTests:
    """Shared regression cases; subclasses select the harness under test."""

    harness_class = None

    def _assert_cleanup_surfaces(self, *, real_work, error_type):
        harness_cls = self.harness_class
        original_pump = sr.SearchReceiver.pump
        entered = threading.Event()
        release = threading.Event()
        operation_done = threading.Event()
        processed = []
        real_results = []
        mocked_work = []
        created = []
        body_finished = []
        message = f"injected background pump {error_type.__name__}"
        expected = error_type(message)

        def notice(_task):
            processed.append("task")
            return (200, {"ok": True})

        def pump(receiver, *args, **kwargs):
            entered.set()
            if not release.wait(5.0):
                raise AssertionError("pump release timed out")
            if real_work:
                real_results.append(original_pump(receiver, *args, **kwargs))
            else:
                mocked_work.append("mocked successful pump work")
            operation_done.set()
            raise expected

        class FaultCleanupCase(unittest.TestCase):
            def runTest(case_self):
                harness = harness_cls()
                created.append(harness)
                case_self.addCleanup(harness.close)
                try:
                    case_self.assertTrue(
                        entered.wait(5.0), "pump was never called")
                    if real_work:
                        harness.receiver._queue_notice(notice)
                    body_finished.append(True)
                finally:
                    release.set()
                    operation_done.wait(5.0)

        with mock.patch.object(sr.SearchReceiver, "pump", new=pump):
            case = FaultCleanupCase()
            result = unittest.TestResult()
            case.run(result)

        self.assertEqual(body_finished, [True])
        self.assertEqual(len(created), 1)
        harness = created[0]
        self.assertTrue(harness.closed)
        self.assertEqual(result.testsRun, 1)
        self.assertFalse(result.wasSuccessful())
        problems = result.errors + result.failures
        self.assertEqual(len(problems), 1, (result.errors, result.failures))
        _failed_test, traceback_text = problems[0]
        self.assertIn(
            f"{error_type.__name__}: {message}", traceback_text)
        if real_work:
            self.assertEqual(real_results, [1])
            self.assertEqual(processed, ["task"])
            self.assertEqual(mocked_work, [])
        else:
            self.assertEqual(real_results, [])
            self.assertEqual(processed, [])
            self.assertEqual(mocked_work, ["mocked successful pump work"])

    def test_real_pump_runtime_error_surfaces_through_unittest_cleanup(self):
        self._assert_cleanup_surfaces(
            real_work=True, error_type=RuntimeError)

    def test_mocked_pump_runtime_error_surfaces_through_unittest_cleanup(self):
        self._assert_cleanup_surfaces(
            real_work=False, error_type=RuntimeError)

    def test_real_pump_assertion_error_surfaces_through_unittest_cleanup(self):
        self._assert_cleanup_surfaces(
            real_work=True, error_type=AssertionError)

    def test_mocked_pump_assertion_error_surfaces_through_unittest_cleanup(
            self):
        self._assert_cleanup_surfaces(
            real_work=False, error_type=AssertionError)


class SearchReceiverHarnessPumpFaultTests(
        PumpFaultCleanupTests, unittest.TestCase):
    harness_class = SearchReceiverHarness


class SearchLogReceiverHarnessPumpFaultTests(
        PumpFaultCleanupTests, unittest.TestCase):
    harness_class = SearchLogReceiverHarness


if __name__ == "__main__":
    unittest.main()
