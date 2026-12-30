"""JPH-18 offline tests: source filters, multi-label Gmail sync and import."""

import base64
from email.message import EmailMessage
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import gmail_sync
from library import Library, matches


def make_mail(body):
    message = EmailMessage()
    message["Subject"] = "Synthetic alert"
    message["From"] = "alerts@example.invalid"
    message["To"] = "candidate@example.invalid"
    message.set_content(body)
    return message.as_bytes()


def encoded(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class FakeGmail:
    def __init__(self, labels, ids, raw, label_ids):
        self.labels = labels
        self.ids = ids
        self.raw = raw
        self.label_ids = label_ids
        self.calls = []

    def __call__(self, endpoint, params, token=None):
        self.calls.append((endpoint, dict(params), token))
        if endpoint == "labels":
            return {"labels": self.labels}
        if endpoint == "messages":
            return {"messages": [{"id": item} for item in self.ids.get(params["labelIds"], [])]}
        if endpoint.startswith("messages/"):
            message_id = endpoint.split("/", 1)[1]
            return {"raw": encoded(self.raw[message_id]),
                    "labelIds": self.label_ids[message_id]}
        raise AssertionError(endpoint)


class SourceFilterTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "sources.sqlite3"

    def test_multi_source_matches_each_brand_and_counts_unique_jobs(self):
        with Library(self.path) as db:
            data = dict(title="Data Analyst", company="Acme", location="Melbourne",
                        apply_url="https://example.invalid/job/12345", jd="Confirmed role")
            jid = db.save(None, data, True, "https://au.seek.com/job/12345678")
            for link in ("https://au.indeed.com/viewjob?jk=abc123def456",
                         "https://www.linkedin.com/jobs/view/99999999"):
                self.assertEqual(db.save(None, dict(data, jd="Other"), True, link), jid)
            manual = db.save(None, dict(title="Office Coordinator", location="Hawthorn",
                                        jd="Office role"), True,
                             "https://example.invalid/careers/office-coordinator-42")
            jobs = [db.detail(i) for i in db.ids()]
            self.assertEqual(len(jobs), 2)
            merged = db.detail(jid)
            self.assertEqual(set(merged["brands"]), {"LinkedIn", "SEEK", "Indeed"})
            for source in ("LinkedIn", "SEEK", "Indeed"):
                self.assertTrue(matches(merged, source=source))
            self.assertFalse(matches(merged, source="Manual"))
            self.assertTrue(matches(db.detail(manual), source="Manual"))
            self.assertEqual(sum(matches(j, source="All sources") for j in jobs), 2)
            self.assertEqual(sum(matches(j, source="SEEK") for j in jobs), 1)
            self.assertEqual(sum(matches(j, source="Indeed") for j in jobs), 1)
            self.assertEqual(sum(matches(j, source="LinkedIn") for j in jobs), 1)
            self.assertEqual(sum(matches(j, source="Manual") for j in jobs), 1)

    def test_other_filters_apply_to_every_source_count(self):
        with Library(self.path) as db:
            db.save(None, dict(title="Data Analyst", company="Acme", location="Melbourne",
                               jd="Role"), False, "https://au.seek.com/job/12345678")
            db.save(None, dict(title="Office Coordinator", company="Beta", location="Hawthorn",
                               jd="Role"), False, "https://www.linkedin.com/jobs/view/12345678")
            jobs = [db.detail(i) for i in db.ids()]
            self.assertEqual(sum(matches(j, "Hawthorn", "All sources") for j in jobs), 1)
            self.assertEqual(sum(matches(j, "Hawthorn", "LinkedIn") for j in jobs), 1)
            self.assertEqual(sum(matches(j, "Hawthorn", "SEEK") for j in jobs), 0)


class GmailMultiLabelTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "library.sqlite3"

    def labels(self, *names):
        return [{"id": f"L{n}", "name": name, "type": "user"}
                for n, name in enumerate(names, 1)]

    def test_single_label_interface_remains_compatible(self):
        api = FakeGmail(self.labels("Job Hunter/LinkedIn"), {"L1": ["solo-msg"]},
                        {"solo-msg": make_mail(
                            "Data Analyst\nAcme Pty Ltd\nMelbourne VIC\n"
                            "https://au.seek.com/job/12345678\n")},
                        {"solo-msg": ["L1"]})
        with patch("gmail_sync.access", return_value="tok") as access, \
             patch("gmail_sync.request", side_effect=api):
            summary, notes = gmail_sync.synchronize(
                self.path, "Job Hunter/LinkedIn", 7, 100, None)
        access.assert_called_once_with(None)
        self.assertEqual(summary, "Added 1 · Updated 0 · Succeeded 1 messages · Skipped 0 messages · Failed 0 messages")
        self.assertEqual(notes[0], "Label Job Hunter/LinkedIn · Last 7 days · Matched 1 messages")
        with Library(self.path) as db:
            first = db.detail(db.ids()[0])
            self.assertEqual(first["sources"][0]["source"], "seek")

    def test_missing_multi_label_is_reported_without_blocking_other_labels(self):
        api = FakeGmail(self.labels("Job Hunter/LinkedIn"), {"L1": []}, {}, {})
        with patch("gmail_sync.access", return_value="tok"), \
             patch("gmail_sync.request", side_effect=api):
            summary, notes = gmail_sync.synchronize(
                self.path, "Job Hunter/LinkedIn", 7, 100, None, None,
                extra_labels=["Job Hunter/SEEK", "Job Hunter/Missing"])
        self.assertIn("Label Job Hunter/LinkedIn · Last 7 days · Matched 0 messages", notes)
        self.assertTrue(any("Job Hunter/SEEK" in note and "Skip" in note for note in notes))
        self.assertTrue(any("Job Hunter/Missing" in note and "Skip" in note for note in notes))
        self.assertEqual([call[0] for call in api.calls].count("labels"), 1)
        self.assertEqual([call[0] for call in api.calls].count("messages"), 1)
        self.assertEqual(summary, "Added 0 · Updated 0 · Succeeded 0 messages · Skipped 0 messages · Failed 0 messages · Partial failure")

    def test_per_label_limit_and_merged_deduplication(self):
        labels = self.labels("Job Hunter/LinkedIn", "Job Hunter/SEEK")
        ids = [f"m{n}" for n in range(30)]
        api = FakeGmail(labels, {"L1": ids, "L2": ids}, {}, {})
        result = dict(added=0, updated=0, skipped=0, failed=0, processed=0, notes=[])
        with patch("gmail_sync.access", return_value="tok") as access, \
             patch("gmail_sync.request", side_effect=api), \
             patch("alert_ingest.ingest_alerts", return_value=result) as ingest:
            _, notes = gmail_sync.synchronize(
                self.path, "Job Hunter/LinkedIn", 7, 25, None, None,
                extra_labels=["Job Hunter/SEEK"])
        access.assert_called_once_with(None)
        captured = ingest.call_args.args[1]
        self.assertEqual(captured, ids[:25])
        calls = [item for item in api.calls if item[0] == "messages"]
        self.assertEqual([item[1]["labelIds"] for item in calls], ["L1", "L2"])
        self.assertTrue(all(item[1]["maxResults"] == 25 for item in calls))
        self.assertIn("After deduplication: 25 messages", notes)

    def test_multi_label_import_dedupes_messages_and_checks_selected_labels(self):
        labels = self.labels("Job Hunter/LinkedIn", "Job Hunter/SEEK", "Job Hunter/Indeed")
        messages = {
            "shared-msg": make_mail(
                "Shared Site Analyst\nAlpha Group\nMelbourne VIC\n"
                "https://au.seek.com/job/87654321\n"),
            "linkedin-only": make_mail(
                "Graduate Analyst\nBeta Corp\nHawthorn VIC\n"
                "https://www.linkedin.com/jobs/view/3999999999?trk=job_alert\n"),
            "changed-msg": make_mail(
                "Changed Label Role\nGamma Ltd\nMelbourne VIC\n"
                "https://au.indeed.com/viewjob?jk=changed123\n"),
            "seek-only": make_mail(
                "Seek Only Role\nDelta Pty Ltd\nMelbourne VIC\n"
                "https://au.seek.com/job/11111111\n"),
            "indeed-only": make_mail(
                "Indeed Only Role\nEpsilon Pty Ltd\nMelbourne VIC\n"
                "https://au.indeed.com/viewjob?jk=abc123def456\n"),
        }
        api = FakeGmail(
            labels,
            {"L1": ["shared-msg", "linkedin-only", "changed-msg"],
             "L2": ["shared-msg", "seek-only"],
             "L3": ["indeed-only"]},
            messages,
            {"shared-msg": ["L1", "L2"], "linkedin-only": ["L1"],
             "changed-msg": ["L9"], "seek-only": ["L2"], "indeed-only": ["L3"]},
        )
        with patch("gmail_sync.access", return_value="tok") as access, \
             patch("gmail_sync.request", side_effect=api):
            summary, notes = gmail_sync.synchronize(
                self.path, "Job Hunter/LinkedIn", 7, 100, None, None,
                extra_labels=["Job Hunter/SEEK", "Job Hunter/Indeed"])
        access.assert_called_once_with(None)
        self.assertEqual(summary, "Added 4 · Updated 0 · Succeeded 4 messages · Skipped 0 messages · Failed 1 messages · Partial failure")
        self.assertIn("Label Job Hunter/LinkedIn · Last 7 days · Matched 3 messages", notes)
        self.assertIn("Label Job Hunter/SEEK · Last 7 days · Matched 2 messages", notes)
        self.assertIn("Label Job Hunter/Indeed · Last 7 days · Matched 1 messages", notes)
        self.assertIn("After deduplication: 5 messages", notes)
        raw_calls = [call[0] for call in api.calls if call[0].startswith("messages/")]
        self.assertEqual(raw_calls.count("messages/shared-msg"), 1)
        with Library(self.path) as db:
            jobs = [db.detail(i) for i in db.ids()]
            self.assertEqual(len(jobs), 4)
            sources = sorted(job["sources"][0]["source"] for job in jobs)
            self.assertEqual(sources, ["indeed", "linkedin", "seek", "seek"])
            titles = {job["title"] for job in jobs}
            self.assertNotIn("Changed Label Role", titles)
            self.assertIn("Shared Site Analyst", titles)


if __name__ == "__main__":
    unittest.main()
