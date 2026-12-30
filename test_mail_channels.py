"""Independent parsing and diagnostics for three job boards."""

import unittest
from email.message import EmailMessage
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import gmail_sync
import mail_import
import mail_indeed
import mail_linkedin
import mail_seek


def make_email(plain=None, html=None):
    message = EmailMessage()
    message["Subject"] = "Job alert"
    message["From"] = "alerts@example.invalid"
    message["To"] = "candidate@example.invalid"
    message.set_content(plain or "")
    if html is not None:
        message.add_alternative(html, subtype="html")
    return message.as_bytes()


MIXED_PLAIN = """New jobs for you

Data Analyst
Acme Analytics Pty Ltd · Melbourne, VIC
Easy Apply
https://www.linkedin.com/jobs/view/3912345678/?trk=job_alert

Job description:
Build dashboards and reports for the growth team.

Seek Analyst
Beta Corp
Melbourne VIC 3000
https://www.seek.com.au/job/87654321?type=standard

Indeed Analyst
Gamma Ltd
Melbourne VIC
https://au.indeed.com/viewjob?jk=abc123def456
"""


MIXED_HTML = (
    '<a href="https://www.linkedin.com/jobs/view/3912345678/">Data Analyst</a>'
    "<div>Acme Analytics Pty Ltd · Melbourne, VIC (Hybrid)</div>"
)


class SiteModules(unittest.TestCase):
    def test_each_site_owns_independent_url_recognition(self):
        self.assertEqual(mail_linkedin.SOURCE, "linkedin")
        self.assertEqual(mail_seek.SOURCE, "seek")
        self.assertEqual(mail_indeed.SOURCE, "indeed")
        self.assertEqual(
            mail_linkedin.extract_job_ref(
                "https://www.linkedin.com/jobs/view/12345/?trk=x"
            ),
            ("linkedin", "12345"),
        )
        self.assertEqual(
            mail_linkedin.extract_job_ref(
                "https://www.linkedin.com/jobs/search?currentJobId=67890"
            ),
            ("linkedin", "67890"),
        )
        self.assertEqual(
            mail_seek.extract_job_ref("https://au.seek.com/job/87654321"),
            ("seek", "87654321"),
        )
        self.assertEqual(
            mail_indeed.extract_job_ref(
                "https://au.indeed.com/viewjob?jk=abc123def456"
            ),
            ("indeed", "abc123def456"),
        )
        self.assertIsNone(mail_linkedin.extract_job_ref("https://au.seek.com/job/1"))
        self.assertIsNone(mail_seek.extract_job_ref("https://au.seek.com.evil/job/1"))
        self.assertIsNone(mail_indeed.extract_job_ref("https://au.indeed.com/jobs"))

    def test_site_standalone_entry_and_shared_entry_are_compatible(self):
        raw = make_email(
            "Data Analyst\nAcme Pty Ltd\nMelbourne VIC\n"
            "https://au.seek.com/job/12345678\n"
        )
        direct = mail_import.parse_eml(raw, "seek")
        wrapped = mail_seek.parse_eml(raw)
        self.assertEqual(len(direct), 1)
        self.assertEqual(len(wrapped), 1)
        self.assertEqual(wrapped[0]["source"], "seek")
        self.assertEqual(wrapped[0]["source_id"], "12345678")
        self.assertIsInstance(direct, mail_import.ParseResult)
        self.assertEqual(direct.diagnostics, wrapped.diagnostics)

    def test_adapter_import_failure_is_optional_and_reported(self):
        import builtins
        import importlib
        import sys

        real_import = builtins.__import__

        def fail_linkedin(name, *args, **kwargs):
            if name == "mail_linkedin":
                raise RuntimeError("synthetic adapter startup failure")
            return real_import(name, *args, **kwargs)

        try:
            with patch("builtins.__import__", side_effect=fail_linkedin):
                importlib.reload(mail_import)
                result = mail_import.parse_eml(
                    make_email(plain=MIXED_PLAIN), "auto"
                )
        finally:
            importlib.reload(mail_import)
        self.assertEqual(sorted(item["source"] for item in result), ["indeed", "seek"])
        site_errors = [
            item for item in result.diagnostics if item["code"] == "site_error"
        ]
        self.assertEqual([item["source"] for item in site_errors], ["linkedin"])

        try:
            with patch.dict(sys.modules, {"mail_linkedin": None}):
                importlib.reload(mail_import)
                missing = mail_import.parse_eml(
                    make_email(plain=MIXED_PLAIN), "auto"
                )
        finally:
            importlib.reload(mail_import)
        self.assertEqual(sorted(item["source"] for item in missing), ["indeed", "seek"])
        self.assertTrue(
            any(
                item["code"] == "site_error" and item["source"] == "linkedin"
                for item in missing.diagnostics
            )
        )


