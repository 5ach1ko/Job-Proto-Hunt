import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from library import Library, import_files, domain, matches
from test_mail_import import make_email, LINKEDIN_PLAIN, SEEK_HTML, INDEED_PLAIN


class LibraryTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/"test.sqlite3"
        self.files=[]
        for i,raw in enumerate([make_email(LINKEDIN_PLAIN),make_email(html=SEEK_HTML),make_email(INDEED_PLAIN)]):
            file=self.path.with_name(str(i)+".eml")
            file.write_bytes(raw)
            self.files.append(file)

    def test_import_repeated(self):
        summary,notes=import_files(self.files,self.path)
        self.assertIn("Added 4",summary)
        self.assertFalse(any("Source mismatch" in note for note in notes))
        summary,_=import_files(self.files,self.path)
        self.assertIn("Added 0",summary)
        with Library(self.path) as db:
            jobs=[db.detail(i) for i in db.ids()]
            self.assertEqual(len(jobs),4)
            self.assertEqual(sum(matches(j,source="LinkedIn") for j in jobs),2)
            self.assertEqual(sum(matches(j,"hawthorn") for j in jobs),1)
            self.assertTrue(all(matches(j,result="Incomplete JD") for j in jobs))
            self.assertTrue(any(j["easy_apply"] and j["apply_url"] for j in jobs))

    def test_confirm_and_restore(self):
        import_files(self.files,self.path)
        with Library(self.path) as db:
            j=db.get_by_source("linkedin","3912345678")
            jid=j["job_id"]
            j.update(location="Glen Waverley VIC",jd="Australian citizens only. Minimum 5 years required.")
            db.save(jid,j,True)
            db.stage(jid,"Interview")
        import_files(self.files,self.path)
        with Library(self.path) as db:
            row=db.detail(jid)
            self.assertEqual(row["jd_label"],"Confirmed")
            self.assertEqual(row["analysis"]["identity"],"CITIZEN")
            self.assertTrue(matches(row,"Waverley","LinkedIn","Skip","Interview"))
            self.assertEqual(row["jd"],j["jd"])
            db.save(jid,row,False)
            self.assertEqual(db.detail(jid)["jd_label"],"Excerpt")

    def test_manual(self):
        with Library(self.path) as db:
            data=dict(title="AI Analyst",location="Hawthorn",jd="Graduate role")
            link="https://au.seek.com/job/12345678"
            jid=db.save(None,data,True,link)
            self.assertEqual(db.detail(jid)["brands"],["SEEK"])
            with self.assertRaises(ValueError): db.save(None,data,True,link)
            with self.assertRaises(ValueError): db.save(jid,dict(data,jd=""),True)
            with self.assertRaises(ValueError): db.stage(jid,"invalid")
            self.assertEqual(len(db.ids()),1)

    def test_manual_merge_preserves_confirmed_text(self):
        with Library(self.path) as db:
            data=dict(title="Data Analyst",company="Acme",location="Melbourne",
                      apply_url="https://example.invalid/job/12345",jd="First")
            jid=db.save(None,data,False,"https://au.seek.com/job/12345678")
            for text,link in [("Verified","https://au.indeed.com/viewjob?jk=abc123"),
                              ("New","https://www.linkedin.com/jobs/view/99999999")]:
                self.assertEqual(db.save(None,dict(data,jd=text),True,link),jid)
                self.assertEqual(db.detail(jid)["jd"],"Verified")
                self.assertEqual(db.detail(jid)["jd_label"],"Confirmed")

    def test_bad_files(self):
        bad=self.path.with_name("empty.eml")
        bad.write_bytes(b"")
        summary,notes=import_files([bad,self.path,self.path.with_name("missing.eml"),*self.files],self.path)
        self.assertIn("Added 4",summary)
        self.assertTrue(any("Could not read or parse" in n for n in notes))

    def test_links(self):
        for value in ["file:///C:/windows","javascript:alert(1)","http://example.invalid","https://x@y.invalid","https://x\\y","https://example.invalid:bad/"]:
            self.assertFalse(domain(value))
        self.assertEqual(domain("https://au.seek.com/job/12345678"),"au.seek.com")
