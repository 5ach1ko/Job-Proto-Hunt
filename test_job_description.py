import json
import unittest
from unittest.mock import patch
from io import BytesIO
from library import Library
from job_description import Candidate, from_html, from_text, validate, public_url, fetch, check_body

URL="https://www.bmwgroup.jobs/en/jobfinder/job-description-copy.12345.html"
LINE="They have valid rights to work in Australia"
DATA={"@type":"JobPosting","description":"<p>Graduate role.</p><p>"+LINE+"</p>",
      "title":"HR & Data Analyst","hiringOrganization":{"name":"Example Group"}}


class DescriptionTests(unittest.TestCase):
    def setUp(self):
        self.db=Library(":memory:")
        self.addCleanup(self.db.close)
        self.jid=self.db.save(None,dict(title="HR and Data Analyst",company="Example Group",
                        location="Clayton VIC (Hybrid)"),False,"https://www.linkedin.com/jobs/view/12345")
        self.job=self.db.detail(self.jid)

    def test_copy_page(self):
        c=from_text("Notifications\nAbout the job\nGraduate role.\n"+LINE+"\nShow less\nAbout the company\nNews")
        self.assertEqual(c.body,"Graduate role.\n"+LINE)

    def test_saved_page(self):
        c=from_html('<h2>About the job</h2><p>Role</p><script>alert(1)</script><ul><li>Python</li></ul><h2>About the company</h2><p>News</p>')
        self.assertEqual(c.body,"Role\nPython")

    def test_reject_truncated(self):
        for text in ["Bad page","About the job\nShow more","About the job\nSummary…","About the job\nSome text …see more","About the job\nX\nAbout the job\nY"]:
            with self.subTest(text=text),self.assertRaises(ValueError):
                from_text(text)

    def test_inline_read_more(self):
        c=from_text("Notifications\nAbout the job\nGraduate role.\nOur offices are in Australia. Read More\nMore JD paragraphs.\nApply now\nShow less\nAbout the company\nNews")
        self.assertEqual(c.body,"Graduate role.\nOur offices are in Australia. Read More\nMore JD paragraphs.\nApply now")
        c=from_html('<h2>About the job</h2><p>Our offices are in Australia. <a href="#">Read More</a></p><p>More JD paragraphs.</p>')
        self.assertEqual(c.body,"Our offices are in Australia. Read More\nMore JD paragraphs.")

    def test_reject_read_more_folds(self):
        for text in ["About the job\nRead More\nMore JD paragraphs.",
                     "About the job\nOur offices are in Australia. Read More",
                     "About the job\nOur offices are in Australia. Read More\n\n",
                     "About the job\nOur offices are in Australia… Read More\nMore JD paragraphs.",
                     "About the job\nOur offices are in Australia ... read more\nMore JD paragraphs.",
                     "About the job\nOur offices are in Australia. Show more\nMore JD paragraphs.",
                     "About the job\nOur offices are in Australia. See more\nMore JD paragraphs.",
                     "About the job\nOur offices are in Australia. Show more\nMore JD paragraphs."]:
            with self.subTest(text=text),self.assertRaises(ValueError):
                from_text(text)
        self.assertEqual(check_body("Our offices are in Australia. Read More\nMore JD paragraphs."),
                         "Our offices are in Australia. Read More\nMore JD paragraphs.")

    def test_json(self):
        c=from_html('<script type="application/ld+json">'+json.dumps({"@graph":[DATA]})+'</script>')
        validate(c,self.job)
        self.assertEqual(c.company,"Example Group")
        self.assertIn(LINE,c.body)

    def test_micro(self):
        c=from_html('<div itemtype="https://schema.org/JobPosting"><div itemprop="title"><h1>HR &amp; Data Analyst</h1><div>Extra</div></div><div itemprop="description"><p>Role</p><p>Required</p></div><button>Apply</button></div>')
        self.assertEqual(c.title,"HR & Data Analyst")
        self.assertEqual(c.body,"Role\nRequired")

    def test_mismatch(self):
        for kwargs in [dict(title="Other"),dict(company="Other"),dict(canonical="https://www.linkedin.com/jobs/view/98765")]:
            with self.assertRaises(ValueError):
                self.db.confirm_description(self.job,Candidate("Real JD","HTML",**kwargs),"")
        self.assertEqual(self.db.detail(self.jid)["jd"],"")

    def test_keep_original(self):
        c=Candidate(LINE,"Employer","HR & Data Analyst","Example Group")
        self.db.stage_description(self.jid,c,URL)
        j=self.db.detail(self.jid)
        self.assertEqual(j["jd_label"],"Pending")
        self.assertEqual(j["analysis"]["identity"],"Check")
        self.db.stage(self.jid,"Interview")
        self.db.confirm_description(j,c,URL)
        current=self.db.detail(self.jid)
        self.assertEqual(current["stage"],"Interview")
        self.assertEqual(current["jd_label"],"Confirmed")
        self.assertEqual(current["analysis"]["work_rights_evidence"],[LINE])
        self.assertEqual(current["analysis"]["identity"],"None")
        with self.assertRaises(ValueError): self.db.confirm_description(j,c,URL)
        with self.assertRaises(ValueError): self.db.stage_description(self.jid,c,URL)

    def test_multiple(self):
        with self.assertRaises(ValueError):
            from_html('<script type="application/ld+json">'+json.dumps([DATA,dict(DATA,title="Second")])+'</script>')

    def test_url(self):
        self.assertEqual(public_url(URL+"?utm_source=example"),URL)
        for u in ["https://www.linkedin.com/jobs/view/12345","file:///x","https://localhost/a","https://www.bmwgroup.jobs.invalid/job","javascript:whatever"]:
            self.assertFalse(public_url(u))
            with self.assertRaises(ValueError): fetch(u)

    @patch("job_description.urllib.request.build_opener")
    def test_greenhouse(self,opener):
        opener.return_value.open.return_value=BytesIO(json.dumps({"id":456,"title":"Analyst","content":"&lt;p&gt;Role&lt;/p&gt;"}).encode())
        c=fetch("https://job-boards.greenhouse.io/sample/jobs/456?ref=abc")
        self.assertEqual(c.body,"Role")
        self.assertEqual(opener.return_value.open.call_args.args[0],"https://boards-api.greenhouse.io/v1/boards/sample/jobs/456")
