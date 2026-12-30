import unittest

from cross_posts import group_posts
from library import Library, job_links, matches
from search_import import import_item


class CrossPostTests(unittest.TestCase):
    def setUp(self):
        self.db = Library(":memory:")
        self.addCleanup(self.db.close)
        self.body = "Analyse daily reports for multiple departments. " + " ".join(
            f"Build a dashboard for department {i} using SQL and Python." for i in range(25))

    def add(self, site, sid, location="Melbourne VIC", **overrides):
        item = dict(source=site, id=sid, company="Example Group", title="Graduate Analyst",
                    body=self.body, location=location)
        import_item(self.db, dict(item, **overrides))
        return self.db.get_by_source(site, sid)["job_id"]

    def rows(self):
        return {key: self.db.detail(key) for key in self.db.ids()}

    def test_three_boards_one_display_row_preserving_the_application(self):
        a = self.add("indeed", "0000000000000abc")
        self.db.stage(a, "Interview")
        b = self.add("linkedin", "71000508", "Melbourne, VIC (Hybrid)", easyApply=True)
        c = self.add("seek", "71000508", body="About the role\n" + self.body)
        original = self.rows()
        shown = group_posts(original)
        self.assertEqual(list(shown), [a])
        row = shown[a]
        self.assertEqual(row["stage"], "Interview")
        self.assertEqual(set(row["grouped_ids"]), {a,b,c})
        self.assertTrue(matches(row, source="Multiple sources"))
        self.assertFalse(matches(row, source="Single source"))
        for brand, url in [("LinkedIn","https://www.linkedin.com/jobs/view/71000508/"),
                           ("SEEK","https://au.seek.com/job/71000508"),
                           ("Indeed","https://au.indeed.com/viewjob?jk=0000000000000abc")]:
            self.assertTrue(matches(row, source=brand))
            links = job_links(row, brand)
            self.assertEqual(next(iter(links.values())), url)
            self.assertEqual(len(links), 3)
        self.assertEqual(original, self.rows())
        self.db.soft_delete(c)
        with self.assertRaises(ValueError):
            self.db.stage_many(row["grouped_ids"], "Archived")
        self.assertEqual(self.db.detail(a)["stage"], "Interview")

    def test_shared_title_or_id_does_not_hide_distinct_roles(self):
        a = self.add("linkedin", "12345678")
        b = self.add("seek", "12345678", body="A different team and different duties.")
        c = self.add("indeed", "0000000000000abc", "Clayton, Melbourne VIC")
        rows = self.rows()
        self.assertEqual(len(group_posts(rows)), 3)
        rows[b]["jd"] = rows[a]["jd"]
        self.assertEqual(len(group_posts(rows)), 2)
        rows[b]["sources"][0]["employer_job_id"] = "REF-1"
        rows[a]["sources"][0]["employer_job_id"] = "REF-2"
        self.assertEqual(len(group_posts(rows)), 3)
        rows[b]["sources"][0]["employer_job_id"] = "REF-2"
        rows[c]["location"] = rows[a]["location"]
        rows[c]["brands"] = ["SEEK"]
        rows[c]["sources"][0]["source"] = "seek"
        self.assertEqual(len(group_posts(rows)), 3)