class MixedMailIsolation(unittest.TestCase):
    def test_auto_mixed_mail_keeps_quality_dedup_and_diagnostics(self):
        result = mail_import.parse_eml(
            make_email(plain=MIXED_PLAIN, html=MIXED_HTML), "auto"
        )
        self.assertEqual(len(result), 3)
        by_id = {item["source_id"]: item for item in result}
        linkedin = by_id["3912345678"]
        self.assertEqual(linkedin["source"], "linkedin")
        self.assertEqual(linkedin["company"], "Acme Analytics Pty Ltd")
        self.assertEqual(linkedin["location"], "Melbourne, VIC (Hybrid)")
        self.assertIn("Build dashboards", linkedin["jd"])
        self.assertTrue(linkedin["easy_apply"])
        self.assertEqual(by_id["87654321"]["source"], "seek")
        self.assertEqual(by_id["abc123def456"]["source"], "indeed")
        codes = [item["code"] for item in result.diagnostics]
        self.assertIn("duplicate_link", codes)
        self.assertIn("missing_jd", codes)
        self.assertNotIn("site_error", codes)

    def test_auto_site_parser_error_does_not_block_other_sites(self):
        with patch.object(
            mail_linkedin, "parse_entry", side_effect=RuntimeError("synthetic")
        ):
            result = mail_import.parse_eml(make_email(plain=MIXED_PLAIN), "auto")
        sources = sorted(item["source"] for item in result)
        self.assertEqual(sources, ["indeed", "seek"])
        site_errors = [
            item for item in result.diagnostics if item["code"] == "site_error"
        ]
        self.assertEqual(len(site_errors), 1)
        self.assertEqual(site_errors[0]["source"], "linkedin")

    def test_auto_url_recognizer_error_does_not_block_other_sites(self):
        with patch.object(
            mail_linkedin, "extract_job_ref", side_effect=RuntimeError("synthetic")
        ):
            result = mail_import.parse_eml(make_email(plain=MIXED_PLAIN), "auto")
        sources = sorted(item["source"] for item in result)
        self.assertEqual(sources, ["indeed", "seek"])
        self.assertTrue(
            any(
                item["code"] == "site_error" and item["source"] == "linkedin"
                for item in result.diagnostics
            )
        )

    def test_original_diagnostics_and_error_contracts_remain(self):
        self.assertEqual(mail_import.KNOWN_SOURCES, ("linkedin", "seek", "indeed"))
        mismatch = mail_import.parse_eml(make_email(plain=MIXED_PLAIN), "linkedin")
        codes = [item["code"] for item in mismatch.diagnostics]
        self.assertIn("source_mismatch", codes)
        self.assertEqual(len(mismatch), 3)
        unsupported = mail_import.parse_eml(make_email(plain=MIXED_PLAIN), "careerjet")
        self.assertIn(
            "unsupported_source", [item["code"] for item in unsupported.diagnostics]
        )
        with self.assertRaises(TypeError):
            mail_import.parse_eml(123, "auto")


