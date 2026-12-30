"""Job alerts with a temporary database and synthetic email."""

from email.message import EmailMessage
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch

from alert_ingest import ingest_alerts
from library import Library
from mail_import import parse_eml


def alert(title="Data Analyst", number="12345678"):
    msg = EmailMessage()
    msg["Subject"] = "Synthetic alert header"
    msg.set_content(
        f"{title}\nExample Group\nMelbourne VIC\nhttps://au.seek.com/job/{number}\n"
        "JD: Synthetic job excerpt."
    )
    return msg.as_bytes()


class AlertIngestTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "library.sqlite3"

    def test_order_duplicates_and_persistent_receipts(self):
        messages = {"fake-old": alert(), "fake-new": alert("Graduate Analyst")}
        fetch = Mock(side_effect=messages.__getitem__)
        ids = ["fake-new", "fake-old", "fake-old"]
        first = ingest_alerts(self.path, ids, fetch)
        self.assertEqual(fetch.call_args_list, [call("fake-old"), call("fake-new")])
        self.assertEqual(first, dict(added=1, updated=1, skipped=1, failed=0,
                                     processed=2, notes=[]))
        with Library(self.path) as db:
            jid, = db.ids()
            self.assertEqual(db.detail(jid)["title"], "Graduate Analyst")
            dump = "\n".join(db._conn.iterdump())
            for mid in messages:
                self.assertNotIn(mid, dump)
                self.assertIn(sha256(mid.encode()).hexdigest(), dump)
            self.assertNotIn("Synthetic alert header", dump)

        fetch.reset_mock()
        messages["fake-next"] = alert(number="87654321")
        second = ingest_alerts(self.path, ["fake-next", *ids], fetch)
        fetch.assert_called_once_with("fake-next")
        self.assertEqual(second, dict(added=1, updated=0, skipped=3, failed=0,
                                      processed=1, notes=[]))

    def test_failures_are_private_and_retryable(self):
        ids = ["fake-good", "fake-empty", "fake-large", "fake-parse",
               "fake-fetch", "fake-fetch"]
        secret = "synthetic-error https://example.invalid/private"

        def fetch(mid):
            if mid == "fake-fetch":
                raise OSError(secret)
            if mid == "fake-large":
                return b"x" * (20 * 1024 * 1024 + 1)
            if mid == "fake-empty":
                return b"Subject: Empty\n\nNo vacancies."
            if mid == "fake-parse":
                return b"broken"
            return alert()

        def parse(raw, source):
            if raw == b"broken":
                raise ValueError(secret)
            return parse_eml(raw, source)

        with patch("alert_ingest.parse_eml", side_effect=parse) as parser:
            result = ingest_alerts(self.path, ids, fetch)
            self.assertEqual(parser.call_count, 3)
        self.assertEqual((result["failed"], result["skipped"], result["processed"]),
                         (4, 1, 1))
        self.assertEqual(len(result["notes"]), 4)
        for fragment in ("fake-", "https", "synthetic-error", "broken"):
            self.assertNotIn(fragment, str(result))

        retry = Mock(return_value=alert())
        again = ingest_alerts(self.path, ids, retry)
        self.assertEqual(retry.call_args_list, [call(mid) for mid in reversed(ids[1:-1])])
        self.assertEqual(again, dict(added=0, updated=4, skipped=2, failed=0,
                                     processed=4, notes=[]))

    def test_confirmed_description_corrections_and_stage_survive(self):
        ingest_alerts(self.path, ["fake-initial"], lambda _: alert())
        with Library(self.path) as db:
            jid, = db.ids()
            data = db.detail(jid)
            data.update(title="Corrected title", company="Corrected company",
                        jd="Confirmed description", location="Clayton VIC")
            db.save(jid, data, confirmed=True, jd_origin="ManualConfirm")
            db.stage(jid, "Applied")
        result = ingest_alerts(self.path, ["fake-update"], lambda _: alert("AI Analyst"))
        self.assertEqual(result["updated"], 1)
        with Library(self.path) as db:
            self.assertEqual(db.ids(), [jid])
            current = db.detail(jid)
            for key in ("title", "company", "location", "jd"):
                self.assertEqual(current[key], data[key])
            self.assertEqual(current["jd_label"], "Confirmed")
            self.assertEqual(current["jd_origin"], "ManualConfirm")
            self.assertEqual(current["stage"], "Applied")

    def test_partial_write_does_not_mark_message_complete(self):
        records = [parse_eml(alert(number=n), "auto")[0]
                   for n in ("12345678", "87654321")]
        fetch = Mock(return_value=alert())
        with patch("alert_ingest.parse_eml", return_value=[records[0], {}]):
            first = ingest_alerts(self.path, ["fake-partial"], fetch)
        self.assertEqual((first["failed"], first["processed"]), (1, 0))
        with patch("alert_ingest.parse_eml", return_value=records):
            retry = ingest_alerts(self.path, ["fake-partial"], fetch)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual((retry["processed"], retry["added"], retry["updated"]), (1, 1, 1))
        with Library(self.path) as db:
            self.assertEqual(len(db.ids()), 2)

    def test_one_message_multiple_jobs_at_size_limit(self):
        records = list(parse_eml(alert(), "auto")) + list(
            parse_eml(alert(number="87654321"), "auto"))
        raw = b"x" * (20 * 1024 * 1024)
        with patch("alert_ingest.parse_eml", return_value=records) as parser:
            result = ingest_alerts(self.path, ["fake-limit"], lambda _: raw)
            parser.assert_called_once_with(raw, "auto")
        self.assertEqual((result["added"], result["processed"]), (2, 1))


if __name__ == "__main__":
    unittest.main()

