"""Fictional records only. All database writes use a temporary directory."""
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from jd_inbox import archive, capture, confirm_previews, preview_candidates, stage, targets
from library import Library, matches
from linkedin_import import permalink


BODY = ("Build reports for the fictional research team and maintain datasets. "
        "Work with analysts to review data quality and document changes each week.")


def job(jid, sid, decision="Keep", **changes):
    return dict({"job_id": jid, "stage": "Not applied", "jd_label": "Missing",
                 "analysis": {"decision": decision},
                 "sources": [{"source": "linkedin", "source_id": sid}]}, **changes)


class TargetTests(unittest.TestCase):
    def test_order_deduplication_and_exclusions(self):
        jobs = [job("s", "1", "Skip"), job("u", "2", "Check"),
                job("a", "003"), job("b", "4"), job("a", "5"),
                job("p", "6", jd_preview=BODY, jd_label="Pending"),
                job("c", "7", jd_label="Confirmed"), job("d", "8", stage="Interview"),
                job("", "9"), job("missing", "10", sources=[])]
        before = deepcopy(jobs)
        expected = [("a", "003"), ("b", "4"), ("u", "2")]
        self.assertEqual(targets(jobs), expected)
        self.assertEqual(targets(jobs, True), expected + [("s", "1")])
        self.assertEqual(jobs, before)

    def test_first_ascii_linkedin_string_only(self):
        sources = [{"source": "seek", "source_id": "100"}]
        sources.extend({"source": "linkedin", "source_id": sid}
                       for sid in (None, 123, "", "1a", "１２", "٣", " 42", "42\n"))
        row = job("a", None, sources=sources)
        self.assertEqual(targets([row]), [])
        sources.extend(job("a", sid)["sources"][0] for sid in ("001", "002"))
        self.assertEqual(targets([row]), [("a", "001")])

    def test_deleted_jobs_are_not_targets(self):
        jobs = [job("a", "1"), job("b", "2", deleted=True),
                job("c", "3", deleted=False)]
        self.assertEqual(targets(jobs), [("a", "1"), ("c", "3")])
        self.assertEqual(targets(jobs, True), [("a", "1"), ("c", "3")])


class StageTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "fiction.sqlite3"
        self.db = Library(self.path)
        self.addCleanup(self.db.close)
        self.sid = "001234"
        self.jid = self.db.upsert(dict(source="linkedin", source_id=self.sid,
                                       title="Data Analyst", company="Example Lab",
                                       location="Melbourne VIC", jd="Short excerpt"))

    def test_only_preview_and_page_change(self):
        data = dict(self.db.detail(self.jid), title="Edited title", jd="Manual draft")
        self.db.save(self.jid, data, False)
        edits = list(self.db._conn.execute("SELECT * FROM edits"))
        stage(self.db, self.jid, self.sid, "  Job   Description:\r\n\r\n" + BODY + "  ")
        with Library(self.path) as other:
            current = other.detail(self.jid)
            self.assertEqual(list(other._conn.execute("SELECT * FROM edits")), edits)
            self.assertEqual(current["jd_page"], permalink(self.sid))
            self.assertEqual(current["jd_preview"], "Job Description:\n" + BODY)
            self.assertEqual(current["jd_label"], "Pending")
            self.assertEqual(current["jd"], "Manual draft")
            self.assertEqual(current["stage"], "Not applied")
            self.assertEqual(targets([current], True), [])
        with self.assertRaises(ValueError):
            stage(self.db, self.jid, self.sid, BODY)
        self.assertEqual(self.db.detail(self.jid), current)

    def test_recheck_after_other_writer(self):
        with Library(self.path) as other:
            for status in ("Applied", "Interview", "Rejected", "Archived"):
                other.stage(self.jid, status)
                with self.assertRaises(ValueError):
                    stage(self.db, self.jid, self.sid, BODY)
                self.assertEqual(self.db.detail(self.jid)["stage"], status)
            other.stage(self.jid, "Not applied")
            other.save(self.jid, dict(other.detail(self.jid), jd="Confirmed"), True)
        with self.assertRaises(ValueError):
            stage(self.db, self.jid, self.sid, BODY)
        current = self.db.detail(self.jid)
        self.assertEqual(current["jd"], "Confirmed")
        self.assertNotIn("jd_preview", current)

    def test_invalid_or_unrelated_identifiers(self):
        seek = self.db.upsert(dict(source="seek", source_id=self.sid, title="Other"))
        for jid, sid in [(seek, self.sid), ("missing", self.sid), (self.jid, "1234"),
                         (self.jid, "００１２３４"), (self.jid, 1234), (None, self.sid)]:
            with self.subTest(jid=jid, sid=sid), self.assertRaises(ValueError):
                stage(self.db, jid, sid, BODY)
        self.assertFalse(self.db._conn.in_transaction)
        self.assertEqual(list(self.db._conn.execute("SELECT * FROM jd_pages")), [])

    def test_reject_incomplete_or_mixed_content(self):
        for marker in ("About   THE Job: ", "… more", "See more", "Show more",
                       "Easy Apply", "Home\nMy Network\nJobs", "Set alert for similar jobs",
                       "Similar jobs", "Jobs similar to Data Analyst", "More jobs",
                       "Join LinkedIn to view this job"):
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                stage(self.db, self.jid, self.sid, BODY + "\n" + marker + "\n" + BODY)
        self.assertNotIn("jd_preview", self.db.detail(self.jid))

    def test_reject_recommendation_blocks(self):
        # GPT repro: a recommendation heading plus two fictional jobs was written.
        listing = ("Data Analyst\nExample Lab\nMelbourne VIC\nView job\n"
                   "Business Analyst\nSample Co\nSydney NSW\nView job")
        for heading in ("More jobs for you", "Similar jobs (12)", "Similar jobs(12)",
                        "Similar jobs (12) See all", "More jobs like this",
                        "Other jobs you may like", "Recommended jobs",
                        "Recommended for you", "Jobs recommended for you",
                        "Jobs you may be interested in", "Jobs you might like",
                        "Top job picks for you", "People also viewed",
                        "People who viewed this job also viewed",
                        "Explore similar jobs", "You may also like",
                        "Similar jobs", "Related jobs near you"):
            with self.subTest(heading=heading), self.assertRaises(ValueError):
                stage(self.db, self.jid, self.sid, BODY + "\n" + heading + "\n" + listing)
        self.assertNotIn("jd_preview", self.db.detail(self.jid))

    def test_allow_internal_job_description_and_prose(self):
        text = "Job Description:\n" + BODY + (
            "\nYou may be interested in similar jobs across the wider team."
            "\nResponsibilities\nBuild reports and review data quality.")
        stage(self.db, self.jid, self.sid, text)
        self.assertEqual(self.db.detail(self.jid)["jd_preview"], text)

    def test_allow_employer_easy_apply_prose_but_reject_ui_labels(self):
        for index, prose in enumerate((
                "To apply, use Easy Apply on LinkedIn.",
                "Easy Apply on LinkedIn",
                "Applications are accepted through LinkedIn's Easy Apply process.")):
            with self.subTest(prose=prose):
                sid = "00800%d" % index
                jid = self.db.upsert(dict(source="linkedin", source_id=sid,
                                          title="Analyst %d" % index))
                text = BODY + "\n" + prose
                stage(self.db, jid, sid, text)
                self.assertEqual(self.db.detail(jid)["jd_preview"], text)
        for index, marker in enumerate((
                "Easy Apply", "Easy Apply Apply", "Easy Apply Save",
                "Save Easy Apply", "Easy Apply · Apply", "Apply Save",
                "Easy Apply\nSave")):
            with self.subTest(marker=marker):
                sid = "00900%d" % index
                jid = self.db.upsert(dict(source="linkedin", source_id=sid,
                                          title="Other %d" % index))
                with self.assertRaises(ValueError):
                    stage(self.db, jid, sid, BODY + "\n" + marker + "\n" + BODY)
                self.assertNotIn("jd_preview", self.db.detail(jid))

    def test_length_bounds(self):
        for text in (None, "", " " * 120, "x" * 119 + "   ", "x" * 150001):
            with self.assertRaises(ValueError):
                stage(self.db, self.jid, self.sid, text)
        for length in (120, 150000):
            sid = str(length)
            jid = self.db.upsert(dict(source="linkedin", source_id=sid, title="Analyst"))
            stage(self.db, jid, sid, "x" * length)
            self.assertEqual(self.db.detail(jid)["jd_preview"], "x" * length)


class AutoConfirmTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "fiction.sqlite3"
        self.db = Library(self.path)
        self.addCleanup(self.db.close)
        self.sid = "001234"
        self.jid = self.db.upsert(dict(source="linkedin", source_id=self.sid,
                                       title="Data Analyst", company="Example Lab",
                                       location="Melbourne VIC", jd="Short excerpt"))

    def new_job(self, sid, source="linkedin", title="Other Analyst"):
        return self.db.upsert(dict(source=source, source_id=sid, title=title,
                                   company="Example Lab", location="Melbourne VIC"))

    def test_capture_confirms_with_origin_page_and_matches(self):
        with Library(self.path) as other:
            other.save(self.jid, dict(other.detail(self.jid), title="Edited title"), False)
        capture(self.db, self.jid, self.sid,
                "  Job   Description:\r\n\r\n" + BODY + "  ")
        with Library(self.path) as other:
            current = other.detail(self.jid)
            self.assertEqual(current["title"], "Edited title")
            self.assertEqual(current["jd_label"], "Confirmed")
            self.assertEqual(current["jd"], "Job Description:\n" + BODY)
            self.assertEqual(current["jd_page"], permalink(self.sid))
            self.assertIn("LinkedIn Auto-fetch", current["jd_origin"])
            self.assertFalse(current.get("jd_preview"))
            self.assertEqual(current["stage"], "Not applied")
            self.assertFalse(matches(current, result="Incomplete JD"))
            self.assertTrue(matches(current, result=current["analysis"]["decision"]))
            self.assertEqual(targets([current], True), [])
            self.assertFalse(other._conn.in_transaction)

    def test_capture_rejects_invalid_or_protected_jobs_atomically(self):
        for text in (None, "", "x" * 119, BODY + "\nEasy Apply"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                capture(self.db, self.jid, self.sid, text)
        with self.assertRaises(ValueError):
            capture(self.db, self.jid, "1234", BODY)
        with self.assertRaises(ValueError):
            capture(self.db, "missing", self.sid, BODY)
        current = self.db.detail(self.jid)
        self.assertNotIn("jd_preview", current)
        self.assertFalse(self.db._conn.in_transaction)
        with Library(self.path) as other:
            other.save(self.jid, dict(other.detail(self.jid), jd="Manual draft"), False)
        with self.assertRaises(ValueError):
            capture(self.db, self.jid, self.sid, BODY)
        self.assertEqual(self.db.detail(self.jid)["jd"], "Manual draft")
        with Library(self.path) as other:
            other.save(self.jid, dict(other.detail(self.jid), jd="Confirmed body"), True)
        with self.assertRaises(ValueError):
            capture(self.db, self.jid, self.sid, BODY)
        current = self.db.detail(self.jid)
        self.assertEqual(current["jd"], "Confirmed body")
        self.assertEqual(current["jd_label"], "Confirmed")
        self.assertFalse(self.db._conn.in_transaction)

    def test_deleted_is_checked_by_stage_capture_archive_and_previews(self):
        stage(self.db, self.jid, self.sid, BODY)
        before = self.db.detail(self.jid)
        self.assertEqual(len(preview_candidates([before])), 1)
        original = Library.detail

        def deleted_detail(store, jid):
            job = original(store, jid)
            if jid == self.jid:
                job["deleted"] = True
            return job

        with patch.object(Library, "detail", deleted_detail):
            with self.assertRaises(ValueError):
                stage(self.db, self.jid, self.sid, BODY)
            with self.assertRaises(ValueError):
                capture(self.db, self.jid, self.sid, BODY)
            self.assertFalse(archive(self.db, self.jid, self.sid))
            self.assertEqual(preview_candidates([self.db.detail(self.jid)]), [])
            self.assertEqual(confirm_previews(self.db, [before]), [])
        current = self.db.detail(self.jid)
        self.assertEqual(current["stage"], "Not applied")
        self.assertEqual(current["jd_label"], "Pending")
        self.assertEqual(current["jd_preview"], before["jd_preview"])
        self.assertFalse(self.db._conn.in_transaction)

    def test_confirm_old_previews_only_exact_valid_linkedin_match(self):
        stage(self.db, self.jid, self.sid, BODY)
        wrong_page = self.new_job("002222")
        stage(self.db, wrong_page, "002222", BODY)
        with self.db._conn:
            self.db._conn.execute("UPDATE jd_pages SET page=? WHERE job_id=?",
                                  (permalink("009999"), wrong_page))
        delivered = self.new_job("003333")
        stage(self.db, delivered, "003333", BODY)
        self.db.stage(delivered, "Applied")
        draft = self.new_job("004444")
        stage(self.db, draft, "004444", BODY)
        self.db.save(draft, dict(self.db.detail(draft), jd="Manual draft"), False)
        invalid = self.new_job("005555")
        with self.db._conn:
            self.db._conn.execute(
                "INSERT INTO jd_pages(job_id,page,preview) VALUES(?,?,?)",
                (invalid, permalink("005555"), BODY + "\nEasy Apply"))
        other_preview = self.new_job("seek-1", "seek", "Seek Analyst")
        with self.db._conn:
            self.db._conn.execute(
                "INSERT INTO jd_pages(job_id,page,preview) VALUES(?,?,?)",
                (other_preview, "https://jobs.example.com/seek-1", BODY))
        outside = self.new_job("006666")
        stage(self.db, outside, "006666", BODY)
        ids = [self.jid, wrong_page, delivered, draft, invalid, other_preview]
        jobs = [self.db.detail(jid) for jid in ids]
        candidates = preview_candidates(jobs)
        self.assertEqual(candidates, [(self.jid, self.sid, BODY)])
        self.assertEqual(confirm_previews(self.db, jobs), [self.jid])
        current = self.db.detail(self.jid)
        self.assertEqual(current["jd_label"], "Confirmed")
        self.assertEqual(current["jd"], BODY)
        self.assertEqual(current["jd_page"], permalink(self.sid))
        self.assertIn("LinkedIn Auto-fetch", current["jd_origin"])
        self.assertFalse(current.get("jd_preview"))
        for jid in (wrong_page, delivered, draft, invalid, other_preview, outside):
            row = self.db.detail(jid)
            self.assertNotEqual(row["jd_label"], "Confirmed")
            self.assertIn("jd_preview", row)
        self.assertEqual(self.db.detail(wrong_page)["jd_page"], permalink("009999"))
        self.assertEqual(self.db.detail(delivered)["stage"], "Applied")
        self.assertEqual(self.db.detail(draft)["jd"], "Manual draft")
        self.assertTrue(self.db.detail(draft).get("draft"))
        self.assertEqual(self.db.detail(outside)["jd_label"], "Pending")
        self.assertFalse(self.db._conn.in_transaction)

    def test_confirm_old_previews_rechecks_changed_jobs_atomically(self):
        stage(self.db, self.jid, self.sid, BODY)
        jobs = [self.db.detail(self.jid)]
        self.assertEqual(len(preview_candidates(jobs)), 1)
        self.db.stage(self.jid, "Applied")
        self.assertEqual(confirm_previews(self.db, jobs), [])
        current = self.db.detail(self.jid)
        self.assertEqual(current["stage"], "Applied")
        self.assertEqual(current["jd_label"], "Pending")
        self.assertIn("jd_preview", current)
        self.assertFalse(self.db._conn.in_transaction)

    def test_archive_only_undelivered_matching_and_preserves_data(self):
        stage(self.db, self.jid, self.sid, BODY)
        with Library(self.path) as other:
            other.save(self.jid, dict(other.detail(self.jid), title="Edited", jd="Draft"), False)
        before = self.db.detail(self.jid)
        self.assertTrue(archive(self.db, self.jid, self.sid))
        current = self.db.detail(self.jid)
        self.assertEqual(current["stage"], "Archived")
        self.assertEqual(current["title"], "Edited")
        self.assertEqual(current["jd"], "Draft")
        self.assertTrue(current.get("draft"))
        self.assertEqual(current["jd_preview"], before["jd_preview"])
        self.assertEqual(current["jd_page"], before["jd_page"])
        self.assertFalse(self.db._conn.in_transaction)
        self.assertFalse(archive(self.db, self.jid, self.sid))
        other_jid = self.new_job("777")
        self.assertFalse(archive(self.db, other_jid, "778"))
        self.assertFalse(archive(self.db, other_jid, 777))
        self.assertEqual(self.db.detail(other_jid)["stage"], "Not applied")
        self.db.stage(other_jid, "Applied")
        before_other = dict(self.db.detail(other_jid))
        self.assertFalse(archive(self.db, other_jid, "777"))
        self.assertEqual(self.db.detail(other_jid), before_other)