class FakeApi:
    def __init__(self, labels, ids, errors=None, items=None):
        self.labels = labels
        self.ids = ids
        self.errors = errors or {}
        self.items = items or {}
        self.calls = []

    def __call__(self, endpoint, params, token=None):
        self.calls.append((endpoint, dict(params), token))
        if endpoint == "labels":
            return {"labels": self.labels}
        if endpoint == "messages":
            label_id = params["labelIds"]
            if label_id in self.errors:
                raise self.errors[label_id]
            return {"messages": [{"id": item} for item in self.ids.get(label_id, [])]}
        if endpoint.startswith("messages/"):
            mid = endpoint.split("/", 1)[1]
            item = self.items.get(mid)
            if isinstance(item, Exception):
                raise item
            if item is None:
                return {"labelIds": [], "raw": ""}
            return item
        raise AssertionError(endpoint)


class GmailLabelIsolation(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "library.sqlite3"
        self.labels = [
            {"id": "L1", "name": "Job Hunter/LinkedIn", "type": "user"},
            {"id": "L2", "name": "Job Hunter/SEEK", "type": "user"},
        ]
        self.ingested = {"added": 0, "updated": 0, "skipped": 0, "failed": 0,
                         "processed": 0, "notes": []}

    def run_sync(self, api, label, extra_labels=None):
        with patch("gmail_sync.access", return_value="tok"), \
             patch("gmail_sync.request", side_effect=api), \
             patch("alert_ingest.ingest_alerts", return_value=dict(self.ingested)) as ingest:
            result = gmail_sync.synchronize(
                self.path, label, 7, 100, None, None, extra_labels=extra_labels
            )
        return result, ingest

    def test_missing_label_is_diagnosed_and_valid_labels_still_deduplicate(self):
        api = FakeApi(
            self.labels,
            {"L1": ["shared", "linkedin-only"], "L2": ["shared", "seek-only"]},
        )
        (summary, notes), ingest = self.run_sync(
            api,
            "Job Hunter/LinkedIn",
            ["Job Hunter/SEEK", "Job Hunter/Missing"],
        )
        self.assertEqual(ingest.call_args.args[1], ["shared", "linkedin-only", "seek-only"])
        self.assertIn("Label Job Hunter/LinkedIn · Last 7 days · Matched 2 messages", notes)
        self.assertIn("Label Job Hunter/SEEK · Last 7 days · Matched 2 messages", notes)
        self.assertTrue(any("Job Hunter/Missing" in note and "Skip" in note for note in notes))
        self.assertIn("After deduplication: 3 messages", notes)
        self.assertIn("Added 0", summary)
        message_labels = [
            params["labelIds"] for endpoint, params, _ in api.calls
            if endpoint == "messages"
        ]
        self.assertEqual(message_labels, ["L1", "L2"])

    def test_one_label_list_error_does_not_stop_other_labels(self):
        api = FakeApi(
            self.labels,
            {"L1": ["linkedin-only"], "L2": ["seek-only"]},
            errors={"L2": gmail_sync.SyncError("Google HTTP 403")},
        )
        (summary, notes), ingest = self.run_sync(
            api,
            "Job Hunter/LinkedIn",
            ["Job Hunter/SEEK"],
        )
        self.assertEqual(ingest.call_args.args[1], ["linkedin-only"])
        self.assertIn("Label Job Hunter/LinkedIn · Last 7 days · Matched 1 messages", notes)
        self.assertTrue(
            any("Job Hunter/SEEK" in note and "list failed" in note and "Skip" in note
                for note in notes)
        )
        self.assertIn("Added 0", summary)

    def test_single_label_missing_still_fails_before_reading_messages(self):
        api = FakeApi(self.labels, {"L1": ["linkedin-only"]})
        with patch("gmail_sync.access", return_value="tok"), \
             patch("gmail_sync.request", side_effect=api):
            with self.assertRaises(gmail_sync.SyncError):
                gmail_sync.synchronize(
                    self.path, "Job Hunter/Missing", 7, 100, None
                )
        self.assertEqual([call[0] for call in api.calls], ["labels"])

    def test_single_label_notes_keep_original_format(self):
        api = FakeApi(self.labels, {"L1": ["linkedin-only"]})
        (summary, notes), ingest = self.run_sync(api, "Job Hunter/LinkedIn")
        self.assertEqual(ingest.call_args.args[1], ["linkedin-only"])
        self.assertEqual(
            notes[0], "Label Job Hunter/LinkedIn · Last 7 days · Matched 1 messages"
        )
        self.assertEqual(
            summary, "Added 0 · Updated 0 · Succeeded 0 messages · Skipped 0 messages · Failed 0 messages"
        )

    def test_multi_label_message_error_isolation_and_label_change_filter(self):
        labels = self.labels + [
            {"id": "L3", "name": "Job Hunter/Indeed", "type": "user"}
        ]
        api = FakeApi(
            labels,
            {
                "L1": ["li-ok", "shared"],
                "L2": ["seek-after", "seek-bad", "shared"],
                "L3": ["indeed-ok"],
            },
            items={
                "li-ok": {"labelIds": ["L1"], "raw": ""},
                "shared": {"labelIds": ["L1", "L2"], "raw": ""},
                "seek-after": {"labelIds": ["L2"], "raw": ""},
                "seek-bad": gmail_sync.SyncError("Google HTTP 429"),
                "indeed-ok": {"labelIds": ["L3"], "raw": ""},
            },
        )
        fetched = []
        failed = []

        def fake_ingest(path, ids, fetch_raw):
            for mid in reversed(ids):
                try:
                    fetch_raw(mid)
                except ValueError:
                    failed.append(mid)
                else:
                    fetched.append(mid)
            return {
                "added": 0,
                "updated": 0,
                "skipped": 0,
                "failed": len(failed),
                "processed": len(fetched),
                "notes": [],
            }

        with patch("gmail_sync.access", return_value="tok"), \
             patch("gmail_sync.request", side_effect=api), \
             patch("alert_ingest.ingest_alerts", side_effect=fake_ingest):
            summary, notes = gmail_sync.synchronize(
                self.path,
                "Job Hunter/LinkedIn",
                7,
                100,
                None,
                None,
                extra_labels=["Job Hunter/SEEK", "Job Hunter/Indeed"],
            )
        self.assertEqual(fetched, ["indeed-ok", "li-ok"])
        self.assertEqual(failed, ["seek-bad", "seek-after", "shared"])
        raw_mids = [
            endpoint.split("/", 1)[1]
            for endpoint, _, _ in api.calls
            if endpoint.startswith("messages/")
        ]
        self.assertNotIn("seek-after", raw_mids)
        self.assertIn("Partial failure", summary)
        self.assertTrue(any("429" in note for note in notes))

        api2 = FakeApi(
            self.labels,
            {"L1": ["changed-to-failed-label", "kept-valid"], "L2": ["ignored"]},
            errors={"L2": gmail_sync.SyncError("Google HTTP 403")},
            items={
                "changed-to-failed-label": {"labelIds": ["L2"], "raw": ""},
                "kept-valid": {"labelIds": ["L1"], "raw": ""},
            },
        )
        fetched2 = []
        failed2 = []

        def fake_ingest2(path, ids, fetch_raw):
            for mid in ids:
                try:
                    fetch_raw(mid)
                except ValueError:
                    failed2.append(mid)
                else:
                    fetched2.append(mid)
            return {
                "added": 0,
                "updated": 0,
                "skipped": 0,
                "failed": len(failed2),
                "processed": len(fetched2),
                "notes": [],
            }

        with patch("gmail_sync.access", return_value="tok"), \
             patch("gmail_sync.request", side_effect=api2), \
             patch("alert_ingest.ingest_alerts", side_effect=fake_ingest2):
            summary2, notes2 = gmail_sync.synchronize(
                self.path,
                "Job Hunter/LinkedIn",
                7,
                100,
                None,
                None,
                extra_labels=["Job Hunter/SEEK"],
            )
        self.assertEqual(fetched2, ["kept-valid"])
        self.assertEqual(failed2, ["changed-to-failed-label"])
        self.assertIn("Partial failure", summary2)
        self.assertTrue(any("Job Hunter/SEEK" in note and "list failed" in note for note in notes2))


if __name__ == "__main__":
    unittest.main()
