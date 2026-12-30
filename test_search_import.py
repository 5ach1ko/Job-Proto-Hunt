import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from library import Library, matches
from search_import import (
    import_item,
)

VALID_BODY = (
    "About the job\n"
    "Build reliable Python tools with the team.\n"
    "Requirements: SQL, clear communication and careful testing."
)
OTHER_BODY = (
    "About the job\n"
    "Maintain data pipelines and internal reporting.\n"
    "Requirements: Python and attention to detail."
)


def make_item(**overrides):
    item = {
        "id": "3912345678",
        "title": "Python Developer",
        "company": "Acme",
        "location": "Melbourne VIC",
        "body": VALID_BODY,
        "closed": False,
        "easyApply": False,
    }
    item.update(overrides)
    return item


class SearchImportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "search.sqlite3"
        self.db = Library(self.path)
        self.addCleanup(self.db.close)

    def seed_job(self, source_id, jd="", stage=None):
        jid = self.db.upsert({
            "source": "linkedin",
            "source_id": source_id,
            "source_url": "https://www.linkedin.com/jobs/view/" + source_id + "/",
            "apply_url": "",
            "company": "Acme",
            "title": "Analyst",
            "location": "Melbourne VIC",
            "company_address": "",
            "jd": jd,
            "easy_apply": False,
            "employer_job_id": "",
        })
        if stage:
            self.db.stage(jid, stage)
        return jid

    def test_add_canonical_link_and_confirm(self):
        status = import_item(self.db, make_item())
        self.assertEqual(status, "added")
        job = self.db.get_by_source("linkedin", "3912345678")
        self.assertIsNotNone(job)
        detail = self.db.detail(job["job_id"])
        source = detail["sources"][0]
        self.assertEqual(source["source"], "linkedin")
        self.assertEqual(source["source_id"], "3912345678")
        self.assertEqual(
            source["source_url"],
            "https://www.linkedin.com/jobs/view/3912345678/",
        )
        self.assertNotIn("?", source["source_url"])
        self.assertEqual(detail["jd_label"], "Confirmed")
        self.assertEqual(detail["jd"], VALID_BODY)
        self.assertEqual(detail["stage"], "Not applied")
        self.assertFalse(detail["easy_apply"])
        self.assertTrue(matches(detail, source="LinkedIn"))

    def test_duplicate_returns_existing_without_overwrite(self):
        self.assertEqual(import_item(self.db, make_item(id="100")), "added")
        status = import_item(self.db, make_item(id="100", body=OTHER_BODY))
        self.assertEqual(status, "existing")
        job = self.db.get_by_source("linkedin", "100")
        detail = self.db.detail(job["job_id"])
        self.assertEqual(detail["jd"], VALID_BODY)
        self.assertEqual(detail["jd_label"], "Confirmed")

    def test_tracking_url_is_canonicalized_from_numeric_id(self):
        jid = self.db.upsert({
            "source": "linkedin",
            "source_id": "200",
            "source_url": "https://www.linkedin.com/jobs/view/200/?trk=abc&utm_source=x",
            "apply_url": "",
            "company": "Acme",
            "title": "Analyst",
            "location": "Melbourne",
            "company_address": "",
            "jd": "",
            "easy_apply": False,
            "employer_job_id": "",
        })
        item = make_item(
            id="200",
            url="https://www.linkedin.com/jobs/view/200/?trk=ignored",
        )
        self.assertEqual(import_item(self.db, item), "updated")
        detail = self.db.detail(jid)
        self.assertEqual(
            detail["sources"][0]["source_url"],
            "https://www.linkedin.com/jobs/view/200/",
        )
        self.assertEqual(detail["jd_label"], "Confirmed")
        self.assertEqual(detail["jd"], VALID_BODY)

    def test_easy_apply_link_is_available(self):
        status = import_item(self.db, make_item(id="250", easyApply=True))
        self.assertEqual(status, "added")
        job = self.db.get_by_source("linkedin", "250")
        detail = self.db.detail(job["job_id"])
        link = "https://www.linkedin.com/jobs/view/250/"
        self.assertTrue(detail["easy_apply"])
        self.assertEqual(detail["apply_url"], link)
        self.assertEqual(detail["sources"][0]["apply_url"], link)
        self.assertEqual(detail["sources"][0]["source_url"], link)

    def test_same_title_different_ids_stay_separate(self):
        first = make_item(id="600", easyApply=True)
        second = make_item(id="601", easyApply=True)
        self.assertEqual(import_item(self.db, first), "added")
        self.assertEqual(import_item(self.db, second), "added")
        one = self.db.get_by_source("linkedin", "600")
        two = self.db.get_by_source("linkedin", "601")
        self.assertIsNotNone(one)
        self.assertIsNotNone(two)
        self.assertNotEqual(one["job_id"], two["job_id"])
        self.assertEqual(len(self.db.ids()), 2)

    def test_existing_missing_jd_is_filled_as_confirmed(self):
        jid = self.seed_job("300")
        self.assertEqual(import_item(self.db, make_item(id="300")), "updated")
        detail = self.db.detail(jid)
        self.assertEqual(detail["jd"], VALID_BODY)
        self.assertEqual(detail["jd_label"], "Confirmed")
        self.assertEqual(detail["stage"], "Not applied")

    def test_manual_draft_and_manual_fields_are_preserved(self):
        jid = self.seed_job("301")
        raw = self.db.get(jid)
        data = {key: raw.get(key, "") for key in (
            "title", "company", "location", "company_address", "apply_url", "jd"
        )}
        data["jd"] = "Manually pasted draft text."
        self.db.save(jid, data, False)
        self.assertTrue(self.db.detail(jid).get("draft"))

        status = import_item(self.db, make_item(id="301", body=OTHER_BODY))
        self.assertEqual(status, "existing")
        detail = self.db.detail(jid)
        self.assertEqual(detail["jd"], "Manually pasted draft text.")
        self.assertTrue(detail.get("draft"))

        jid2 = self.seed_job("302")
        raw2 = self.db.get(jid2)
        manual = {key: raw2.get(key, "") for key in (
            "title", "company", "location", "company_address", "apply_url", "jd"
        )}
        manual["title"] = "Manual Title"
        self.db.save(jid2, manual, False)
        status = import_item(self.db, make_item(id="302", title="New Title"))
        self.assertEqual(status, "updated")
        detail2 = self.db.detail(jid2)
        self.assertEqual(detail2["title"], "Manual Title")
        self.assertEqual(detail2["jd"], VALID_BODY)
        self.assertEqual(detail2["jd_label"], "Confirmed")

    def test_deleted_job_is_not_restored_or_overwritten(self):
        self.assertEqual(import_item(self.db, make_item(id="400")), "added")
        job = self.db.get_by_source("linkedin", "400")
        self.db.soft_delete(job["job_id"])
        status = import_item(
            self.db,
            make_item(id="400", body=OTHER_BODY, closed=True),
        )
        self.assertEqual(status, "deleted")
        detail = self.db.detail(job["job_id"])
        self.assertTrue(detail["deleted"])
        self.assertEqual(detail["jd"], VALID_BODY)
        self.assertEqual(detail["stage"], "Not applied")

    def test_applied_and_archived_jobs_are_protected(self):
        for source_id, stage in (
            ("410", "Applied"),
            ("411", "Interview"),
            ("412", "Rejected"),
        ):
            jid = self.seed_job(source_id, stage=stage)
            status = import_item(
                self.db,
                make_item(id=source_id, body=VALID_BODY, closed=True),
            )
            self.assertEqual(status, "existing")
            detail = self.db.detail(jid)
            self.assertEqual(detail["stage"], stage)
            self.assertEqual(detail["jd_label"], "Missing")

        archived_id = self.seed_job("413", jd=VALID_BODY, stage="Archived")
        status = import_item(
            self.db,
            make_item(id="413", body=OTHER_BODY, closed=True),
        )
        self.assertEqual(status, "archived")
        detail = self.db.detail(archived_id)
        self.assertEqual(detail["stage"], "Archived")
        self.assertEqual(detail["jd"], VALID_BODY)

    def test_closed_archives_only_unapplied(self):
        jid = self.seed_job("420")
        status = import_item(
            self.db,
            make_item(id="420", body=VALID_BODY, closed=True),
        )
        self.assertEqual(status, "archived")
        detail = self.db.detail(jid)
        self.assertEqual(detail["stage"], "Archived")
        self.assertEqual(detail["jd"], VALID_BODY)
        self.assertEqual(detail["jd_label"], "Confirmed")

        self.assertEqual(
            import_item(self.db, make_item(id="421", closed=True)),
            "archived",
        )
        new_job = self.db.get_by_source("linkedin", "421")
        self.assertEqual(self.db.detail(new_job["job_id"])["stage"], "Archived")

    def test_missing_or_invalid_body_keeps_base_job_partial(self):
        cases = [
            ("500", ""),
            ("501", "Read the whole role … more"),
            ("502", "x" * 150001),
        ]
        for source_id, body in cases:
            status = import_item(self.db, make_item(id=source_id, body=body))
            self.assertEqual(status, "partial")
            job = self.db.get_by_source("linkedin", source_id)
            self.assertIsNotNone(job)
            detail = self.db.detail(job["job_id"])
            self.assertEqual(detail["title"], "Python Developer")
            self.assertEqual(detail["company"], "Acme")
            self.assertEqual(detail["location"], "Melbourne VIC")
            self.assertEqual(detail["jd_label"], "Missing")
            self.assertEqual(detail["jd"], "")
            self.assertEqual(detail["stage"], "Not applied")
            self.assertEqual(
                detail["sources"][0]["source_url"],
                "https://www.linkedin.com/jobs/view/" + source_id + "/",
            )

        jid = self.db.get_by_source("linkedin", "500")["job_id"]
        status = import_item(self.db, make_item(id="500", body=VALID_BODY))
        self.assertEqual(status, "updated")
        self.assertEqual(self.db.detail(jid)["jd_label"], "Confirmed")

    def test_validation_rejects_bad_types_and_lengths(self):
        base = make_item()
        bad_items = [
            [],
            make_item(id=123),
            make_item(id="abc"),
            make_item(id="1" * 33),
            make_item(id=" 123"),
            make_item(title=123),
            make_item(title=""),
            make_item(title="x" * 301),
            make_item(company=None),
            make_item(company="x" * 301),
            make_item(location=12),
            make_item(location="x" * 301),
            make_item(body=None),
            make_item(body=12),
            make_item(closed="false"),
            make_item(closed=0),
            make_item(easyApply="false"),
            make_item(easyApply=1),
        ]
        missing_id = dict(base)
        missing_id.pop("id")
        bad_items.append(missing_id)
        for bad in bad_items:
            with self.assertRaises(ValueError):
                import_item(self.db, bad)
        self.assertEqual(self.db.ids(), [])


if __name__ == "__main__":
    unittest.main()
