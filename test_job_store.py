"""Offline storage tests with temporary databases."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import job_store


def record(**overrides):
    base = {
        "source": "linkedin",
        "source_id": "ln-1001",
        "source_url": "https://www.linkedin.com/jobs/view/1001",
        "apply_url": "",
        "company": "Acme Analytics Pty Ltd",
        "title": "Data Analyst",
        "location": "Melbourne VIC",
        "company_address": "",
        "jd": "Build dashboards and reports.",
        "easy_apply": False,
        "employer_job_id": "",
    }
    base.update(overrides)
    return base


class JobStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.path = Path(self.tmp.name) / "jobs.sqlite3"
        self.store = job_store.JobStore(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_persistence_duplicate_update_and_reopen(self):
        job_id = self.store.upsert(record(jd="Long JD line one\nline two"))
        self.store.close()
        self.store = job_store.JobStore(self.path)
        job = self.store.get(job_id)
        self.assertIsNotNone(job)
        self.assertEqual(job["title"], "Data Analyst")
        self.assertEqual(job["jd"], "Long JD line one\nline two")
        self.assertEqual(job["jd_status"], "COMPLETE")
        self.assertEqual(len(job["sources"]), 1)
        self.assertEqual(job["sources"][0]["source_id"], "ln-1001")
        self.assertIsNone(self.store.get("job-missing"))
        second_id = self.store.upsert(
            record(title="Data Analyst II", jd="Updated full description", location="Hawthorn VIC")
        )
        self.assertEqual(job_id, second_id)
        job = self.store.get(job_id)
        self.assertEqual(job["title"], "Data Analyst II")
        self.assertEqual(job["location"], "Hawthorn VIC")
        self.assertEqual(job["jd"], "Updated full description")
        self.assertEqual(len(job["sources"]), 1)
        self.store.close()
        self.store = job_store.JobStore(self.path)
        again = self.store.upsert(record(title="Data Analyst (Updated)"))
        self.assertEqual(job_id, again)
        self.assertEqual(len(self.store.get(job_id)["sources"]), 1)

    def test_cross_platform_merge_and_multi_source_listing(self):
        first_id = self.store.upsert(
            record(source="linkedin", source_id="ln-1", employer_job_id="REQ-7788")
        )
        second_id = self.store.upsert(
            record(
                source="seek",
                source_id="sk-1",
                source_url="https://www.seek.com.au/job/7788",
                employer_job_id="req-7788",
            )
        )
        third_id = self.store.upsert(
            record(
                source="indeed",
                source_id="in-6",
                source_url="https://au.indeed.com/viewjob?jk=abc6006",
                employer_job_id="REQ-7788",
            )
        )
        self.assertEqual(first_id, second_id)
        self.assertEqual(first_id, third_id)
        job = self.store.get(first_id)
        self.assertEqual(len(job["sources"]), 3)
        self.assertEqual(
            {item["source"] for item in job["sources"]}, {"linkedin", "seek", "indeed"}
        )
        self.assertEqual(job["employer_job_id"], "REQ-7788")

    def test_cross_platform_merge_by_job_specific_apply_link(self):
        first_id = self.store.upsert(
            record(
                source="linkedin",
                source_id="ln-2",
                apply_url="https://careers.acme.com/jobs/12345?utm_source=linkedin&trk=abc",
            )
        )
        second_id = self.store.upsert(
            record(
                source="seek",
                source_id="sk-2",
                source_url="https://www.seek.com.au/job/9999",
                apply_url="https://careers.acme.com/jobs/12345?ref=seek",
            )
        )
        self.assertEqual(first_id, second_id)
        job = self.store.get(first_id)
        self.assertEqual(len(job["sources"]), 2)
        origins = [item["apply_url"] for item in job["sources"]]
        self.assertIn("https://careers.acme.com/jobs/12345?utm_source=linkedin&trk=abc", origins)
        self.assertIn("https://careers.acme.com/jobs/12345?ref=seek", origins)

    def test_non_merge_cases_create_separate_jobs(self):
        first_id = self.store.upsert(
            record(source="linkedin", source_id="ln-3", apply_url="https://careers.acme.com/jobs")
        )
        second_id = self.store.upsert(
            record(source="seek", source_id="sk-3", apply_url="")
        )
        third_id = self.store.upsert(
            record(source="indeed", source_id="in-3", apply_url="https://www.seek.com.au/")
        )
        self.assertEqual(len({first_id, second_id, third_id}), 3)
        first_id = self.store.upsert(record(source="linkedin", source_id="ln-4"))
        second_id = self.store.upsert(record(source="seek", source_id="sk-4"))
        self.assertNotEqual(first_id, second_id)

    def test_conflicts_keep_both_records_and_flag_review(self):
        first_id = self.store.upsert(
            record(
                source="linkedin",
                source_id="ln-5",
                title="Data Analyst",
                employer_job_id="REQ-CONFLICT",
            )
        )
        second_id = self.store.upsert(
            record(
                source="indeed",
                source_id="in-5",
                title="Senior Data Analyst",
                employer_job_id="REQ-CONFLICT",
            )
        )
        self.assert_conflict_pair(first_id, second_id)

    def assert_conflict_pair(self, first_id, second_id):
        self.assertNotEqual(first_id, second_id)
        first = self.store.get(first_id)
        second = self.store.get(second_id)
        for job in (first, second):
            self.assertTrue(job["needs_review"])
            self.assertIn("conflict", job["review_reason"])
            self.assertEqual(len(job["sources"]), 1)

    def test_different_employer_ids_override_same_apply_link(self):
        apply_url = "https://example.invalid/jobs/12345"
        link_first = self.store.upsert(
            record(
                source="linkedin",
                source_id="123",
                source_url="https://www.linkedin.com/jobs/view/123",
                apply_url=apply_url,
                employer_job_id="REQ-A",
            )
        )
        link_second = self.store.upsert(
            record(
                source="seek",
                source_id="456",
                source_url="https://www.seek.com.au/job/456",
                apply_url=apply_url,
                employer_job_id="REQ-B",
            )
        )
        self.assert_conflict_pair(link_first, link_second)

    def test_missing_jd_is_saved_and_never_overwritten_by_empty(self):
        job_id = self.store.upsert(record(jd=""))
        job = self.store.get(job_id)
        self.assertEqual(job["jd"], "")
        self.assertEqual(job["jd_status"], "MISSING")

        self.store.upsert(record(jd="Completed full description"))
        job = self.store.get(job_id)
        self.assertEqual(job["jd"], "Completed full description")
        self.assertEqual(job["jd_status"], "COMPLETE")

        self.store.upsert(record(jd=""))
        job = self.store.get(job_id)
        self.assertEqual(job["jd"], "Completed full description")
        self.assertEqual(job["jd_status"], "COMPLETE")

    def test_easy_apply_keeps_platform_job_link(self):
        job_id = self.store.upsert(
            record(
                easy_apply=True,
                source_url="https://www.linkedin.com/jobs/view/5555?trk=alert",
                apply_url="https://external.example.com/apply/1",
            )
        )
        job = self.store.get(job_id)
        self.assertTrue(job["easy_apply"])
        self.assertEqual(job["apply_url"], "https://www.linkedin.com/jobs/view/5555?trk=alert")
        self.assertEqual(
            job["sources"][0]["apply_url"],
            "https://www.linkedin.com/jobs/view/5555?trk=alert",
        )

    def test_parameterized_sql_accepts_quotes_and_semicolons(self):
        hostile = "x'); DROP TABLE jobs;--"
        job_id = self.store.upsert(record(source_id=hostile, title="Data Analyst"))
        job = self.store.get(job_id)
        self.assertIsNotNone(job)
        self.assertEqual(job["sources"][0]["source_id"], hostile)
        self.assertIsNotNone(self.store.upsert(record(source_id="ln-after", title="Data Analyst")))


if __name__ == "__main__":
    unittest.main()
