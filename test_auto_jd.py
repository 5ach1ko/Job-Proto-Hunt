"""Only localhost, synthetic job data, and a temporary SQLite database."""
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import http.client
import json
import unittest
from auto_jd import Bridge, EXTENSION_VERSION
from jd_inbox import stage, targets
from library import Library, import_files, matches
from linkedin_import import permalink
from test_mail_import import make_email, LINKEDIN_PLAIN

BODY="Build dashboards and review graduate research data in Melbourne. "*4

def populate(folder):
    db=Path(folder)/"fixture.sqlite"
    mail=Path(folder)/"fixture.eml"
    mail.write_bytes(make_email(LINKEDIN_PLAIN))
    import_files([mail],db)
    with Library(db) as store:
        items=targets([store.detail(j) for j in store.ids()],True)
    assert len(items)==2
    return db,items

class AutoTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db,items=populate(temp.name)
        self.server=Bridge(self.db,items)
        self.worker=threading.Thread(target=self.server.run,daemon=True)
        self.worker.start()
        self.addCleanup(self.worker.join,3)
        self.addCleanup(self.server.stop)

    def post(self,data,status=200,**extra):
        s=self.server
        c=http.client.HTTPConnection("127.0.0.1",s.server_port,timeout=4)
        claim=data.get("start") and not s.client
        if claim: data=dict(data,id=s.items[0][1])
        headers={"Origin":"chrome-extension://"+"a"*32,"Content-Type":"application/json","X-JPH":s.challenge if claim else s.key}
        headers.update(extra)
        c.request("POST","/claim" if claim else "/step",json.dumps(data),headers)
        r=c.getresponse()
        raw=r.read()
        c.close()
        self.assertEqual(r.status,status)
        return json.loads(raw) if raw else {}

    def test_direct_edge_entry(self):
        server=self.server
        self.assertTrue(server.url.startswith("https://www.linkedin.com/jobs/view/"+server.items[0][1]+"/#jph-"))
        self.assertNotIn(server.key,server.url)
        c=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=4)
        c.request("GET","/jph-run/")
        self.assertEqual(c.getresponse().status,404)
        c.close()

    def test_connect_landing_is_single_use(self):
        s=self.server
        def visit(path):
            c=http.client.HTTPConnection("127.0.0.1",s.server_port,timeout=4)
            c.request("GET",path)
            r=c.getresponse()
            body=r.read()
            c.close()
            self.assertNotIn(s.key.encode(),body)
            return r.status
        self.assertEqual(visit(s.connect_path+"x"),404)
        self.assertEqual(visit(s.connect_path),200)
        self.assertIn("Edge opened",s.phase)
        self.assertEqual(s.index,0)
        self.post({"start":True,"version":"1.3.20"})
        self.assertIn("Connected",s.phase)
        self.assertEqual(visit(s.connect_path),404)

    def test_page_handshake(self):
        s=self.server
        def call(path,params,key,origin):
            c=http.client.HTTPConnection("127.0.0.1",s.server_port,timeout=4)
            c.request("POST",path,json.dumps(params),{"X-JPH":key,"Origin":origin,"Content-Type":"application/json"})
            r=c.getresponse()
            body=r.read()
            c.close()
            return r.status,json.loads(body) if body else {}
        def local(path,params):
            return call(path,params,s.page_key,s.origin)
        version={"version":"1.3.20"}
        self.assertEqual(local("/ready",version)[0],403)
        s.landing=True
        self.assertEqual(call("/ready",version,s.challenge,s.origin)[0],403)
        self.assertEqual(call("/ready",version,s.page_key,"https://example.org")[0],403)
        self.assertEqual(local("/ready",version)[0],200)
        self.assertEqual(local("/attach",{"extension":"invalid"})[0],409)
        identity="b"*32
        status,job=local("/attach",{"extension":identity})
        self.assertEqual(status,200)
        self.assertEqual(local("/attach",{"extension":identity})[0],409)
        payload={"ticket":job["ticket"]}
        self.assertEqual(call("/pulse",payload,s.key,s.origin)[0],403)
        self.assertEqual(call("/pulse",payload,s.key,"chrome-extension://"+identity)[0],200)
        self.assertEqual(s.index,0)
        self.assertEqual(local("/fault",{"code":"link"})[0],200)
        self.assertIn("Local access failed",s.reason)
        self.assertEqual(s.saved,0)

    def test_session_bound_to_extension(self):
        a=self.post({"start":True,"version":"1.3.20"})
        self.assertEqual(a["sessionKey"],self.server.key)
        data=dict(ticket=a["ticket"],id=a["id"],body=BODY)
        self.post(data,403,Origin="chrome-extension://"+"b"*32)
        self.post(data,403,**{"X-JPH":self.server.challenge})
        self.assertEqual(self.server.saved,0)
        self.assertEqual(self.post(data)["saved"],1)

    def test_access_and_replay(self):
        self.post({"start":True,"version":"1.3.20"},403,Origin="https://example.org")
        self.post({"start":True,"version":"1.3.20"},403,**{"X-JPH":"bad"})
        a=self.post({"start":True,"version":"1.3.20"})
        self.post({"start":True,"version":"1.3.20"},400)
        reply=dict(ticket=a["ticket"],id=a["id"],body=BODY)
        b=self.post(reply)
        with Library(self.db) as db:
            saved_job=db.detail(self.server.items[0][0])
            before=dict(saved_job)
            edits_before=list(db._conn.execute("SELECT * FROM edits"))
            pages_before=list(db._conn.execute("SELECT * FROM jd_pages"))
        self.post(reply,400)
        end=self.post(dict(ticket=b["ticket"],id=a["id"],body=BODY))
        self.assertTrue(end["done"])
        self.assertEqual(end["saved"],1)
        with Library(self.db) as db:
            rows=[db.detail(i) for i in db.ids()]
            self.assertEqual(len(targets(rows,True)),1)
            self.assertEqual(sum(matches(j,result="Pending") for j in rows),0)
            self.assertEqual(sum(j["jd_label"]=="Confirmed" for j in rows),1)
            self.assertEqual(saved_job["jd_label"],"Confirmed")
            self.assertEqual(saved_job["jd"]," ".join(BODY.split()))
            self.assertEqual(saved_job["jd_page"],permalink(self.server.items[0][1]))
            self.assertIn("LinkedIn Auto-fetch",saved_job.get("jd_origin",""))
            self.assertFalse(saved_job.get("jd_preview"))
            self.assertEqual(db.detail(self.server.items[0][0]),before)
            self.assertEqual(list(db._conn.execute("SELECT * FROM edits")),edits_before)
            self.assertEqual(list(db._conn.execute("SELECT * FROM jd_pages")),pages_before)

    def test_unavailable_then_good(self):
        a=self.post({"start":True,"version":"1.3.20"})
        b=self.post(dict(ticket=a["ticket"],id=a["id"],error="page"))
        self.assertEqual((b["saved"],b["failed"],b["remaining"]),(0,1,1))
        self.assertIn("Saved successfully 0 / 2",self.server.summary())
        end=self.post(dict(ticket=b["ticket"],id=b["id"],body=BODY))
        self.assertEqual(end["saved"],1)
        self.assertEqual((end["failed"],end["remaining"]),(1,0))
        self.assertIn("Saved successfully 1 / 2",self.server.summary())
        self.worker.join(3)
        log=self.db.with_name("jd-diagnostics.json").read_text(encoding="utf8")
        self.assertNotIn(BODY,log)
        self.assertNotIn(a["ticket"],log)
        entry=json.loads(log)[-1]
        self.assertEqual(entry["failed"],1)
        self.assertEqual(entry["failed_ids"],[a["id"]])
        self.assertEqual(entry["errors"],["Description unavailable or cannot expand"])
        self.assertEqual(entry["failures"],[{"id":a["id"],"reason":"Description unavailable or cannot expand"}])
        self.assertEqual(entry["unattempted_ids"],[])

    def test_diagnostics_record_failed_and_unattempted_ids_without_raw_text(self):
        s=self.server
        first_sid=s.items[0][1]
        second_sid=s.items[1][1]
        a=self.post({"start":True,"version":"1.3.20"})
        raw="<script>RAW_PAGE_TEXT_123</script>"
        self.post(dict(ticket=a["ticket"],id=a["id"],error=raw))
        s.stop()
        self.worker.join(3)
        log=json.loads(self.db.with_name("jd-diagnostics.json").read_text(encoding="utf8"))[-1]
        self.assertEqual(log["failed_ids"],[first_sid])
        self.assertEqual(log["errors"],["Description unavailable or cannot expand"])
        self.assertEqual(log["failures"],[{"id":first_sid,"reason":"Description unavailable or cannot expand"}])
        self.assertEqual(log["unattempted_ids"],[second_sid])
        text=json.dumps(log,ensure_ascii=False)
        self.assertNotIn("RAW_PAGE_TEXT_123",text)
        self.assertNotIn(BODY,text)

    def test_old_extension(self):
        end=self.post({"start":True})
        self.assertTrue(end["done"])
        self.assertIn("1.3.20",end["reason"])
        self.assertEqual((end["saved"],end["failed"],end["remaining"]),(0,0,2))

    def test_newer_extension_mismatch_advises_restart_without_downgrade(self):
        actual="1.4.0"
        if actual==EXTENSION_VERSION:
            actual="1.5.0"
        end=self.post({"start":True,"version":actual})
        self.assertTrue(end["done"])
        self.assertIn(EXTENSION_VERSION,end["reason"])
        self.assertIn(actual,end["reason"])
        self.assertIn("Close all desktop instances",end["reason"])
        self.assertIn("Start.bat",end["reason"])
        self.assertIn("Do not downgrade",end["reason"])
        self.assertEqual((end["saved"],end["failed"],end["remaining"]),(0,0,2))
        self.worker.join(3)
        log=json.loads(self.db.with_name("jd-diagnostics.json").read_text(encoding="utf8"))[-1]
        self.assertEqual(log["extension"],actual)
        self.assertIn(EXTENSION_VERSION,log["reason"])
        self.assertIn(actual,log["reason"])

    def test_older_extension_mismatch_in_connect_ready_advises_reload(self):
        s=self.server
        s.landing=True
        actual="1.2.9"
        c=http.client.HTTPConnection("127.0.0.1",s.server_port,timeout=4)
        c.request("POST","/ready",json.dumps({"version":actual}),
                  {"X-JPH":s.page_key,"Origin":s.origin,"Content-Type":"application/json"})
        r=c.getresponse()
        body=r.read().decode()
        c.close()
        self.assertEqual(r.status,409)
        self.assertIn(EXTENSION_VERSION,s.reason)
        self.assertIn(actual,s.reason)
        self.assertIn("Edge",s.reason)
        self.assertIn("reload",s.reason)
        self.assertNotIn("Start.bat",s.reason)
        self.assertIn(EXTENSION_VERSION,body)
        self.assertIn(actual,body)
        self.worker.join(3)
        log=json.loads(self.db.with_name("jd-diagnostics.json").read_text(encoding="utf8"))[-1]
        self.assertEqual(log["extension"],actual)
        self.assertIn(EXTENSION_VERSION,log["reason"])
        self.assertIn(actual,log["reason"])

    def test_version_mismatch_sanitizes_actual_version(self):
        raw="1.4.0<script>alert(1)</script>"
        end=self.post({"start":True,"version":raw})
        self.assertTrue(end["done"])
        self.assertNotIn("<script>",end["reason"])
        self.assertNotIn("alert(1)",end["reason"])
        self.assertIn("Unknown",end["reason"])
        self.assertIn(EXTENSION_VERSION,end["reason"])
        self.worker.join(3)
        text=self.db.with_name("jd-diagnostics.json").read_text(encoding="utf8")
        self.assertNotIn("<script>",text)
        self.assertNotIn("alert(1)",text)
        log=json.loads(text)[-1]
        self.assertEqual(log["extension"],"Unknown")

    def test_focus_pause(self):
        a=self.post({"start":True,"version":"1.3.20"})
        end=self.post(dict(ticket=a["ticket"],id=a["id"],error="focus"))
        self.assertTrue(end["done"])
        self.assertIn("job page",end["reason"])
        self.assertEqual((end["saved"],end["failed"],end["remaining"]),(0,0,2))

    def test_login_stops(self):
        a=self.post({"start":True,"version":"1.3.20"})
        end=self.post(dict(ticket=a["ticket"],id=a["id"],error="access"))
        self.assertTrue(end["done"])
        self.assertEqual(self.server.index,0)
        self.assertEqual(end["saved"],0)

    def test_three_unavailable_pages_pause(self):
        self.server.items.extend([("third","333"),("fourth","444")])
        job=self.post({"start":True,"version":"1.3.20"})
        for _ in range(3):
            job=self.post(dict(ticket=job["ticket"],id=job["id"],error="timeout"))
        self.assertTrue(job["done"])
        self.assertEqual(self.server.index,3)
        self.assertEqual(self.server.saved,0)
        self.assertEqual((job["saved"],job["failed"],job["remaining"]),(0,3,1))
        self.assertEqual(job["lastError"],"Page load timed out")

    def test_pause_preserves_first_preview(self):
        a=self.post({"start":True,"version":"1.3.20"})
        b=self.post(dict(ticket=a["ticket"],id=a["id"],body=BODY))
        self.server.stop()
        late=self.server.dispatch(dict(ticket=b["ticket"],id=b["id"],body=BODY))
        self.assertTrue(late["done"])
        with Library(self.db) as db:
            self.assertEqual(db.detail(self.server.items[0][0])["jd_label"],"Confirmed")
            todo=targets([db.detail(i) for i in db.ids()],True)
        self.assertEqual([sid for _,sid in todo],[b["id"]])

    def test_auto_capture_recheck_protects_draft_and_confirmed(self):
        with Library(self.db) as db:
            jid0,sid0=self.server.items[0]
            jid1,sid1=self.server.items[1]
            db.save(jid0,dict(db.detail(jid0),jd="Manual draft"),False)
            db.save(jid1,dict(db.detail(jid1),jd="Already confirmed"),True)
        a=self.post({"start":True,"version":"1.3.20"})
        b=self.post(dict(ticket=a["ticket"],id=a["id"],body=BODY))
        self.assertEqual((b["saved"],b["failed"],b["remaining"]),(0,1,1))
        end=self.post(dict(ticket=b["ticket"],id=b["id"],body=BODY))
        self.assertTrue(end["done"])
        self.assertEqual((end["saved"],end["failed"],end["remaining"]),(0,2,0))
        self.assertEqual(self.server.saved,0)
        with Library(self.db) as db:
            draft=db.detail(jid0)
            confirmed=db.detail(jid1)
            self.assertEqual(draft["jd"],"Manual draft")
            self.assertTrue(draft.get("draft"))
            self.assertFalse(draft.get("jd_preview"))
            self.assertEqual(confirmed["jd"],"Already confirmed")
            self.assertEqual(confirmed["jd_label"],"Confirmed")

    def test_expired_archives_matching_undelivered_and_preserves_data(self):
        jid0,sid0=self.server.items[0]
        with Library(self.db) as db:
            data=dict(db.detail(jid0),title="Edited title",jd="Manual draft")
            db.save(jid0,data,False)
            stage(db,jid0,sid0,BODY)
            before=db.detail(jid0)
            self.assertEqual(before["jd_label"],"Pending")
            self.assertEqual(before["jd_page"],permalink(sid0))
            self.assertEqual(before["jd_preview"]," ".join(BODY.split()))
        a=self.post({"start":True,"version":"1.3.20"})
        b=self.post(dict(ticket=a["ticket"],id=a["id"],closed=True))
        self.assertEqual((b["saved"],b["archived"],b["failed"],b["remaining"]),(0,1,0,1))
        self.assertEqual(b.get("lastError"),"")
        with Library(self.db) as db:
            job=db.detail(jid0)
            self.assertEqual(job["stage"],"Archived")
            self.assertEqual(job["title"],"Edited title")
            self.assertEqual(job["jd"],"Manual draft")
            self.assertTrue(job.get("draft"))
            self.assertEqual(job["jd_preview"],before["jd_preview"])
            self.assertEqual(job["jd_page"],before["jd_page"])
            self.assertEqual(db._conn.execute("SELECT stage FROM edits WHERE job_id=?",(jid0,)).fetchone()[0],"Archived")
            self.assertFalse(db._conn.in_transaction)

    def test_expired_protects_progress_and_rejects_wrong_ids(self):
        jid0,sid0=self.server.items[0]
        jid1,sid1=self.server.items[1]
        with Library(self.db) as db:
            db.save(jid0,dict(db.detail(jid0),jd="Delivered JD"),True)
            db.stage(jid0,"Applied")
            before0=dict(db.detail(jid0))
        a=self.post({"start":True,"version":"1.3.20"})
        self.post(dict(ticket="wrong",id=a["id"],closed=True),400)
        with Library(self.db) as db:
            self.assertEqual(db.detail(jid0),before0)
        b=self.post(dict(ticket=a["ticket"],id=a["id"],closed=True))
        self.assertEqual((b["saved"],b["archived"],b["failed"],b["remaining"]),(0,0,0,1))
        with Library(self.db) as db:
            self.assertEqual(db.detail(jid0),before0)
        end=self.post(dict(ticket=b["ticket"],id=a["id"],closed=True))
        self.assertTrue(end["done"])
        self.assertEqual((end["saved"],end["archived"],end["failed"],end["remaining"]),(0,0,1,0))
        with Library(self.db) as db:
            current=db.detail(jid1)
            self.assertEqual(current["stage"],"Not applied")
            self.assertNotIn("jd_preview",current)
            self.assertFalse(db._conn.in_transaction)

    def test_expired_changed_stage_counts_skipped_without_overwrite(self):
        jid,sid=self.server.items[0]
        with Library(self.db) as db:
            db.save(jid,dict(db.detail(jid),jd="Delivered JD"),True)
            db.stage(jid,"Applied")
            before=dict(db.detail(jid))
        a=self.post({"start":True,"version":"1.3.20"})
        b=self.post(dict(ticket=a["ticket"],id=a["id"],closed=True))
        self.assertEqual((b["saved"],b["archived"],b["failed"],b["skipped"],b["remaining"]),(0,0,0,1,1))
        self.assertEqual(b.get("lastError"),"")
        self.assertEqual(b["total"],sum(b[k] for k in ("saved","archived","failed","skipped","remaining")))
        self.assertIn("Skipped 1",self.server.summary())
        with Library(self.db) as db:
            self.assertEqual(db.detail(jid),before)
        self.server.stop()
        self.worker.join(3)
        log=json.loads(self.db.with_name("jd-diagnostics.json").read_text(encoding="utf8"))[-1]
        self.assertEqual(log["skipped"],1)
        self.assertEqual(log["skipped_ids"],[sid])

    def test_mixed_counts_keep_total_and_skipped_separate(self):
        with Library(self.db) as db:
            jid0=db.upsert(dict(source="linkedin",source_id="900",title="Third",company="Example",location="Melbourne"))
            jid1=db.upsert(dict(source="linkedin",source_id="901",title="Fourth",company="Example",location="Melbourne"))
        self.server.items.extend([(jid0,"900"),(jid1,"901")])
        skipped_jid,skipped_sid=self.server.items[1]
        with Library(self.db) as db:
            db.stage(skipped_jid,"Applied")
        job=self.post({"start":True,"version":"1.3.20"})
        job=self.post(dict(ticket=job["ticket"],id=job["id"],closed=True))
        self.assertEqual((job["saved"],job["archived"],job["failed"],job["skipped"],job["remaining"]),(0,1,0,0,3))
        job=self.post(dict(ticket=job["ticket"],id=job["id"],closed=True))
        self.assertEqual((job["saved"],job["archived"],job["failed"],job["skipped"],job["remaining"]),(0,1,0,1,2))
        job=self.post(dict(ticket=job["ticket"],id=job["id"],body=BODY))
        self.assertEqual((job["saved"],job["archived"],job["failed"],job["skipped"],job["remaining"]),(1,1,0,1,1))
        job=self.post(dict(ticket=job["ticket"],id=job["id"],error="timeout"))
        self.assertTrue(job["done"])
        self.assertEqual((job["saved"],job["archived"],job["failed"],job["skipped"],job["remaining"]),(1,1,1,1,0))
        self.assertEqual(job["total"],sum(job[k] for k in ("saved","archived","failed","skipped","remaining")))
        summary=self.server.summary()
        self.assertIn("Saved successfully 1 / 4",summary)
        self.assertIn("Archived 1",summary)
        self.assertIn("Skipped 1",summary)
        self.assertIn("Failed, retry needed 1",summary)
        self.server.stop()
        self.worker.join(3)
        entry=json.loads(self.db.with_name("jd-diagnostics.json").read_text(encoding="utf8"))[-1]
        self.assertEqual(entry["skipped"],1)
        self.assertEqual(entry["skipped_ids"],[skipped_sid])
        self.assertEqual(entry["failed_ids"],["901"])
        self.assertEqual(entry["unattempted_ids"],[])
        with Library(self.db) as db:
            self.assertEqual(db.detail(skipped_jid)["stage"],"Applied")

    def test_archive_invalid_exception_counts_failed_not_skipped(self):
        from unittest.mock import patch
        a=self.post({"start":True,"version":"1.3.20"})
        with patch("auto_jd.archive",side_effect=ValueError("RAW_SECRET_123")):
            b=self.post(dict(ticket=a["ticket"],id=a["id"],closed=True))
        self.assertEqual((b["saved"],b["archived"],b["failed"],b["skipped"],b["remaining"]),(0,0,1,0,1))
        self.assertEqual(b["lastError"],"Incomplete or duplicate description, or job changed")
        self.server.stop()
        self.worker.join(3)
        log=self.db.with_name("jd-diagnostics.json").read_text(encoding="utf8")
        self.assertNotIn("RAW_SECRET_123",log)
