import unittest
from email.message import EmailMessage
from unittest.mock import patch
from linkedin_import import clip_source, linkedin_id, permalink, selected_body, saved_page, read_new_copy
from job_description import validate

LINK=permalink("123456")
BODY="<h2>About the job</h2><p>Our vacancy</p><p>Australian citizens only.</p><h2>About the company</h2><p>Other jobs</p>"
JOB=dict(title="Data Analyst",company="Example",sources=[dict(source="linkedin",source_id="123456")])


class LinkedInTests(unittest.TestCase):
    def test_source(self):
        for url in (LINK,LINK+"?trk=anything","https://au.linkedin.com/jobs/view/data-analyst-123456",
                    "https://www.linkedin.com/jobs/search-results/?currentJobId=123456&refId=x"):
            head=("Version:1.0\r\nSourceURL:"+url+"\r\n<html>").encode()
            self.assertEqual(clip_source(head),"123456")
        for u in (LINK+"?currentJobId=99",LINK.replace(".com/",".com.invalid/"),"https://www.linkedin.com/feed/"):
            self.assertFalse(linkedin_id(u))
        self.assertFalse(clip_source(b"<html>\nSourceURL:"+LINK.encode()))

    def test_copy(self):
        c=selected_body("Jobs\nAbout the job\nOur vacancy\nValid rights to work in Australia\nShow less\nOther jobs","123456","123456")
        validate(c,JOB)
        self.assertNotIn("Other jobs",c.body)
        self.assertEqual(c.canonical,LINK)
        for text in ("About the job\nOur vacancy …see more","Login","Apply now"):
            with self.assertRaises(ValueError): selected_body(text,"123456","123456")
        with self.assertRaises(ValueError): selected_body("About the job\nOur vacancy","7","123456")

    def test_mhtml(self):
        msg=EmailMessage()
        msg.set_content(BODY,subtype="html")
        msg["Snapshot-Content-Location"]=LINK+"?trk=test"
        c=saved_page(msg.as_bytes(),JOB,True)
        self.assertEqual(c.canonical,LINK)
        self.assertNotIn("Other jobs",c.body)
        msg.replace_header("Snapshot-Content-Location",permalink("7"))
        with self.assertRaises(ValueError): saved_page(msg.as_bytes(),JOB,True)

    def test_saved_html(self):
        raw=("<!-- saved from url=(0045)"+LINK+" -->"+BODY).encode()
        self.assertEqual(saved_page(raw,JOB).canonical,LINK)
        with self.assertRaises(ValueError): saved_page(raw.replace(b"123456",b"654321"),JOB)

    @patch("linkedin_import.sequence",return_value=17)
    def test_not_changed(self,_):
        self.assertIsNone(read_new_copy(17))
