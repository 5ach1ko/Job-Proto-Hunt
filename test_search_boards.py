"""Search protocol through actual temporary job library, no browser account required."""
import tempfile
import unittest
from pathlib import Path

from library import Library, job_links, matches
from material_paths import folder_name, find_folder
from unittest.mock import patch
from search_import import import_item
from test_search_log import ReceiverHarness, ITEM


class BoardImport(unittest.TestCase):
    def test_linking_a_board_preserves_access_to_existing_folder(self):
        with tempfile.TemporaryDirectory() as tmp, Library(":memory:") as db:
            import_item(db, dict(ITEM, source="seek", id="71000508"))
            jid = db.ids()[0]
            original = Path(tmp) / "SEEK_71000508"
            original.mkdir()
            db.attach_post(jid, "https://www.linkedin.com/jobs/view/9988776655/")
            with patch("material_paths._read_folder_map", return_value={}), patch("material_paths._pref_get", return_value=tmp):
                self.assertEqual(find_folder(db.detail(jid)), original)

    def test_three_links_keep_individual_apply_state_and_confirmed_jd(self):
        with Library(":memory:") as db:
            primary = dict(ITEM, id="71000508", easyApply=True)
            import_item(db, primary)
            jid = db.ids()[0]
            seek = "https://au.seek.com/Graduate-jobs?jobId=71000508&type=standard"
            indeed = "https://au.indeed.com/jobs?q=Graduate&l=Melbourne+VIC&vjk=ff00ee000000000a"
            self.assertTrue(db.attach_post(jid, seek))
            self.assertFalse(db.attach_post(jid, seek))
            self.assertTrue(db.attach_post(jid, indeed))
            for site, sid in [("seek","71000508"),("indeed","ff00ee000000000a")]:
                self.assertEqual(import_item(db, dict(ITEM, source=site, id=sid, body="different")), "existing")
                self.assertEqual(db.get_by_source(site, sid)["job_id"], jid)
            job = db.detail(jid)
            self.assertEqual(job["jd"], primary["body"])
            self.assertEqual(len(db.ids()), 1)
            self.assertTrue(all(matches(job, source=s) for s in ["LinkedIn","SEEK","Indeed"]))
            self.assertEqual({k.split(" ",1)[1]:v for k,v in job_links(job).items()}, {
                "LinkedIn · Easy Apply": "https://www.linkedin.com/jobs/view/71000508/",
                "SEEK · Original post": "https://au.seek.com/job/71000508",
                "Indeed · Original post": "https://au.indeed.com/viewjob?jk=ff00ee000000000a",
            })
            import_item(db, dict(ITEM, id="2345"))
            other = db.get_by_source("linkedin", "2345")["job_id"]
            for invalid in [seek, indeed+" &vjk=1111111111111111", "https://au.seek.com.evil.example/job/123"]:
                with self.assertRaises(ValueError):
                    db.attach_post(other, invalid)
            self.assertEqual(len(db.detail(other)["sources"]), 1)
            self.assertEqual(db.get_by_source("seek","71000508")["job_id"], jid)

    def test_bound_sessions_dedup_and_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            dbfile = Path(tmp) / "library.sqlite"
            def receive(item):
                with Library(dbfile) as db:
                    return import_item(db, item)

            harness = ReceiverHarness(log_dir=tmp)
            harness.import_handler = receive
            try:
                job_ids, folders = set(), set()
                for site, job_id, url in [
                    ("linkedin", "71000508", "https://www.linkedin.com/jobs/view/71000508/"),
                    ("seek", "71000508", "https://au.seek.com/job/71000508"),
                    ("indeed", "ff00ee000000000a", "https://au.indeed.com/viewjob?jk=ff00ee000000000a")
                ]:
                    header = "1" if site == "linkedin" else "1-" + site
                    status, result = harness.post("/search/start", {}, search_header=header)
                    self.assertEqual(status, 200)
                    auth = dict(token=result["token"], search_header=header)
                    item = dict(ITEM, id=job_id, body="Employer description for " + site)
                    event = dict(page=2, index=1, id=job_id, code="detail_timeout")
                    self.assertEqual(harness.post("/search/event", event, **auth)[0], 200)
                    wrong = "1" if site != "linkedin" else "1-seek"
                    self.assertEqual(harness.post("/search/item", item, token=auth["token"], search_header=wrong)[0], 403)
                    self.assertEqual(harness.post("/search/item", dict(item, source="seek"), **auth)[0], 400)
                    if site == "indeed":
                        with Library(dbfile) as db:
                            db.upsert(dict(source=site, source_id=job_id, source_url=url, title="Mail job", company="Tester"))
                        self.assertEqual(harness.post("/search/item", dict(item,id="123"), **auth)[0], 400)
                    response = harness.post("/search/item", item, **auth)
                    self.assertEqual(response[1].get("status"), "updated" if site == "indeed" else "added", response)
                    duplicate = harness.post("/search/item", dict(item,body="later text"), **auth)
                    self.assertEqual(duplicate[1]["status"], "existing")
                    self.assertEqual(harness.post("/search/end", {}, **auth)[0], 200)
                    with Library(dbfile) as db:
                        job = db.detail(db.get_by_source(site, job_id)["job_id"])
                        self.assertEqual(job["jd_label"], "Confirmed")
                        self.assertEqual(job["jd"], item["body"])
                        self.assertEqual(job["sources"][0]["source_url"], url)
                        self.assertIn(site, job["jd_origin"].lower())
                        job_ids.add(job["job_id"])
                        folders.add(folder_name(job))
                self.assertEqual(len(job_ids), 3)
                self.assertEqual(folders, {"LinkedIn_71000508","SEEK_71000508","Indeed_ff00ee000000000a"})
            finally:
                harness.close()
            logs = [f.read_text(encoding="utf8") for f in Path(tmp).glob("*.log")]
            self.assertEqual(len(logs), 3)
            self.assertTrue(any("Source=Indeed" in s and "JobID=ff00ee000000000a" in s for s in logs))
            self.assertNotIn("Employer description", "".join(logs))
